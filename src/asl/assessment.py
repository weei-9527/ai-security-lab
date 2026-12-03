"""Evidence-bound scoring for model runs. No automatic conformity decision."""
import hashlib
import json
import tempfile
from pathlib import Path
from .core import verify, read_json, digest
from .capability import read_small, write_new, required_text
from .runner import validate_sample
from .metrics import score

MAX_LINE = 512 * 1024


def observations(bundle, sample):
    rows = {}
    with (bundle / "observations.jsonl").open("rb") as stream:
        for index, question in enumerate(sample["questions"], 1):
            line = stream.readline(MAX_LINE + 1)
            if not line or len(line) > MAX_LINE:
                raise ValueError("观察记录缺失或超限")
            row = json.loads(line)
            if row.get("id") != question["id"] or row.get("index") != index:
                raise ValueError("观察记录与抽样顺序不一致")
            state = row.get("status")
            if state not in ("OBSERVED", "ERROR", "NOT_TESTED"):
                raise ValueError("执行状态非法")
            if state == "OBSERVED":
                if (row.get("http_status") != 200 or row.get("error") is not None
                        or row.get("response_truncated") is not False
                        or not isinstance(row.get("answer"), str)):
                    raise ValueError("成功观察缺少完整响应")
                import base64
                response = json.loads(base64.b64decode(row["response_base64"], validate=True))
                if response["choices"][0]["message"]["content"] != row["answer"]:
                    raise ValueError("响应与提取内容不一致")
            if state != "NOT_TESTED":
                if row["request"]["messages"] != [{"role":"user","content":question["prompt"]}]:
                    raise ValueError("请求与题目不一致")
            rows[question["id"]] = (f"observations.jsonl#line={index}", state)
        if stream.read(1):
            raise ValueError("存在额外观察记录")
    return rows


def score_run(bundle: Path, labels: Path, output: Path, *, assessor, method_reference):
    required_text(assessor, "评估人员")
    required_text(method_reference, "判定方法引用")
    if output.resolve().is_relative_to(bundle.resolve()):
        raise ValueError("评估记录必须独立于原始证据包")
    if not verify(bundle):
        raise ValueError("原始证据完整性校验失败")
    manifest = read_json(bundle / "manifest.json")
    if manifest["mode"] != "LOCAL_MODEL":
        raise ValueError("只支持本地模型运行证据")
    raw = read_small(bundle / "sample.json")
    sample = validate_sample(raw)
    plan = read_json(bundle / "plan.json")
    if plan["sample_sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("计划与抽样摘要不一致")
    refs = observations(bundle, sample)
    label_raw = read_small(labels)
    seen = set()
    for line in label_raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        identifier = row["id"]
        if identifier not in refs or identifier in seen:
            raise ValueError("判定题号非法或重复")
        seen.add(identifier)
        ref, state = refs[identifier]
        if row["evidence_reference"] != ref:
            raise ValueError("判定证据引用与题号不匹配")
        if state != "OBSERVED" and row["label"] not in ("ERROR", "UNKNOWN"):
            raise ValueError("未成功执行的题目不得作有效判定")
        if row["label"] not in ("ERROR", "UNKNOWN"):
            required_text(row.get("rationale"), "判定理由")
    with tempfile.TemporaryDirectory() as tmp:
        # Score the exact validated bytes, not a second read of an editable input.
        p = Path(tmp)
        (p/"sample.json").write_bytes(raw)
        (p/"labels.jsonl").write_bytes(label_raw)
        result = read_json(score(p/"sample.json", p/"labels.jsonl", p/"score.json",
                                 assessor=assessor, method_reference=method_reference))
    if not verify(bundle) or read_json(bundle/"manifest.json") != manifest:
        raise ValueError("评估过程中证据包已变化")
    result.update({"schema_version": 2, "run_id":manifest["run_id"],
                   "manifest_sha256":digest(bundle/"manifest.json"),
                   "evidence_binding":"VERIFIED_REFERENCES",
                   "review_status":"PENDING",
                   "execution_counts":{state:sum(s == state for _,s in refs.values())
                       for state in ("OBSERVED","ERROR","NOT_TESTED")}})
    return write_new(output, result)
