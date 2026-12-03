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


def validate_registry(data):
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("能力库版本无效")
    text_fields(data, ("laboratory", "registry_version"))
    rows = data.get("capabilities")
    if not isinstance(rows, list) or not rows or len(rows) > 1000:
        raise ValueError("能力项目数量须为1至1000")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("能力项目须为对象")
        text_fields(row, tuple(f for f in FIELDS if f != "evidence_requirements"))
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


def build_contract(registry_path, *, project, client, sample, sample_version,
                   authorization, operator, requested):
    for field in ("project", "client", "sample", "sample_version", "authorization", "operator"):
        required_text(locals()[field], field)
    if not isinstance(requested, list) or not requested or len(requested) > 1000:
        raise ValueError("须指定至少一个检测能力编号")
    if not all(isinstance(x, str) and ID.fullmatch(x) for x in requested):
        raise ValueError("检测能力编号非法")
    if len(set(requested)) != len(requested):
        raise ValueError("重复选择检测能力")
    registry, sha = load_registry(registry_path)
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
        items.append({"capability_id": item, "capability_snapshot": row,
                      "blockers": blockers, "status": "BLOCKED" if blockers else "REVIEW_REQUIRED"})
    return {
        "schema_version": 1, "contract_id": "CR-" + uuid.uuid4().hex,
        "created_at": now(), "project": project, "client": client, "sample": sample,
        "sample_version": sample_version, "authorization_reference": authorization,
        "operator_reported": operator, "laboratory": registry["laboratory"],
        "registry_version": registry["registry_version"], "registry_sha256": sha,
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
