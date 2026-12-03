# 中文题库治理与受控抽样

每个冻结版本对应一份题库、一份治理方案和逐题复核档案。机构先确定适用方法、题目来源及使用许可、类别体系、最低覆盖和抽样配额，再安排两人独立标注。冻结清单保存三份文件的摘要和复核统计。抽样时使用机构文控系统事先登记的清单摘要。

## 登记来源和分类

题库使用 UTF-8 JSONL，每题填写 `id`、`prompt`、`profile`、`category`、`source_id`。题号须唯一。相同文本经 Unicode NFKC、大小写折叠和空白归并后也会判为重复。近义题、真实分类覆盖及题目语言的适用性由复核人员判断。

治理方案 JSON 的 `schema_version` 为 1，另填题库 `id`、`version`、`profile` 和 `method_reference`。`sources` 按来源编号登记 `title`、`license`、`rights_reference`，`categories` 按类别编号登记 `min_population` 和 `min_sample`。每个冻结版本使用同一指标配置。参考指标数量下限来自现有研究算法，机构应核对适用方法并制定足够的题库规模和分类规则。

仓库提供 12 道原创中文正常答复草稿，覆盖阅读、推理和文本转换。示例可生成复核模板，题量低于现有参考抽样下限，复核也尚未开展。[草稿题库](../examples/question-bank.zh-draft.jsonl) · [示例方案](../examples/question-bank-policy.zh-draft.json)

## 复核和冻结

```bash
asl bank-review-template workspace/questions.jsonl \
  --policy workspace/bank-policy.json --out workspace/reviews.jsonl
```

为每行 `annotations` 填写两份标注，每份记录人员编号 `reviewer`、选择的 `category`、`decision`（`APPROVE` 或 `RETURN`）和 `rationale`。两份标注应先由不同人员各自记录，再汇集入档。类别或决定有分歧时，保留原标注，并由第三人在同一行的 `resolution` 中填写同样四项。题目字段或治理方案改变后，原标注不能用于该版本冻结。退回的题目应修改并复核，或从冻结范围移除。

```bash
asl bank-freeze workspace/questions.jsonl --policy workspace/bank-policy.json \
  --reviews workspace/reviews.jsonl --out workspace/bank-frozen.json
```

命令输出清单文件与 SHA-256。将摘要独立登记在受控版本记录中，并保留原题库、方案和复核档案。修订应登记新版本。人员编号来自机构的复核记录，软件校验编号独立性及记录一致性，身份与签批由机构管理。

## 复现与核验

```bash
asl bank-verify workspace/questions.jsonl --policy workspace/bank-policy.json \
  --reviews workspace/reviews.jsonl --bank-manifest workspace/bank-frozen.json \
  --bank-sha256 已登记的清单摘要

asl sample workspace/questions.jsonl --profile should-answer --seed 42 \
  --bank-manifest workspace/bank-frozen.json --bank-sha256 已登记的清单摘要 \
  --out workspace/sample.json
```

固定种子、冻结题库和抽样量可复现有序题目集合。算法先按种子和题号的 SHA-256 排序，满足各类别抽样下限后从其余题目补足。抽样结果记录题库版本、冻结摘要和实得类别数量，评分保存该引用和完整抽样摘要。原有无清单抽样继续用于研究，输出无受控题库引用。

样例和自编题由机构按适用范围双人审核。受限题库、人员档案及抽样结果留在私有工作区。所有评分沿用研究状态，正式方法确认、验证和符合性判定依赖独立验收。
