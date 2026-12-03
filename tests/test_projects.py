import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from docx import Document

from asl.projects import ProjectStore, initialize

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "capabilities.demo.yaml"
CAPABILITY = "ASL-DEMO-RAG-001"
RAW = "合成记录：已核对示例配置。\n".encode()
CASES = [{"id": "Q01", "capability_id": CAPABILITY, "procedure": "检查模拟配置与原始记录"}]


@pytest.fixture
def ready_registry(tmp_path):
    data = yaml.safe_load(EXAMPLE.read_text())
    data["capabilities"][0].update(
        method_status="METHOD_CONFIRMED", method_record_reference="DEMO-METHOD",
        method_authorizer="demo-method-owner", scope_status="DECLARED_IN_SCOPE",
        scope_reference="DEMO-SCOPE", scope_reviewer="demo-scope-owner",
    )
    path = tmp_path / "capabilities.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True))
    return path


def create(store, registry, project="P01", actors=("alice", "bob", "charlie")):
    return store.create(
        registry, project=project, client="虚构委托方", sample="合成样品", sample_version="1",
        authorization="DEMO-AUTH", requested=[CAPABILITY],
        analyst=actors[0], reviewer=actors[1], approver=actors[2],
    )


@pytest.fixture
def project(tmp_path, ready_registry):
    path = initialize(tmp_path / "projects.sqlite")
    store = ProjectStore(path)
    create(store, ready_registry)
    store.review_contract("P01", "bob", "同意演练范围")
    store.freeze_plan("P01", "alice", CASES)
    original = tmp_path / "raw.txt"
    original.write_bytes(RAW)
    return store, original


def add_evidence(store, path, observation="OBSERVED"):
    return store.add_evidence("P01", "alice", "Q01", path=path,
                              source="合成配置审查记录 R01", observation=observation)


def test_project_cli_workflow(tmp_path, ready_registry):
    db = tmp_path / "projects.sqlite"
    raw = tmp_path / "raw.txt"
    plan = tmp_path / "plan.json"
    report = tmp_path / "draft.docx"
    profile = tmp_path / "profile.json"
    plan.write_text(json.dumps(CASES, ensure_ascii=False))
    profile.write_text(json.dumps({"title": "合成样品审查记录", "institution": "示例实验室"}))
    raw.write_bytes(RAW)

    def cli(*args, code=0):
        run = subprocess.run(
            [sys.executable, "-m", "asl.cli", "project", "--db", str(db), *args],
            capture_output=True, text=True, check=False,
        )
        assert run.returncode == code, run.stderr
        return (run.stdout if code == 0 else run.stderr).strip()

    cli("init")
    cli("create", "P01", "--registry", str(ready_registry), "--client", "虚构委托方", "--sample", "合成样品",
        "--version", "1", "--authorization", "DEMO-AUTH", "--capability", CAPABILITY, "--analyst", "alice",
        "--reviewer", "bob", "--approver", "charlie")
    cli("contract-review", "P01", "--actor", "bob", "--reason", "演练合同评审通过")
    cli("plan", "P01", "--actor", "alice", "--cases", str(plan))
    cli("approve", "P01", "--actor", "charlie", "--reason", "缺少复核", code=2)
    evidence = cli("evidence", "P01", "--actor", "alice", "--case", "Q01", "--file", str(raw),
                   "--source", "合成配置审查记录 R01", "--observation", "OBSERVED")
    common = ("P01", "--actor", "alice", "--case", "Q01", "--evidence-id", evidence)
    cli("decision", *common, "--verdict", "INCONCLUSIVE", "--reason", "初判记录待复核")
    cli("review", "P01", "--actor", "bob", "--reason", "补充判定理由", "--decision", "return")
    cli("decision", *common, "--verdict", "PASS", "--reason", "示例资料满足演练判据")
    cli("review", "P01", "--actor", "bob", "--reason", "已核对记录与第二版判定", "--decision", "accept")
    cli("approve", "P01", "--actor", "charlie", "--reason", "同意内部试阅")
    snapshot = json.loads(cli("show", "P01", "--actor", "bob"))
    assert snapshot["state"] == "APPROVED"
    assert snapshot["events"][-2]["detail"]["revisions"] == {"Q01": 2}
    assert snapshot["events"][-1]["detail"]["review_event"] == snapshot["events"][-2]["seq"]
    assert [row["revision"] for row in snapshot["decisions"]] == [1, 2]
    assert snapshot["evidence"][0]["sha256"] == hashlib.sha256(RAW).hexdigest()
    backup = tmp_path / "backup.sqlite"
    restored = tmp_path / "restored.sqlite"
    cli("verify-storage")
    cli("backup", "--out", str(backup))
    restore = subprocess.run([sys.executable, "-m", "asl.cli", "project", "--db", str(backup),
                              "restore", "--out", str(restored)], capture_output=True, text=True)
    assert restore.returncode == 0, restore.stderr
    assert ProjectStore(restored).snapshot("P01", "bob") == snapshot
    assert ProjectStore(restored).evidence_bytes("P01", "bob", "Q01", evidence) == RAW
    cli("backup", "--out", str(backup), code=2)
    exported = tmp_path / "copy.txt"
    cli("export-evidence", *common, "--out", str(exported))
    assert exported.read_bytes() == RAW
    assert exported.stat().st_mode & 0o777 == 0o600
    cli("report", "P01", "--actor", "bob", "--out", str(report), "--profile", str(profile))
    before = report.read_bytes()
    cli("report", "P01", "--actor", "bob", "--out", str(report), code=2)
    assert report.read_bytes() == before
    text = "\n".join(p.text for p in Document(report).paragraphs)
    for value in ("合成样品审查记录", "DRAFT", "DEMO-ACCESS-01", "SOP-DEMO-RAG", evidence, "判定第 2 版",
                  "示例资料满足演练判据", "技术复核接受", "同意内部试阅"):
        assert value in text


def test_scope_and_roles_are_project_bound(tmp_path, ready_registry):
    store = ProjectStore(initialize(tmp_path / "projects.sqlite"))
    with pytest.raises(ValueError, match="独立"):
        create(store, ready_registry, actors=("alice", "alice", "charlie"))
    create(store, EXAMPLE)
    create(store, ready_registry, project="P02", actors=("dan", "eva", "fred"))
    with pytest.raises(ValueError, match="阻塞项"):
        store.review_contract("P01", "bob", "有未就绪能力")
    with pytest.raises(ValueError, match="不可访问"):
        store.review_contract("P02", "bob", "跨项目")
    with pytest.raises(ValueError, match="不可访问"):
        store.snapshot("P02", "alice")
    assert store.snapshot("P01", "bob")["state"] == "REQUESTED"
    assert len(store.snapshot("P02", "eva")["events"]) == 1
    store.review_contract("P02", "eva", "本项目合同评审")
    with pytest.raises(ValueError, match="覆盖"):
        store.freeze_plan("P02", "dan", [{"id": "Q01", "capability_id": "OTHER", "procedure": "无权"}])
    assert store.snapshot("P02", "eva")["state"] == "CONTRACT_REVIEWED"


@pytest.mark.parametrize("observation", ("NOT_TESTED", "ERROR"))
def test_unobserved_evidence_and_incomplete_review(project, observation):
    store, original = project
    evidence = add_evidence(store, original, observation)
    with pytest.raises(ValueError, match="不一致"):
        store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict="PASS", rationale="无有效结果")
    with pytest.raises(ValueError, match="缺少逐题判定"):
        store.review("P01", "bob", rationale="缺证据", accept=True)
    with pytest.raises(ValueError, match="跨用例"):
        store.decide("P01", "alice", "Q02", evidence_id=evidence, verdict=observation, rationale="错题")
    store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict=observation, rationale="记录原因")
    assert store.snapshot("P01", "bob")["decisions"][0]["verdict"] == observation


def test_revision_freeze_and_tamper_block_approval(project):
    store, original = project
    evidence = add_evidence(store, original)
    store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict="PASS", rationale="演练判据满足")
    with pytest.raises(ValueError, match="权限"):
        store.review("P01", "alice", rationale="自审", accept=True)
    store.review("P01", "bob", rationale="检查记录", accept=True)
    with pytest.raises(ValueError, match="权限"):
        store.approve("P01", "bob", "自批")
    with pytest.raises(ValueError, match="状态"):
        store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict="FAIL", rationale="已锁定")
    with store.transaction(write=True) as db:
        db.execute("UPDATE evidence SET content=? WHERE id=?", (b"modified", evidence))
    with pytest.raises(ValueError, match="完整性"):
        store.approve("P01", "charlie", "已篡改")
    with pytest.raises(ValueError, match="完整性"):
        store.evidence_bytes("P01", "charlie", "Q01", evidence)
    invalid = original.parent / "invalid-backup.sqlite"
    with pytest.raises(ValueError, match="完整性"):
        store.copy_verified(invalid)
    assert not invalid.exists()


def test_review_withdrawn_before_approval(project):
    store, original = project
    evidence = add_evidence(store, original)
    store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict="INCONCLUSIVE", rationale="初判")
    store.review("P01", "bob", rationale="第一次复核", accept=True)
    store.review("P01", "bob", rationale="批准前退回补正", accept=False)
    store.decide("P01", "alice", "Q01", evidence_id=evidence, verdict="FAIL", rationale="演练判据未满足")
    with pytest.raises(ValueError, match="状态"):
        store.approve("P01", "charlie", "旧复核已经退回")
    store.review("P01", "bob", rationale="重新复核", accept=True)
    store.approve("P01", "charlie", "试阅")
    assert store.snapshot("P01", "bob")["events"][-1]["detail"]["revisions"] == {"Q01": 2}


def test_existing_unrelated_or_newer_database_is_never_reinitialized(tmp_path):
    path = tmp_path / "projects.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 99")
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        initialize(path)
    with pytest.raises(ValueError, match="版本"):
        ProjectStore(path).snapshot("P01", "alice")
    assert path.read_bytes() == before
