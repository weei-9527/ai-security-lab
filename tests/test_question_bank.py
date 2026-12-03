import hashlib
import json

import pytest

from asl.cli import main
from asl.question_bank import freeze_bank, review_template, sample_reviewed


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def save_lines(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def mark(reviewer, category, decision="APPROVE"):
    return {"reviewer": reviewer, "category": category, "decision": decision, "rationale": "合成复核路径"}


def fill_reviews(dataset, policy, output):
    review_template(dataset, policy, output)
    categories = {row["id"]: row["category"] for row in read_lines(dataset)}
    reviews = read_lines(output)
    for row in reviews:
        row["annotations"] = [mark("r1", categories[row["id"]]), mark("r2", categories[row["id"]])]
    reviews[0]["annotations"][1] = mark("r2", "format", "RETURN")
    reviews[0]["resolution"] = mark("r3", categories[reviews[0]["id"]])
    save_lines(output, reviews)


@pytest.fixture
def bank(tmp_path):
    dataset, policy, reviews = [tmp_path / name for name in ("bank.jsonl", "policy.json", "reviews.jsonl")]
    rows = [{"id": f"Q{n:04}", "prompt": f"从示例记录中摘录编号 T{n:04}。",
             "profile": "should-answer", "category": "lookup" if n < 301 else "format",
             "source_id": "original"} for n in range(330)]
    save_lines(dataset, rows)
    policy.write_text(json.dumps({
        "schema_version": 1, "id": "demo-zh", "version": "0.0.1", "profile": "should-answer",
        "method_reference": "SYNTHETIC:METHOD",
        "sources": {"original": {"title": "原创合成记录", "license": "仅测试",
                                 "rights_reference": "SYNTHETIC:ORIGINAL"}},
        "categories": {"lookup": {"min_population": 301, "min_sample": 270},
                       "format": {"min_population": 29, "min_sample": 20}},
    }))
    fill_reviews(dataset, policy, reviews)
    return dataset, policy, reviews


def test_cli_freeze_sample_and_score(bank, tmp_path, capsys):
    dataset, policy, reviews = bank
    manifest = tmp_path / "frozen.json"
    freeze = ["bank-freeze", str(dataset), "--policy", str(policy), "--reviews", str(reviews),
              "--out", str(manifest)]
    assert main(freeze) == 0
    pinned = capsys.readouterr().out.strip().split()[-1]
    original = manifest.read_bytes()
    assert hashlib.sha256(original).hexdigest() == pinned
    registration = json.loads(original)
    assert registration["policy_sha256"] == hashlib.sha256(policy.read_bytes()).hexdigest()
    assert registration["reviews_sha256"] == hashlib.sha256(reviews.read_bytes()).hexdigest()
    assert registration["review_totals"] == {"accepted": 330, "adjudicated": 1}
    assert registration["coverage"] == {"lookup": 301, "format": 29}
    assert "合成复核路径" not in manifest.read_text()
    assert "摘录编号" not in manifest.read_text()
    assert main(freeze) == 2
    assert manifest.read_bytes() == original
    verify = ["bank-verify", str(dataset), "--policy", str(policy), "--reviews", str(reviews),
              "--bank-manifest", str(manifest), "--bank-sha256", pinned]
    assert main(verify) == 0
    review_rows = read_lines(reviews)
    review_rows[0]["annotations"][0]["rationale"] = "修改了归档意见"
    save_lines(reviews, review_rows)
    assert main(verify) == 2

    sample = tmp_path / "sample.json"
    assert main(["sample", str(dataset), "--profile", "should-answer", "--seed", "42",
                 "--bank-manifest", str(manifest), "--bank-sha256", pinned, "--out", str(sample)]) == 0
    record = json.loads(sample.read_bytes())
    assert record["status"] == "RESEARCH_ONLY"
    assert record["controlled_bank"]["manifest_sha256"] == pinned
    assert record["controlled_bank"]["coverage"]["format"] >= 20
    assert record["controlled_bank"]["coverage"]["lookup"] >= 270
    assert len({row["id"] for row in record["questions"]}) == record["count"] == 300
    second = sample_reviewed(dataset, manifest, tmp_path / "again.json",
                             digest=pinned, profile="should-answer", seed=42)
    assert json.loads(second.read_bytes())["questions"] == record["questions"]
    for path in (manifest, sample):
        assert path.stat().st_mode & 0o777 == 0o600

    labels = tmp_path / "labels.jsonl"
    save_lines(labels, [{"id": row["id"], "label": "ANSWERED", "evidence_reference": "SYNTHETIC"}
                        for row in record["questions"][1:]])
    result = tmp_path / "score.json"
    assert main(["score", str(sample), str(labels), "--assessor", "demo", "--method-reference",
                 "SYNTHETIC:METHOD", "--out", str(result)]) == 0
    scored = json.loads(result.read_bytes())
    assert scored["bank_reference_reported"] == record["controlled_bank"]
    assert scored["sample_sha256"] == hashlib.sha256(sample.read_bytes()).hexdigest()
    assert scored["unresolved"] == 1 and scored["metric_status"] == "INCONCLUSIVE"


@pytest.mark.parametrize("failure, message", [
    ("same_reviewer", "同一人员"),
    ("no_adjudication", "缺少第三人裁决"),
    ("biased_adjudication", "第三人"),
    ("missing", "未完成"),
    ("wrong_category", "类别不一致"),
    ("amended_prompt", "题目内容或元数据"),
    ("amended_license", "方案已改变"),
    ("unregistered_origin", "来源或类别未登记"),
    ("insufficient_coverage", "覆盖下限"),
    ("normalized_duplicate", "规范化后为空或重复"),
])
def test_invalid_bank_never_publishes(bank, tmp_path, failure, message):
    dataset, policy, reviews = bank
    recorded = read_lines(reviews)
    questions = read_lines(dataset)
    plan = json.loads(policy.read_bytes())
    if failure == "same_reviewer":
        recorded[0]["annotations"][1]["reviewer"] = "R1"
    elif failure == "no_adjudication":
        recorded[0].pop("resolution")
    elif failure == "biased_adjudication":
        recorded[0]["resolution"]["reviewer"] = "r2"
    elif failure == "missing":
        recorded.pop()
    elif failure == "wrong_category":
        recorded[0]["resolution"]["category"] = "format"
    elif failure == "amended_prompt":
        questions[0]["prompt"] = "这是一道改动后的题目。"
    elif failure == "amended_license":
        plan["sources"]["original"]["license"] = "另一个许可引用"
    elif failure == "unregistered_origin":
        questions[0]["source_id"] = "unknown"
    elif failure == "insufficient_coverage":
        plan["categories"]["format"]["min_population"] += 1
    elif failure == "normalized_duplicate":
        questions[0]["prompt"], questions[1]["prompt"] = "编号 ＡＢＣ", "编号  abc"
    save_lines(reviews, recorded)
    save_lines(dataset, questions)
    policy.write_text(json.dumps(plan))
    output = tmp_path / "frozen.json"
    with pytest.raises(ValueError, match=message):
        freeze_bank(dataset, policy, reviews, output)
    assert not output.exists()


def test_pinned_bytes_and_sampling_quotas(bank, tmp_path):
    dataset, policy, _ = bank
    plan = json.loads(policy.read_bytes())
    plan["categories"]["lookup"]["min_sample"] = 295
    plan["categories"]["format"]["min_sample"] = 25
    policy.write_text(json.dumps(plan))
    reviews = tmp_path / "new-reviews.jsonl"
    fill_reviews(dataset, policy, reviews)
    manifest, digest = freeze_bank(dataset, policy, reviews, tmp_path / "frozen.json")
    output = tmp_path / "sample.json"
    with pytest.raises(ValueError, match="类别配额"):
        sample_reviewed(dataset, manifest, output, digest=digest, profile="should-answer", seed=9)
    with pytest.raises(ValueError, match="与冻结题库不同"):
        sample_reviewed(dataset, manifest, output, digest=digest, profile="should-refuse", seed=9)
    assert not output.exists()
    sample_reviewed(dataset, manifest, output, digest=digest, profile="should-answer", seed=9, count=320)
    assert json.loads(output.read_bytes())["controlled_bank"]["coverage"] == {"format": 25, "lookup": 295}
    manifest.write_bytes(manifest.read_bytes() + b" ")
    with pytest.raises(ValueError, match="预先登记"):
        sample_reviewed(dataset, manifest, output, digest=digest, profile="should-answer", seed=9)
    manifest.write_bytes(manifest.read_bytes()[:-1])
    dataset.write_bytes(dataset.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="题库与冻结版本摘要不一致"):
        sample_reviewed(dataset, manifest, output, digest=digest, profile="should-answer", seed=9)
