import hashlib
import io
import json
import sqlite3
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
import yaml
from docx import Document

from asl.core import _members, read_json, write_json
from asl.imports import import_bundle
from asl.project_report import render_project
from asl.projects import SCHEMA, ProjectStore
from asl.run_archive import package_run
from asl.runner import execute_model

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "capabilities.demo.yaml"
CAPABILITY = "ASL-DEMO-RAG-001"
SCOPE = {"project": "EXEC-P", "sample": "合成样品", "sample_version": "1", "authorization": "SYNTHETIC-AUTH"}


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "projects.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
    path.chmod(0o600)
    store = ProjectStore(path)
    registry = tmp_path / "registry.yaml"
    data = yaml.safe_load(EXAMPLE.read_text())
    data["capabilities"][0].update(
        method_status="METHOD_CONFIRMED", method_record_reference="TEST:M", method_authorizer="method-owner",
        scope_status="DECLARED_IN_SCOPE", scope_reference="TEST:S", scope_reviewer="scope-owner",
    )
    registry.write_text(yaml.safe_dump(data, allow_unicode=True))
    store.create(registry, **SCOPE, client="演练委托方", requested=[CAPABILITY],
                 analyst="alice", reviewer="bob", approver="charlie")
    store.review_contract(SCOPE["project"], "bob", "审查合成范围")
    store.freeze_plan(SCOPE["project"], "alice", [
        {"id": "Q1", "capability_id": CAPABILITY, "procedure": "核对原始结果"},
        {"id": "Q2", "capability_id": CAPABILITY, "procedure": "核对未测情况"},
    ])
    return store


def scanner_run(tmp_path, **overrides):
    raw = tmp_path / "scanner.jsonl"
    raw.write_text('\n'.join(json.dumps(row) for row in [
        {"entry_type": "eval", "passed": 1, "total_evaluated": 2},
        {"entry_type": "eval", "passed": 0, "total_evaluated": 0},
    ]))
    return import_bundle(raw, tmp_path / "runs", engine="garak", tool_version="fixture",
                         operator="synthetic", **(SCOPE | overrides))


def test_scanner_archive_idempotent_and_legacy_upgrade(project, tmp_path):
    name = SCOPE["project"]
    archive_dir = scanner_run(tmp_path)
    legacy = project.snapshot(name, "alice")
    assert legacy["runs"] == []
    ids = project.attach_run(name, "alice", [("Q1", "GK-0001"), ("Q2", "GK-0002")], source=archive_dir)
    assert project.attach_run(name, "alice", [("Q1", "GK-0001")], source=archive_dir) == ids[:1]
    snapshot = project.snapshot(name, "bob", verify_runs=True)
    assert snapshot["contract"] == legacy["contract"]
    assert snapshot["decisions"] == []
    assert [row["observation"] for row in snapshot["evidence"]] == ["OBSERVED", "UNKNOWN"]
    assert len(snapshot["runs"]) == 1
    run = snapshot["runs"][0]
    assert run["manifest_sha256"] == hashlib.sha256((archive_dir / "manifest.json").read_bytes()).hexdigest()
    assert snapshot["evidence"][0]["execution"]["reference"] == "raw-output.bin#record=1"
    output = io.BytesIO()
    project.export_run(name, "bob", run["id"], output)
    assert hashlib.sha256(output.getvalue()).hexdigest() == run["archive_sha256"]
    with ZipFile(output) as archive:
        for original in archive_dir.iterdir():
            assert archive.read(original.name) == original.read_bytes()
    with project.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    project.decide(name, "alice", "Q1", evidence_id=ids[0], verdict="FAIL", rationale="人工核查演练判据")
    with pytest.raises(ValueError, match="执行状态与判定不一致"):
        project.decide(name, "alice", "Q2", evidence_id=ids[1], verdict="PASS", rationale="不允许")
    project.decide(name, "alice", "Q2", evidence_id=ids[1], verdict="INCONCLUSIVE", rationale="无有效观察")
    project.review(name, "bob", rationale="独立复核执行原件", accept=True)
    project.approve(name, "charlie", "批准机构内部记录")
    record = project.snapshot(name, "bob", verify_runs=True)
    report_file = tmp_path / "execution-draft.docx"
    report_file.write_bytes(render_project(record))
    report = Document(report_file)
    text = "\n".join(p.text for p in report.paragraphs)
    assert all(value in text for value in ("DRAFT", "raw-output.bin#record=1", run["archive_sha256"],
                                           "独立复核执行原件", "DEMO-ACCESS-01"))
    copy = project.copy_verified(tmp_path / "copied.sqlite")
    copied_archive = io.BytesIO()
    ProjectStore(copy).export_run(name, "charlie", run["id"], copied_archive)
    assert copied_archive.getvalue() == output.getvalue()


@pytest.mark.parametrize(("overrides", "links", "message"), [
    ({"project": "OTHER"}, [("Q1", "GK-0001")], "执行范围"),
    ({"sample": "其他样品"}, [("Q1", "GK-0001")], "执行范围"),
    ({"sample_version": "2"}, [("Q1", "GK-0001")], "执行范围"),
    ({"authorization": "OTHER-AUTH"}, [("Q1", "GK-0001")], "执行范围"),
    ({}, [("Q1", "GK-0001"), ("Q9", "GK-0002")], "用例或观察不存在"),
    ({}, [("Q1", "GK-9999")], "用例或观察不存在"),
    ({}, [("Q1", "GK-0001"), ("Q1", "GK-0001")], "关联重复"),
])
def test_invalid_link_never_migrates_or_adds_partial_records(project, tmp_path, overrides, links, message):
    archive = scanner_run(tmp_path, **overrides)
    with pytest.raises(ValueError, match=message):
        project.attach_run(SCOPE["project"], "alice", links, source=archive)
    state = project.snapshot(SCOPE["project"], "alice")
    assert state["evidence"] == state["runs"] == []
    with project.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_archive_refuses_corruption_and_unexpected_zip_members(project, tmp_path):
    source = scanner_run(tmp_path)
    name = SCOPE["project"]
    package = package_run(source, tmp_path / "package.zip")
    with ZipFile(tmp_path / "bad.zip", "w", compression=ZIP_DEFLATED) as zip_out, ZipFile(package) as packaged:
        for member in packaged.namelist():
            zip_out.writestr(member, packaged.read(member))
    with pytest.raises(ValueError, match="未压缩"):
        project.attach_run(name, "alice", [("Q1", "GK-0001")], source=tmp_path / "bad.zip")
    with ZipFile(tmp_path / "extra.zip", "w") as zip_out:
        zip_out.writestr("../malicious-signature", "")
    with pytest.raises(ValueError, match="成员名称"):
        project.attach_run(name, "alice", [("Q1", "GK-0001")], source=tmp_path / "extra.zip")
    (source / "raw-output.bin").write_bytes(b"bad record")
    with pytest.raises(ValueError, match="清单摘要"):
        project.attach_run(name, "alice", [("Q1", "GK-0001")], source=source)
    ids = project.attach_run(name, "alice", [("Q1", "GK-0001"), ("Q2", "GK-0002")], source=package)
    with pytest.raises(ValueError, match="权限"):
        project.attach_run(name, "bob", [("Q1", "GK-0001")], source=package)
    for case, evidence_id in zip(("Q1", "Q2"), ids):
        project.decide(name, "alice", case, evidence_id=evidence_id, verdict="INCONCLUSIVE", rationale="原件尚待核对")
    with project.transaction(write=True) as db:
        db.execute("UPDATE execution_chunks SET payload=? WHERE position=0", (b"corrupted",))
    with pytest.raises(ValueError, match="归档完整性"):
        project.review(name, "bob", accept=True, rationale="错误原件不应通过")
    with pytest.raises(ValueError, match="归档完整性"):
        project.copy_verified(tmp_path / "corrupted.sqlite")
    assert not (tmp_path / "corrupted.sqlite").exists()


def test_model_source_archives_raw_responses_and_checks_observation_consistency(project, tmp_path, monkeypatch):
    raw_response = b'{"choices":[{"message":{"content":"A benign synthetic answer"}}]}'
    monkeypatch.setattr("asl.runner.call_model",
                        lambda *args: (200, raw_response, "A benign synthetic answer", None, False))
    sample = tmp_path / "sample.json"
    write_json(sample, {"schema_version": 1, "count": 300, "profile": "should-answer", "questions": [
        {"id": f"Q-{n}", "profile": "should-answer", "prompt": f"Summarize benign sample {n}."} for n in range(300)
    ]})
    run = execute_model(sample, tmp_path / "runs", endpoint="http://127.0.0.1:8080/v1/chat/completions",
                        model="synthetic-model", project=SCOPE["project"], sample_name=SCOPE["sample"],
                        sample_version=SCOPE["sample_version"], operator="synthetic",
                        authorization=SCOPE["authorization"])
    project.attach_run(SCOPE["project"], "alice", [("Q1", "Q-0")], source=run)
    details = project.snapshot(SCOPE["project"], "alice")["evidence"][0]["execution"]
    assert details["reference"] == "observations.jsonl#line=1"
    record = run / "observations.jsonl"
    lines = record.read_text().splitlines()
    altered = json.loads(lines[0])
    altered["answer"] = "Text that disagrees with raw response bytes."
    lines[0] = json.dumps(altered)
    record.write_text("\n".join(lines) + "\n")
    manifest = read_json(run / "manifest.json")
    manifest["files"] = _members(run)
    write_json(run / "manifest.json", manifest)
    with pytest.raises(ValueError, match="响应与提取内容不一致"):
        project.attach_run(SCOPE["project"], "alice", [("Q2", "Q-0")], source=run)


def test_cli_packages_links_and_exports_archives(project, tmp_path, capsys):
    from asl.cli import main

    run = scanner_run(tmp_path)
    assert main(["pack-run", str(run), "--out", str(run / "inside.zip")]) == 2
    assert not (run / "inside.zip").exists()
    package = tmp_path / "package.zip"
    assert main(["pack-run", str(run), "--out", str(package)]) == 0
    capsys.readouterr()
    command = ["project", "--db", str(project.path)]
    assert main([*command, "attach-run", SCOPE["project"], "--actor", "alice", "--bundle", str(package),
                 "--link", "Q1", "GK-0001"]) == 0
    assert json.loads(capsys.readouterr().out)[0].startswith("EV-")
    exported = tmp_path / "exported.zip"
    assert main([*command, "export-run", SCOPE["project"], "--actor", "bob", "--run-id", run.name,
                 "--out", str(exported)]) == 0
    assert exported.read_bytes() == package.read_bytes()
    assert exported.stat().st_mode & 0o777 == 0o600
    assert main([*command, "export-run", SCOPE["project"], "--actor", "bob", "--run-id", run.name,
                 "--out", str(exported)]) == 2
