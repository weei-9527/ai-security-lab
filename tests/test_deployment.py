import hashlib
import json
import sqlite3
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

pytest.importorskip("flask")

from asl.deployment import ACCOUNTS, MANIFEST, PROJECTS, SESSION_KEY, backup, initialize_storage, restore
from asl.projects import ProjectStore
from asl.web import create_app
from asl.web_auth import AuthStore

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "capabilities.demo.yaml"
PASSWORD = "ASL synthetic backup test only"


@pytest.fixture
def deployment(tmp_path):
    active = tmp_path / "active"
    active.mkdir(mode=0o700)
    initialize_storage(active)
    accounts = AuthStore(active / ACCOUNTS)
    accounts.set_account("alice", PASSWORD, may_create=True)
    accounts.set_account("bob", PASSWORD)
    accounts.disable("bob")
    projects = ProjectStore(active / PROJECTS)
    projects.create(
        EXAMPLE, project="BACKUP-DEMO", client="合成委托方", sample="合成样品", sample_version="1",
        authorization="SYNTHETIC-AUTH", requested=["ASL-DEMO-RAG-001"],
        analyst="alice", reviewer="bob", approver="charlie",
    )
    return active


def test_private_backup_restore_retains_data_and_revokes_sessions(deployment, tmp_path):
    active = deployment
    source_auth = AuthStore(active / ACCOUNTS)
    prior_token, limited = source_auth.login("alice", PASSWORD, "127.0.0.1")
    assert prior_token and not limited
    prior_key = (active / SESSION_KEY).read_bytes()
    initialize_storage(active)
    assert (active / SESSION_KEY).read_bytes() == prior_key
    assert source_auth.person(prior_token)["username"] == "alice"

    artifact = tmp_path / "deployment.zip"
    expected = backup(active, artifact)
    assert artifact.stat().st_mode & 0o777 == 0o600
    assert expected == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert source_auth.person(prior_token) is not None
    with ZipFile(artifact) as archive:
        assert set(archive.namelist()) == {ACCOUNTS, PROJECTS, MANIFEST}
    with pytest.raises(FileExistsError):
        backup(active, artifact)
    assert expected == hashlib.sha256(artifact.read_bytes()).hexdigest()

    recovered = tmp_path / "restored"
    restore(artifact, recovered, expected)
    initialize_storage(recovered)
    assert recovered.stat().st_mode & 0o777 == 0o700
    assert (recovered / SESSION_KEY).read_bytes() != prior_key
    assert all((recovered / name).stat().st_mode & 0o777 == 0o600 for name in (PROJECTS, ACCOUNTS, SESSION_KEY))
    restored = AuthStore(recovered / ACCOUNTS)
    assert restored.person(prior_token) is None
    new_token, limited = restored.login("alice", PASSWORD, "127.0.0.1")
    assert new_token and not limited and restored.person(new_token)["may_create"] == 1
    assert restored.login("bob", PASSWORD, "127.0.0.1") == (None, False)
    assert ProjectStore(recovered / PROJECTS).snapshot("BACKUP-DEMO", "alice") == (
        ProjectStore(active / PROJECTS).snapshot("BACKUP-DEMO", "alice")
    )
    with pytest.raises(FileExistsError):
        restore(artifact, recovered, expected)


@pytest.mark.parametrize("failure", ["transport", "unknown_member", "member_digest", "compressed", "bad_password_db"])
def test_archive_rejects_corruption_before_publishing(deployment, tmp_path, failure):
    source = tmp_path / "original.zip"
    digest = backup(deployment, source)
    target = tmp_path / "tampered.zip"
    target.touch(mode=0o600)
    with ZipFile(source) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    if failure == "unknown_member":
        contents["../extra"] = b"not allowed"
    elif failure == "member_digest":
        contents[PROJECTS] += b"changed"
    elif failure == "bad_password_db":
        contents[ACCOUNTS] = b"not a database"
        manifest = json.loads(contents[MANIFEST])
        manifest["files"][ACCOUNTS] = hashlib.sha256(contents[ACCOUNTS]).hexdigest()
        contents[MANIFEST] = json.dumps(manifest)
    with ZipFile(target, "w") as archive:
        for member, data in contents.items():
            archive.writestr(member, data, compress_type=ZIP_DEFLATED if failure == "compressed" else None)
    expected = digest if failure == "transport" else hashlib.sha256(target.read_bytes()).hexdigest()
    destination = tmp_path / "should-not-exist"
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        restore(target, destination, expected)
    assert not destination.exists()


def test_readiness_has_no_authentication_or_data_but_requires_both_databases(deployment):
    app = create_app({
        "TESTING": True, "SECRET_KEY": b"x" * 32, "PROJECT_DATABASE": deployment / PROJECTS,
        "ACCOUNT_DATABASE": deployment / ACCOUNTS, "TRUST_SINGLE_PROXY": True,
    })
    with app.test_client() as client:
        status = client.get("/healthz", base_url="https://localhost")
        assert status.status_code == 200 and status.data == b"ok\n"
        assert status.headers["Cache-Control"] == "no-store"
        assert not status.headers.get("Set-Cookie")
        (deployment / ACCOUNTS).chmod(0o644)
        unavailable = client.get("/healthz", base_url="https://localhost")
        assert unavailable.status_code == 503 and unavailable.data == b"unavailable\n"


@pytest.fixture
def signer(tmp_path):
    import shutil
    import subprocess

    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL required for independent signing tests")
    private, public = tmp_path / "signing-private.pem", tmp_path / "trusted.pem"
    subprocess.run([openssl, "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True)
    subprocess.run([openssl, "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True)

    def sign(message, signature):
        subprocess.run([openssl, "pkeyutl", "-sign", "-rawin", "-inkey", str(private),
                        "-in", str(message), "-out", str(signature)], check=True)

    return public, sign


def test_signed_cli_restore_checks_receipt_and_new_destination(deployment, tmp_path, signer, capsys):
    from asl.deployment import main

    public, sign = signer
    source = tmp_path / "archive.zip"
    digest = backup(deployment, source)
    receipt = tmp_path / "archive.receipt"
    assert main(["receipt", "--sha256", digest, "--out", str(receipt)]) == 0
    assert receipt.read_bytes() == f"ASL-DEPLOYMENT-BACKUP v1\nsha256={digest}\n".encode()
    assert receipt.stat().st_mode & 0o777 == 0o600
    signature = tmp_path / "archive.sig"
    sign(receipt, signature)

    recovered = tmp_path / "recovered"
    assert main(["restore", str(source), str(recovered), "--sha256", digest,
                 "--signature", str(signature), "--public-key", str(public)]) == 0
    assert capsys.readouterr().out.strip().startswith("verified_key=sha256:")
    assert ProjectStore(recovered / PROJECTS).snapshot("BACKUP-DEMO", "alice") == (
        ProjectStore(deployment / PROJECTS).snapshot("BACKUP-DEMO", "alice")
    )


@pytest.mark.parametrize("failure,message", [
    ("only_key", "同时提供"),
    ("wrong_digest", "签名校验失败"),
    ("tampered_signature", "签名校验失败"),
    ("wrong_key", "签名校验失败"),
    ("short_signature", "签名长度"),
    ("invalid_key", "须为 Ed25519"),
])
def test_signed_restore_rejects_untrusted_receipt_before_publish(deployment, tmp_path, signer, failure, message):
    from asl.archive_receipt import receipt_bytes

    public, sign = signer
    source = tmp_path / "archive.zip"
    digest = backup(deployment, source)
    receipt, signature = tmp_path / "archive.receipt", tmp_path / "archive.sig"
    receipt.write_bytes(receipt_bytes(digest))
    sign(receipt, signature)

    if failure == "only_key":
        signature = None
    elif failure == "wrong_digest":
        digest = "0" * 64
    elif failure == "tampered_signature":
        raw = signature.read_bytes()
        signature.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    elif failure == "wrong_key":
        import subprocess
        other_private = tmp_path / "other-private.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(other_private)], check=True)
        subprocess.run(["openssl", "pkey", "-in", str(other_private), "-pubout", "-out", str(public)], check=True)
    elif failure == "short_signature":
        signature.write_bytes(signature.read_bytes()[:-1])
    elif failure == "invalid_key":
        public.write_bytes(b"-----BEGIN PUBLIC KEY-----\nYQ==\n-----END PUBLIC KEY-----\n")

    target = tmp_path / "rejected"
    with pytest.raises(ValueError, match=message):
        restore(source, target, digest, signature=signature, public_key=public)
    assert not target.exists()


def test_receipt_rejects_invalid_digest_without_creating_file(tmp_path):
    from asl.deployment import main

    receipt = tmp_path / "archive.receipt"
    assert main(["receipt", "--sha256", "wrong", "--out", str(receipt)]) == 2
    assert not receipt.exists()
