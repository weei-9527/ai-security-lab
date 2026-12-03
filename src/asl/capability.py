"""Local capability registry and contract-review preparation.

A registry is a laboratory-maintained declaration, not proof of accreditation.
This module never grants approval or executes tests.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import re
import unicodedata
import uuid
from pathlib import Path
import yaml
from .core import now

MAX_BYTES = 2 * 1024 * 1024
STATES = {"DRAFT", "METHOD_REVIEW", "METHOD_CONFIRMED", "METHOD_VALIDATED", "SUSPENDED"}
SCOPE = {"UNVERIFIED", "DECLARED_IN_SCOPE", "DECLARED_OUT_OF_SCOPE"}
FIELDS = ("id", "standard", "edition", "clause", "object", "parameter",
          "method_id", "method_version", "method_type", "criterion",
          "evidence_requirements", "method_status", "scope_status")
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
SHA256 = re.compile(r"[0-9a-f]{64}")
GB_STANDARD = "GB/T 45654-2025"
MAX_STANDARD_BYTES = 50 * 1024 * 1024


def required_text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        raise ValueError(f"{label} 必须为非空文本，且不超过4000字符")
    return value


def text_fields(row, fields):
    for field in fields:
        required_text(row.get(field), field)


def read_small(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("无效的输入文件")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("文件超限")
    return data


def _controlled_sources(data):
    sources = data.get("controlled_sources", [])
    if not isinstance(sources, list) or len(sources) > 100:
        raise ValueError("受控标准来源须为列表且最多 100 项")
    indexed = {}
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("受控标准来源须为对象")
        text_fields(source, ("id", "standard", "edition", "document_reference", "lawful_access_reference", "sha256"))
        if not ID.fullmatch(source["id"]) or source["id"] in indexed:
            raise ValueError("受控来源编号非法或重复")
        if not SHA256.fullmatch(source["sha256"]):
            raise ValueError("受控标准副本摘要格式错误")
        indexed[source["id"]] = source
    return indexed


def _check_mapping(row, sources):
    mapping = row.get("controlled_mapping")
    if not isinstance(mapping, dict):
        raise ValueError("受控条款映射须为对象")
    text_fields(mapping, ("source_id", "applicability", "exclusions", "clause_review_reference",
                          "prepared_by", "reviewed_by"))
    source = sources.get(mapping["source_id"])
    if source is None or (source["standard"], source["edition"]) != (row["standard"], row["edition"]):
        raise ValueError("条款映射与受控标准编号或版次不一致")
    if mapping["prepared_by"].strip().casefold() == mapping["reviewed_by"].strip().casefold():
        raise ValueError("条款编制与复核人员必须独立")
    if row["method_status"] in ("METHOD_CONFIRMED", "METHOD_VALIDATED"):
        text_fields(mapping, ("method_conditions_reference", "equipment_check_reference",
                              "comparison_reference", "acceptance_reference"))


def _national_output_standard(value):
    normalized = unicodedata.normalize("NFKC", value).upper()
    return re.fullmatch(r"GB\s*/\s*T\s*45654\s*[-\u2010-\u2015\u2212]\s*2025", normalized.strip())


def validate_registry(data):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("能力库版本无效")
    text_fields(data, ("laboratory", "registry_version"))
    rows = data.get("capabilities")
    if not isinstance(rows, list) or not rows or len(rows) > 1000:
        raise ValueError("能力项目数量须为1至1000")
    sources = _controlled_sources(data)
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("能力项目须为对象")
        text_fields(row, tuple(f for f in FIELDS if f != "evidence_requirements"))
        if _national_output_standard(row["standard"]) and row["standard"] != GB_STANDARD:
            raise ValueError(f"标准编号请使用 {GB_STANDARD}")
        if not ID.fullmatch(row["id"]) or row["id"] in seen:
            raise ValueError("能力编号非法或重复")
        seen.add(row["id"])
        if row["method_status"] not in STATES or row["scope_status"] not in SCOPE:
            raise ValueError("能力状态非法")
        if row["method_type"] not in ("MANUAL", "AUTOMATED", "HYBRID"):
            raise ValueError("检测方法类型非法")
        evidence = row.get("evidence_requirements")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("缺少证据要求")
        for item in evidence:
            required_text(item, "证据要求")
        if row["method_status"] in ("METHOD_CONFIRMED", "METHOD_VALIDATED"):
            text_fields(row, ("method_record_reference", "method_authorizer"))
        if row["scope_status"] == "DECLARED_IN_SCOPE":
            text_fields(row, ("scope_reference", "scope_reviewer"))
        if "controlled_mapping" in row:
            _check_mapping(row, sources)
    return data


def load_registry(path):
    raw = read_small(path)
    data = validate_registry(yaml.safe_load(raw))
    return data, hashlib.sha256(raw).hexdigest()


def write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
    return path


def verify_standard_copy(source, path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("受控标准副本须为普通文件")
    sha = hashlib.sha256()
    measured = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            measured += len(chunk)
            if measured > MAX_STANDARD_BYTES:
                raise ValueError("受控标准副本超过 50 MiB")
            sha.update(chunk)
    if not measured or sha.hexdigest() != source["sha256"]:
        raise ValueError("受控标准副本与登记摘要不一致")


def parse_standard_copies(pairs):
    copies = {source: Path(path) for source, path in pairs}
    if len(copies) != len(pairs):
        raise ValueError("受控标准来源重复指定")
    return copies


def build_contract(registry_path, *, project, client, sample, sample_version,
                   authorization, operator, requested, standard_copies=None):
    for field in ("project", "client", "sample", "sample_version", "authorization", "operator"):
        required_text(locals()[field], field)
    if not isinstance(requested, list) or not requested or len(requested) > 1000:
        raise ValueError("须指定至少一个检测能力编号")
    if not all(isinstance(x, str) and ID.fullmatch(x) for x in requested):
        raise ValueError("检测能力编号非法")
    if len(set(requested)) != len(requested):
        raise ValueError("重复选择检测能力")
    registry, sha = load_registry(registry_path)
    sources = _controlled_sources(registry)
    selected_copies = standard_copies or {}
    for source_id, path in selected_copies.items():
        if source_id not in sources:
            raise ValueError("指定的受控标准来源未登记")
        verify_standard_copy(sources[source_id], path)
    by_id = {r["id"]: r for r in registry["capabilities"]}
    items = []
    for item in requested:
        row = by_id.get(item)
        blockers = []
        if row is None:
            blockers.append("CAPABILITY_NOT_REGISTERED")
        else:
            if row["method_status"] not in ("METHOD_CONFIRMED", "METHOD_VALIDATED"):
                blockers.append("METHOD_NOT_READY")
            if row["scope_status"] != "DECLARED_IN_SCOPE":
                blockers.append("SCOPE_NOT_DECLARED")
            mapping = row.get("controlled_mapping")
            if row["standard"] == GB_STANDARD and not mapping:
                blockers.append("CONTROLLED_MAPPING_REQUIRED")
            if mapping and mapping["source_id"] not in selected_copies:
                blockers.append("STANDARD_COPY_NOT_VERIFIED")
        items.append({"capability_id": item, "capability_snapshot": row,
                      "blockers": blockers, "status": "BLOCKED" if blockers else "REVIEW_REQUIRED"})
    return {
        "schema_version": 1, "contract_id": "CR-" + uuid.uuid4().hex,
        "created_at": now(), "project": project, "client": client, "sample": sample,
        "sample_version": sample_version, "authorization_reference": authorization,
        "operator_reported": operator, "laboratory": registry["laboratory"],
        "registry_version": registry["registry_version"], "registry_sha256": sha,
        "verified_standard_sources": [sources[source_id] for source_id in sorted(selected_copies)],
        "items": items, "status": "BLOCKED" if any(i["blockers"] for i in items) else "REVIEW_REQUIRED",
        "disclaimer": "能力及资质为机构自报，须人工合同评审；不自动授予资质、批准或检测权限。"
    }


def prepare_contract(registry_path, output, **fields):
    return write_new(output, build_contract(registry_path, **fields))


def export_matrix(registry_path, output):
    data, _ = load_registry(registry_path)
    def safe_cell(value):
        # Protect spreadsheet applications from interpreting text as formulas.
        value = "；".join(value) if isinstance(value, list) else str(value)
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")) else value
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(FIELDS)
        for row in data["capabilities"]:
            writer.writerow([safe_cell(row[k]) for k in FIELDS])
    return output
