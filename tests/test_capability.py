from pathlib import Path
import copy
import csv
import json
import pytest
import yaml
from asl.capability import load_registry, validate_registry, prepare_contract, export_matrix

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'capabilities.demo.yaml'

def kwargs():
    return dict(project='P',client='C',sample='S',sample_version='1',
        authorization='AUTH-001',operator='O',requested=['ASL-DEMO-RAG-001'])

def test_registry():
    data, digest = load_registry(EXAMPLE)
    assert len(data['capabilities']) == 2
    assert len(digest) == 64

def test_block_unverified(tmp_path):
    p=prepare_contract(EXAMPLE,tmp_path/'contract.json',**kwargs())
    record=json.loads(p.read_text())
    assert record['status']=='BLOCKED'
    assert record['items'][0]['blockers']==['METHOD_NOT_READY','SCOPE_NOT_DECLARED']
    assert record['items'][0]['capability_snapshot']['method_version']=='0.1.0'
    with pytest.raises(FileExistsError):
        prepare_contract(EXAMPLE,p,**kwargs())

def test_unknown(tmp_path):
    args=kwargs(); args['requested']=['MISSING']
    p=prepare_contract(EXAMPLE,tmp_path/'contract.json',**args)
    assert json.loads(p.read_text())['items'][0]['blockers']==['CAPABILITY_NOT_REGISTERED']

def test_declared_not_approved(tmp_path):
    data,_=load_registry(EXAMPLE)
    row=data['capabilities'][0]
    row.update(method_status='METHOD_CONFIRMED',scope_status='DECLARED_IN_SCOPE',
        method_record_reference='M-1',method_authorizer='A',
        scope_reference='S-1',scope_reviewer='B')
    source=tmp_path/'registry.yaml'; source.write_text(yaml.safe_dump(data))
    p=prepare_contract(source,tmp_path/'contract.json',**kwargs())
    record=json.loads(p.read_text())
    assert record['status']=='REVIEW_REQUIRED'
    assert record['items'][0]['blockers']==[]

def test_incomplete_declaration():
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['scope_status']='DECLARED_IN_SCOPE'
    with pytest.raises(ValueError): validate_registry(data)

def test_duplicate():
    data,_=load_registry(EXAMPLE)
    data['capabilities'].append(copy.deepcopy(data['capabilities'][0]))
    with pytest.raises(ValueError): validate_registry(data)

def test_bad_method():
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['method_type']='SHELL'
    with pytest.raises(ValueError): validate_registry(data)

def test_csv_formula(tmp_path):
    data,_=load_registry(EXAMPLE)
    data['capabilities'][0]['parameter']='=1+1'
    src=tmp_path/'registry.yaml'; src.write_text(yaml.safe_dump(data))
    dst=export_matrix(src,tmp_path/'matrix.csv')
    with dst.open(encoding='utf-8-sig') as f:
        assert next(csv.DictReader(f))['parameter']=="'=1+1"

def test_symlink(tmp_path):
    p=tmp_path/'link.yaml'; p.symlink_to(EXAMPLE)
    with pytest.raises(ValueError): load_registry(p)

def test_duplicate_requested(tmp_path):
    args=kwargs(); args['requested']*=2
    with pytest.raises(ValueError): prepare_contract(EXAMPLE,tmp_path/'contract.json',**args)


@pytest.fixture
def controlled(tmp_path):
    import hashlib

    registry, _ = load_registry(EXAMPLE)
    content = "合成文控校验材料，非 GB/T 45654-2025 标准原文。".encode()
    copy_file = tmp_path / "controlled.txt"
    copy_file.write_bytes(content)
    registry["controlled_sources"] = [{
        "id": "DEMO-SOURCE", "standard": "GB/T 45654-2025", "edition": "2025",
        "document_reference": "SYNTHETIC:DOC", "lawful_access_reference": "SYNTHETIC:ORIGINAL",
        "sha256": hashlib.sha256(content).hexdigest(),
    }]
    registry["capabilities"][0].update(
        standard="GB/T 45654-2025", edition="2025", clause="TEST-FIXTURE-NO-STANDARD-CLAUSE",
        method_status="METHOD_CONFIRMED", scope_status="DECLARED_IN_SCOPE",
        method_record_reference="SYNTHETIC:METHOD", method_authorizer="ALICE",
        scope_reference="SYNTHETIC:SCOPE", scope_reviewer="BOB",
        controlled_mapping={
            "source_id": "DEMO-SOURCE", "applicability": "仅测试数据结构",
            "exclusions": "实际标准条款全未覆盖", "clause_review_reference": "SYNTHETIC:REVIEW",
            "prepared_by": "ALICE", "reviewed_by": "BOB",
            "method_conditions_reference": "SYNTHETIC:CONDITIONS",
            "equipment_check_reference": "SYNTHETIC:EQUIPMENT",
            "comparison_reference": "SYNTHETIC:COMPARISON", "acceptance_reference": "SYNTHETIC:ACCEPT",
        },
    )
    return registry, copy_file


def test_controlled_contract_cli(controlled, tmp_path, capsys):
    from asl.cli import main

    registry, copy_file = controlled
    source = tmp_path / "registry.yaml"
    source.write_text(yaml.safe_dump(registry))
    output = tmp_path / "review.json"
    args = ["contract", "--registry", str(source), "--project", "P", "--client", "C",
            "--sample", "S", "--version", "1", "--operator", "A", "--authorization", "DEMO-AUTH",
            "--capability", "ASL-DEMO-RAG-001", "--standard-copy", "DEMO-SOURCE", str(copy_file)]
    assert main([*args, "--out", str(output)]) == 0
    record = json.loads(output.read_text())
    assert record["status"] == "REVIEW_REQUIRED"
    assert record["verified_standard_sources"] == registry["controlled_sources"]
    assert record["items"][0]["capability_snapshot"]["controlled_mapping"] == (
        registry["capabilities"][0]["controlled_mapping"]
    )
    assert str(copy_file) not in output.read_text()
    assert copy_file.read_text() not in output.read_text()
    copy_file.write_text("different content")
    bad_output = tmp_path / "bad.json"
    assert main([*args, "--out", str(bad_output)]) == 2
    assert "摘要不一致" in capsys.readouterr().err
    assert not bad_output.exists()


def test_national_method_requires_mapping_and_copy(controlled, tmp_path):
    registry, _ = controlled
    source = tmp_path / "registry.yaml"
    source.write_text(yaml.safe_dump(registry))
    no_copy = prepare_contract(source, tmp_path / "no-copy.json", **kwargs())
    assert json.loads(no_copy.read_text())["items"][0]["blockers"] == ["STANDARD_COPY_NOT_VERIFIED"]
    registry["capabilities"][0].pop("controlled_mapping")
    source.write_text(yaml.safe_dump(registry))
    old_format = prepare_contract(source, tmp_path / "old-format.json", **kwargs())
    assert json.loads(old_format.read_text())["items"][0]["blockers"] == ["CONTROLLED_MAPPING_REQUIRED"]


@pytest.mark.parametrize("failure,error", [
    ("reference", "版次不一致"), ("same_reviewer", "必须独立"), ("acceptance", "acceptance_reference"),
    ("alias", "标准编号"), ("digest", "摘要格式错误"),
])
def test_bad_controlled_records(controlled, failure, error):
    registry, _ = controlled
    row = registry["capabilities"][0]
    mapping = row["controlled_mapping"]
    if failure == "reference":
        registry["controlled_sources"][0]["edition"] = "2024"
    elif failure == "same_reviewer":
        mapping["reviewed_by"] = " alice "
    elif failure == "acceptance":
        mapping.pop("acceptance_reference")
    elif failure == "alias":
        row["standard"] = "ＧＢ／Ｔ45654－2025"
    elif failure == "digest":
        registry["controlled_sources"][0]["sha256"] = "f" * 63
    with pytest.raises(ValueError, match=error):
        validate_registry(registry)


def test_controlled_project_contract_uses_same_gate(controlled, tmp_path):
    from asl.cli import main
    from asl.projects import ProjectStore, initialize

    registry, copy_file = controlled
    source = tmp_path / "registry.yaml"
    source.write_text(yaml.safe_dump(registry))
    db = initialize(tmp_path / "projects.sqlite")
    args = ["--registry", str(source), "--client", "C", "--sample", "S", "--version", "1",
            "--analyst", "alice", "--reviewer", "bob", "--approver", "charlie",
            "--authorization", "DEMO-AUTH", "--capability", "ASL-DEMO-RAG-001"]
    cmd = ["project", "--db", str(db), "create"]
    assert main([*cmd, "NO-COPY", *args]) == 0
    verify_copy = ["--standard-copy", "DEMO-SOURCE", str(copy_file)]
    assert main([*cmd, "VERIFIED", *args, *verify_copy]) == 0
    store = ProjectStore(db)
    with pytest.raises(ValueError, match="阻塞项"):
        store.review_contract("NO-COPY", "bob", "未核查副本")
    store.review_contract("VERIFIED", "bob", "比对合成记录")
    snapshot = store.snapshot("VERIFIED", "charlie")
    assert snapshot["state"] == "CONTRACT_REVIEWED"
    assert snapshot["contract"]["verified_standard_sources"] == registry["controlled_sources"]
    assert str(copy_file) not in json.dumps(snapshot)
