"""Bootstrap a private deployment and move its two databases as a verified archive."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from .archive_receipt import receipt_bytes, verify_receipt
from .core import now
from .projects import ProjectStore, initialize
from .web_auth import AuthStore

PROJECTS = "projects.sqlite"
ACCOUNTS = "accounts.sqlite"
SESSION_KEY = "session.key"
MANIFEST = "manifest.json"
DATABASES = (PROJECTS, ACCOUNTS)
FILES = (*DATABASES, SESSION_KEY)


@contextmanager
def _new_file(path):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        yield stream
        stream.flush()
        os.fsync(stream.fileno())


def _digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _private_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError(f"{path.name} 必须是私有普通文件")


def _directory(path):
    if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
        raise ValueError("部署数据目录须为权限 0700 的私有目录")


def _verify_accounts(path, *, archive=False):
    with AuthStore(path).connect() as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("账号数据库结构校验失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("账号数据库关联校验失败")
        db.execute("SELECT username, password_hash, enabled, may_create FROM accounts LIMIT 1").fetchone()
        sessions = db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()
        limits = db.execute("SELECT 1 FROM login_limits LIMIT 1").fetchone()
        if archive and (sessions or limits):
            raise ValueError("部署归档含有临时会话或限流状态")


def initialize_storage(directory):
    _directory(directory)
    temporary = directory / "tmp"
    temporary.mkdir(mode=0o700, exist_ok=True)
    _directory(temporary)
    lock = directory / ".init.lock"
    fd = os.open(lock, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        projects, accounts, key = (directory / name for name in FILES)
        if not os.path.lexists(projects):
            initialize(projects)
        _private_file(projects)
        ProjectStore(projects).verify_storage()
        if not os.path.lexists(accounts):
            AuthStore(accounts).initialize()
        _verify_accounts(accounts)
        if not os.path.lexists(key):
            with _new_file(key) as stream:
                stream.write(secrets.token_bytes(32))
        _private_file(key)
        if key.stat().st_size != 32:
            raise ValueError("部署目录中的会话密钥长度不正确")


def _copy_accounts(source, output):
    _verify_accounts(source)
    with _new_file(output):
        pass
    with AuthStore(source).connect() as original, closing(sqlite3.connect(output)) as copied:
        original.backup(copied)
        with copied:
            copied.execute("DELETE FROM sessions")
            copied.execute("DELETE FROM login_limits")
        copied.execute("VACUUM")
    _verify_accounts(output, archive=True)


def backup(directory, output):
    _directory(directory)
    _private_file(directory / PROJECTS)
    with tempfile.TemporaryDirectory(prefix=".asl-backup-", dir=output.parent) as name:
        staging = Path(name)
        ProjectStore(directory / PROJECTS).copy_verified(staging / PROJECTS)
        _copy_accounts(directory / ACCOUNTS, staging / ACCOUNTS)
        metadata = {"schema_version": 1, "created_at": now(),
                    "files": {name: _digest(staging / name) for name in DATABASES}}
        pending = staging / "archive"
        with _new_file(pending) as stream, ZipFile(stream, "w", compression=ZIP_STORED) as archive:
            for name in DATABASES:
                archive.write(staging / name, name)
            archive.writestr(MANIFEST, json.dumps(metadata, ensure_ascii=False, sort_keys=True))
        digest = _digest(pending)
        os.link(pending, output)
        _fsync_directory(output.parent)
    return digest


def _unpack(archive_path, directory, expected_digest):
    if _digest(archive_path) != expected_digest:
        raise ValueError("部署归档与登记 SHA-256 不一致")
    with ZipFile(archive_path) as archive:
        members = archive.infolist()
        if sorted(row.filename for row in members) != sorted((*DATABASES, MANIFEST)):
            raise ValueError("部署归档文件清单不正确")
        if any(entry.compress_type != ZIP_STORED or entry.file_size > archive_path.stat().st_size
               for entry in members) or archive.getinfo(MANIFEST).file_size > 4096:
            raise ValueError("部署归档格式或文件长度无效")
        metadata = json.loads(archive.read(MANIFEST))
        if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int
                or metadata["schema_version"] != 1 or not isinstance(metadata.get("files"), dict)
                or set(metadata["files"]) != set(DATABASES)):
            raise ValueError("部署归档清单版本或成员无效")
        for name in DATABASES:
            destination = directory / name
            with _new_file(destination) as out, archive.open(name) as source:
                shutil.copyfileobj(source, out, length=256 * 1024)
            if _digest(destination) != metadata["files"][name]:
                raise ValueError(f"{name} 与归档清单摘要不一致")
    ProjectStore(directory / PROJECTS).verify_storage()
    _verify_accounts(directory / ACCOUNTS, archive=True)


def restore(archive, directory, expected_digest, *, signature=None, public_key=None):
    if (signature is None) != (public_key is None):
        raise ValueError("恢复验签须同时提供签名和独立登记的可信公钥")
    key_id = verify_receipt(expected_digest, signature, public_key) if signature is not None else None
    _private_file(archive)
    if os.path.lexists(directory):
        raise FileExistsError("恢复目标必须为新目录")
    with tempfile.TemporaryDirectory(prefix=".asl-restore-", dir=directory.parent) as name:
        staging = Path(name)
        snapshot = staging / "archive"
        with _new_file(snapshot) as out, archive.open("rb") as source:
            shutil.copyfileobj(source, out, length=256 * 1024)
        _unpack(snapshot, staging, expected_digest)
        with _new_file(staging / SESSION_KEY) as stream:
            stream.write(secrets.token_bytes(32))
        directory.mkdir(mode=0o700)
        linked = []
        try:
            for name in FILES:
                path = directory / name
                os.link(staging / name, path)
                linked.append(path)
            # Persist the directory entries after the database files are verified and flushed.
            _fsync_directory(directory)
            _fsync_directory(directory.parent)
        except BaseException:
            for path in linked:
                path.unlink()
            directory.rmdir()
            raise
    return key_id


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m asl.deployment")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("directory", type=Path)
    save = commands.add_parser("backup")
    save.add_argument("directory", type=Path)
    save.add_argument("output", type=Path)
    receipt = commands.add_parser("receipt")
    receipt.add_argument("--sha256", required=True)
    receipt.add_argument("--out", type=Path, required=True)
    recover = commands.add_parser("restore")
    recover.add_argument("archive", type=Path)
    recover.add_argument("directory", type=Path)
    recover.add_argument("--sha256", required=True)
    recover.add_argument("--signature", type=Path)
    recover.add_argument("--public-key", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            initialize_storage(args.directory)
        elif args.command == "backup":
            print(backup(args.directory, args.output))
        elif args.command == "receipt":
            receipt = receipt_bytes(args.sha256)
            with _new_file(args.out) as stream:
                stream.write(receipt)
        else:
            key_id = restore(args.archive, args.directory, args.sha256,
                             signature=args.signature, public_key=args.public_key)
            if key_id is not None:
                print(f"verified_key={key_id}")
    except (ValueError, OSError, BadZipFile, sqlite3.DatabaseError) as exc:
        print(f"部署记录处理失败：{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
