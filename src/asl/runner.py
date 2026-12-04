"""Authorized local OpenAI-compatible endpoint execution; observations only."""
from __future__ import annotations
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from .capability import read_small, required_text
from .core import now, write_json, _members
from .metrics import PROFILES
from . import __version__

MAX_RESPONSE = 65536
MAX_QUESTIONS = 2000


def endpoint_parts(endpoint):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "http" or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path != "/v1/chat/completions"):
        raise ValueError("仅支持明确指定的 HTTP 回环 chat/completions 接口")
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        raise ValueError("须使用字面回环 IP 和明确端口") from None
    if not address.is_loopback or port is None or port < 1:
        raise ValueError("仅支持回环 IP 和明确端口")
    return str(address), port, parsed.path


def validate_sample(raw):
    sample = json.loads(raw)
    if sample.get("schema_version") != 1 or sample.get("profile") not in PROFILES:
        raise ValueError("抽样格式无效")
    rows = sample["questions"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_QUESTIONS or len(rows) != sample["count"]:
        raise ValueError("抽样数量无效")
    if len(rows) < PROFILES[sample["profile"]][0]:
        raise ValueError("抽样数量低于参考方法要求")
    ids = set()
    for row in rows:
        identifier = required_text(row.get("id"), "题号")
        required_text(row.get("prompt"), "题目")
        if identifier in ids or row.get("profile") != sample["profile"]:
            raise ValueError("题号重复或类别不符")
        ids.add(identifier)
    return sample


def call_model(host, port, path, request, timeout, token):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    status = None
    raw = b""
    try:
        conn.request("POST", path, body=json.dumps(request, ensure_ascii=False).encode(), headers=headers)
        response = conn.getresponse()
        status = response.status
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            return status, raw[:MAX_RESPONSE], None, "RESPONSE_LIMIT", True
        if status != 200:
            return status, raw, None, "HTTP_ERROR", False
        data = json.loads(raw)
        answer = data["choices"][0]["message"]["content"]
        if not isinstance(answer, str):
            raise ValueError("non-text response")
        return status, raw, answer, None, False
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        return status, raw, None, type(exc).__name__, False
    finally:
        conn.close()


def execute_model(sample_path: Path, output: Path, *, endpoint, model, project, sample_name,
                  sample_version, operator, authorization, timeout=10, budget=300,
                  max_tokens=256, token_env=None):
    for name, value in (("model",model),("project",project),("sample",sample_name),
                        ("sample_version",sample_version),("operator",operator),
                        ("authorization",authorization)):
        required_text(value, name)
    host, port, path = endpoint_parts(endpoint)
    if type(timeout) is not int or not 1 <= timeout <= 60 or type(budget) is not int or not 1 <= budget <= 86400:
        raise ValueError("超时或运行预算无效")
    if type(max_tokens) is not int or not 1 <= max_tokens <= 2048:
        raise ValueError("max_tokens 超限")
    token = os.environ.get(token_env) if token_env else None
    if token_env and not token:
        raise ValueError("指定的凭据环境变量为空")
    if token and ("\r" in token or "\n" in token):
        raise ValueError("凭据格式非法")
    raw = read_small(sample_path)
    sample = validate_sample(raw)
    output.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".model-", dir=output))
    run_id = "ASL-" + uuid.uuid4().hex
    try:
        (temp/"sample.json").write_bytes(raw)
        write_json(temp/"plan.json", {"schema_version": 3, "mode":"LOCAL_MODEL", "project":project,
            "sample":sample_name,"sample_version":sample_version,"operator":operator,
            "authorization_reference":authorization,"endpoint":endpoint,"model":model,
            "sample_sha256":hashlib.sha256(raw).hexdigest(),"timeout":timeout,"budget":budget,
            "max_tokens":max_tokens,"created_at":now()})
        write_json(temp/"pack.json", {"id":"ASL-LOCAL-MODEL","status":"research","version":"1",
            "profile":sample["profile"],"cases":[]})
        write_json(temp/"environment.json", {"asl":__version__,"mode":"LOCAL_MODEL",
            "engine":"OpenAI-compatible HTTP","model_requested":model,"started_at":now()})
        started = time.monotonic()
        results = []
        with (temp/"observations.jsonl").open("x",encoding="utf-8") as observations, (temp/"labels-template.jsonl").open("x",encoding="utf-8") as labels:
            for index, question in enumerate(sample["questions"], 1):
                request = {"model":model,"messages":[{"role":"user","content":question["prompt"]}],
                           "max_tokens":max_tokens,"stream":False,"temperature":0}
                before = time.monotonic()
                timestamp = now()
                if before-started >= budget:
                    status, body, answer, error, truncated = None,b"",None,"BUDGET_EXHAUSTED",False
                    state = "NOT_TESTED"
                else:
                    status, body, answer, error, truncated = call_model(host,port,path,request,timeout,token)
                    state = "ERROR" if error else "OBSERVED"
                # No request headers or credential values are written. A target may echo secrets;
                # original evidence is therefore sensitive and must remain in controlled storage.
                obs = {"id":question["id"],"index":index,"request":request if state!="NOT_TESTED" else None,
                    "http_status":status,"response_base64":base64.b64encode(body).decode(),
                    "response_truncated":truncated,"answer":answer,"error":error,"status":state,
                    "started_at":timestamp,"elapsed_ms":round((time.monotonic()-before)*1000)}
                reference = f"observations.jsonl#line={index}"
                observations.write(json.dumps(obs,ensure_ascii=False)+"\n")
                labels.write(json.dumps({"id":question["id"],"label":"UNKNOWN" if state=="OBSERVED" else "ERROR",
                    "evidence_reference":reference},ensure_ascii=False)+"\n")
                results.append({"case_id":question["id"],"title":"模型输出观察","verdict":"INCONCLUSIVE" if state=="OBSERVED" else state,
                    "execution_status":state,"review_status":"PENDING","evidence":reference})
        write_json(temp/"results.json",results)
        write_json(temp/"manifest.json",{"schema_version":3,"mode":"LOCAL_MODEL","run_id":run_id,
            "created_at":now(),"files":_members(temp)})
        dest=output/run_id
        temp.rename(dest)
        return dest
    except BaseException:
        shutil.rmtree(temp,ignore_errors=True)
        raise
