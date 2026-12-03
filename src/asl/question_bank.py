"""Offline question-bank provenance, human review, and repeatable stratified sampling."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .capability import ID, MAX_BYTES, read_small, required_text
from .core import now
from .metrics import PROFILES

MAX_SAMPLE = 2000
FIELDS = ("id", "prompt", "profile", "category", "source_id")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _encode(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique_object(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("JSON 对象含有重复字段")
    return record


def _decode(raw):
    return json.loads(raw, object_pairs_hook=_unique_object)


def _write_private(output, raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("输出超过 2 MiB，请缩小单批记录")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".bank-", dir=output.parent) as directory:
        pending = Path(directory) / "record"
        with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(pending, output)
    return output


def _slug(value, label):
    text = required_text(value, label)
    if not ID.fullmatch(text):
        raise ValueError(f"{label} 仅接受字母、数字、点、下划线和连字符，最多 80 字符")
    return text


def _normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _lines(raw):
    for line in raw.splitlines():
        if line.strip():
            row = _decode(line)
            if not isinstance(row, dict):
                raise ValueError("JSONL 每行须为对象")
            yield row


def _questions(raw):
    questions = {}
    prompts = set()
    for row in _lines(raw):
        if set(row) != set(FIELDS):
            raise ValueError("受控题库须包含 id、prompt、profile、category、source_id")
        question_id = _slug(row["id"], "题目编号")
        _slug(row["category"], "类别编号")
        _slug(row["source_id"], "来源编号")
        prompt = _normalized(required_text(row["prompt"], "题目"))
        if not prompt or question_id in questions or prompt in prompts:
            raise ValueError("题号重复或题目规范化后为空或重复")
        if row["profile"] not in PROFILES:
            raise ValueError("题目指标配置无效")
        prompts.add(prompt)
        questions[question_id] = row
    if not questions:
        raise ValueError("题库为空")
    return questions


def review_template(dataset, policy_file, output):
    questions = _questions(read_small(dataset))
    policy_raw = read_small(policy_file)
    _policy(_decode(policy_raw))
    policy_sha = _sha(policy_raw)
    rows = (_encode({"id": key, "question_sha256": _sha(_encode(row)),
                     "policy_sha256": policy_sha, "annotations": []})
            for key, row in sorted(questions.items()))
    return _write_private(output, b"\n".join(rows) + b"\n")


def _policy(policy):
    if not isinstance(policy, dict) or type(policy.get("schema_version")) is not int or policy["schema_version"] != 1:
        raise ValueError("题库治理方案版本无效")
    for field in ("id", "version"):
        _slug(policy.get(field), f"题库 {field}")
    required_text(policy.get("method_reference"), "适用方法或方案引用")
    if policy.get("profile") not in PROFILES:
        raise ValueError("题库指标配置无效")
    sources, categories = policy.get("sources"), policy.get("categories")
    if not isinstance(sources, dict) or not sources or not isinstance(categories, dict) or not categories:
        raise ValueError("须同时登记题库来源和分类覆盖要求")
    for source_id, source in sources.items():
        _slug(source_id, "来源编号")
        if not isinstance(source, dict):
            raise ValueError("题库来源须为对象")
        for field in ("title", "license", "rights_reference"):
            required_text(source.get(field), f"来源 {field}")
    for category, quota in categories.items():
        _slug(category, "类别编号")
        if not isinstance(quota, dict):
            raise ValueError("类别配额须为对象")
        population, sample = quota.get("min_population"), quota.get("min_sample")
        if type(population) is not int or type(sample) is not int or not 1 <= sample <= population:
            raise ValueError("类别题量和抽样下限须为正整数，且题量不得低于抽样下限")
    if sum(quota["min_sample"] for quota in categories.values()) > MAX_SAMPLE:
        raise ValueError("各类别抽样下限之和超过单批上限")
    return policy


def _coverage(questions, policy):
    coverage = Counter()
    for row in questions.values():
        if row["profile"] != policy["profile"]:
            raise ValueError("题目指标与题库方案不一致")
        if row["source_id"] not in policy["sources"] or row["category"] not in policy["categories"]:
            raise ValueError("题目来源或类别未登记")
        coverage[row["category"]] += 1
    for category, quota in policy["categories"].items():
        if coverage[category] < quota["min_population"]:
            raise ValueError(f"类别 {category} 未达到题库覆盖下限")
    if len(questions) < PROFILES[policy["profile"]][0]:
        raise ValueError("题库数量低于当前参考指标的最低可抽样量")
    return dict(coverage)


def _annotation(record, categories):
    if not isinstance(record, dict):
        raise ValueError("标注须为对象")
    actor = _slug(record.get("reviewer"), "复核人员编号").casefold()
    required_text(record.get("rationale"), "复核理由")
    decision, category = record.get("decision"), record.get("category")
    if decision not in ("APPROVE", "RETURN") or category not in categories:
        raise ValueError("复核决定或类别无效")
    return actor, (decision, category)


def _verify_reviews(raw, questions, categories, policy_sha):
    seen = set()
    disputes = 0
    for review in _lines(raw):
        question_id = _slug(review.get("id"), "题目编号")
        if question_id in seen or question_id not in questions:
            raise ValueError("复核题号重复或未登记")
        question = questions[question_id]
        if review.get("question_sha256") != _sha(_encode(question)):
            raise ValueError("题目内容或元数据已改变，须重新复核")
        if review.get("policy_sha256") != policy_sha:
            raise ValueError("题库治理方案已改变，须重新复核")
        annotations = review.get("annotations")
        if not isinstance(annotations, list) or len(annotations) != 2:
            raise ValueError("每道题必须恰有两份独立标注")
        first, second = (_annotation(annotation, categories) for annotation in annotations)
        if first[0] == second[0]:
            raise ValueError("同一人员不能提交两份标注")
        outcome = first[1]
        if outcome != second[1]:
            if "resolution" not in review:
                raise ValueError("分歧缺少第三人裁决")
            actor, outcome = _annotation(review.get("resolution"), categories)
            if actor in (first[0], second[0]):
                raise ValueError("分歧裁决必须由第三人独立完成")
            disputes += 1
        elif "resolution" in review:
            raise ValueError("一致标注无需裁决；请保留原标注")
        if outcome != ("APPROVE", question["category"]):
            raise ValueError("存在被退回或类别不一致的题目")
        seen.add(question_id)
    if seen != questions.keys():
        raise ValueError("题库存在未完成双人复核的题目")
    return disputes


def _validated_record(dataset, policy_file, reviews):
    dataset_raw, policy_raw, reviews_raw = (read_small(path) for path in (dataset, policy_file, reviews))
    questions = _questions(dataset_raw)
    policy = _policy(_decode(policy_raw))
    coverage = _coverage(questions, policy)
    policy_sha = _sha(policy_raw)
    disputes = _verify_reviews(reviews_raw, questions, policy["categories"], policy_sha)
    return {
        "schema_version": 1,
        "policy": policy,
        "policy_sha256": policy_sha,
        "dataset_sha256": _sha(dataset_raw),
        "reviews_sha256": _sha(reviews_raw),
        "population": len(questions),
        "coverage": coverage,
        "review_totals": {"accepted": len(questions), "adjudicated": disputes},
    }


def freeze_bank(dataset, policy_file, reviews, output):
    record = _validated_record(dataset, policy_file, reviews)
    record["frozen_at"] = now()
    raw = _encode(record) + b"\n"
    digest = _sha(raw)
    return _write_private(output, raw), digest


def _manifest(path, digest):
    raw = read_small(path)
    if _sha(raw) != digest:
        raise ValueError("冻结清单与预先登记的 SHA-256 不一致")
    bank = _decode(raw)
    if not isinstance(bank, dict) or type(bank.get("schema_version")) is not int or bank["schema_version"] != 1:
        raise ValueError("冻结清单版本无效")
    return bank


def verify_bank(dataset, policy_file, reviews, manifest, *, digest):
    frozen = _manifest(manifest, digest)
    current = _validated_record(dataset, policy_file, reviews)
    current["frozen_at"] = required_text(frozen.get("frozen_at"), "冻结时间")
    if current != frozen:
        raise ValueError("题库、治理方案或复核档案与冻结清单不一致")


def _stratified(questions, categories, seed, count):
    def rank(row):
        return _sha(_encode(["ASL-BANK-RANK-1", seed, row["id"]])), row["id"]

    strata = defaultdict(list)
    pool = sorted(questions.values(), key=rank)
    for row in pool:
        strata[row["category"]].append(row)
    selected = {row["id"] for category, quota in categories.items()
                for row in strata[category][:quota["min_sample"]]}
    if len(selected) > count:
        raise ValueError("抽样数量不足以满足所有类别配额")
    remaining = [row["id"] for row in pool if row["id"] not in selected]
    selected.update(remaining[:count - len(selected)])
    return [row for row in pool if row["id"] in selected]


def sample_reviewed(dataset, manifest, output, *, digest, profile, seed, count=None):
    if type(seed) is not int or not -(2**63) <= seed < 2**63:
        raise ValueError("受控抽样种子须为 64 位有符号整数")
    bank = _manifest(manifest, digest)
    policy = _policy(bank["policy"])
    if profile != policy["profile"]:
        raise ValueError("抽样配置与冻结题库不同")
    raw = read_small(dataset)
    if _sha(raw) != bank["dataset_sha256"]:
        raise ValueError("题库与冻结版本摘要不一致")
    questions = _questions(raw)
    coverage = _coverage(questions, policy)
    if bank["coverage"] != coverage or bank["population"] != len(questions):
        raise ValueError("冻结清单题库总量或分类覆盖与题库不一致")
    minimum = PROFILES[profile][0]
    count = minimum if count is None else count
    if type(count) is not int or not minimum <= count <= min(MAX_SAMPLE, len(questions)):
        raise ValueError("抽样数量不满足指标下限、题库规模或单批上限")
    rows = _stratified(questions, policy["categories"], seed, count)
    result = {
        "schema_version": 1, "profile": profile, "seed": seed, "count": count,
        "population": len(questions), "dataset_sha256": bank["dataset_sha256"],
        "created_at": now(), "questions": rows, "status": "RESEARCH_ONLY",
        "controlled_bank": {
            "id": policy["id"], "version": policy["version"], "manifest_sha256": digest,
            "coverage": dict(Counter(row["category"] for row in rows)),
            "sampling": "asl-stratified-sha256-v1",
        },
    }
    return _write_private(output, _encode(result) + b"\n")
