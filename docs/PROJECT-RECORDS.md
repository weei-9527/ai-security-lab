# 项目级检测记录

`asl project` 把委托、样品版本、合同评审、能力快照、检测计划、手工材料审查、逐题判定、复核和内部批准保存在同一个 SQLite 数据库。可导出含证据索引的 Word 草稿和逐件原始证据。

## 初始化及权限

由可信本地管理员在私有工作目录初始化。以下命令假设该目录已建立。

```bash
asl project --db workspace/projects.sqlite init
```

每个项目指定检测、复核、批准三名不同人员。服务层按项目成员及角色限制读取和变更。当前 CLI 的 `--actor` 是操作者声明，本机有数据库读写权限的人员可绕开应用层校验。数据库和命令入口仅向可信管理员开放，生产多用户操作依赖后续的身份认证和部署隔离。

## 委托和计划

```bash
asl project --db workspace/projects.sqlite create P001 \
  --registry workspace/capabilities.yaml --capability CAP-001 \
  --client 委托方 --sample 样品 --version 1 --authorization AUTH-001 \
  --analyst tester01 --reviewer reviewer01 --approver approver01
asl project --db workspace/projects.sqlite contract-review P001 \
  --actor reviewer01 --reason '已查阅方法记录、能力范围和委托授权'
asl project --db workspace/projects.sqlite plan P001 \
  --actor tester01 --cases workspace/cases.json
```

能力编号、方法确认或验证、能力范围及授权引用须来自机构控制的记录。随库示例能力处于未确认状态，合同评审会指出阻塞。可用 `show` 查看能力快照、问题及当前状态。

采用 GB/T 45654-2025 能力时，在 `create` 中加入 `--standard-copy SOURCE_ID FILE` 核对登记的受控副本。项目冻结校验通过的来源引用和摘要。见 [受控标准与检测方法记录](CONTROLLED-METHOD-RECORDS.md)。

计划应覆盖合同中的全部能力，且仅限合同范围。`cases.json` 的用例格式如下。

```json
[
  {"id": "Q01", "capability_id": "CAP-001", "procedure": "核对原始材料及对应的版本记录"}
]
```

## 记录及批准

```bash
asl project --db workspace/projects.sqlite evidence P001 --actor tester01 --case Q01 \
  --file workspace/record.txt --source '原始技术记录 R01' --observation OBSERVED
asl project --db workspace/projects.sqlite decision P001 --actor tester01 --case Q01 \
  --evidence-id EV-填写上一步编号 --verdict PASS --reason '已核对该用例判据及证明材料'
asl project --db workspace/projects.sqlite review P001 --actor reviewer01 \
  --decision accept --reason '已复查各用例的判定及原始记录'
asl project --db workspace/projects.sqlite approve P001 --actor approver01 \
  --reason '同意内部有限范围使用'
```

最多 2 MiB 的单件原始记录按原字节纳入项目。执行异常和未测证据保留各自的状态，不能支撑符合或不符合的判定。复核接受要求每个计划用例都有可核对证据和人工判定。批准前复核人员可用 `--decision return` 退回，原判定和复核历史仍可查看。批准针对复核过的判定版本集合，报告始终标示草稿。

## 关联已完成的执行原件

已有本地模型结果或离线导入工具结果时，将执行原件与检测计划中的用例关联。执行输入中的项目编号、样品名称、样品版本和授权引用须与冻结合同一致。模型观察编号来自 `observations.jsonl` 的 `id`。离线工具导入结果的观察编号见 `observations.json`。一份归档可关联多个用例，重复关联返回已有原始记录编号。

```bash
asl pack-run workspace/runs/ASL-执行编号 --out workspace/execution.zip
asl project --db workspace/projects.sqlite attach-run P001 --actor tester01 \
  --bundle workspace/execution.zip --link Q01 PF-0001
asl project --db workspace/projects.sqlite export-run P001 --actor reviewer01 \
  --run-id ASL-执行编号 --out workspace/execution-verified.zip
```

CLI 也接受执行原件目录。Web 在项目用例内上传 `asl pack-run` 生成的未压缩 ZIP 并选择观察编号，单包上限 512 MiB。归档保留原清单及各成员，证据索引记录引用位置和摘要。复核、批准、报告导出及备份检查相关归档的完整性。未知、未测和异常观察保留原状态，判定仍须人工填写。原件、项目库与导出报告包含原始响应，须留在机构私有工作区。

旧版 SQLite 项目库在首次成功关联执行原件时事务化迁移。导入错误会回滚本批变更。部署在升级前应备份现有项目库，并用恢复目录完成一次升级演练。

## 导出及恢复

```bash
asl project --db workspace/projects.sqlite show P001 --actor reviewer01
asl project --db workspace/projects.sqlite report P001 --actor reviewer01 \
  --out workspace/P001.docx
asl project --db workspace/projects.sqlite export-evidence P001 --actor reviewer01 \
  --case Q01 --evidence-id EV-填写完整编号 --out workspace/record-export.txt
asl project --db workspace/projects.sqlite backup --out workspace/projects-backup.sqlite
asl project --db workspace/projects-backup.sqlite verify-storage
asl project --db workspace/projects-backup.sqlite restore --out workspace/projects-restored.sqlite
asl project --db workspace/projects-restored.sqlite show P001 --actor reviewer01
```

Word 导出的 `--profile` 接收 JSON 配置，可填写 `title`、`institution` 和 `report_reference`，每项最多 100 字符。统计汇总的是当前逐题人工判定，包含待判定、未测和异常。草稿记录判据、证据引用和内部复核批准情况，正式签发仍由机构管理。

数据库和导出含客户及原始数据。将备份保存在机构控制的存储，按保存和恢复制度定期演练。备份与恢复操作只能写入新路径，并在发布副本前校验数据库结构、关联及原始证据摘要。摘要可以检测记录与摘要不一致，独立签名和可信归档仍待实现。

可用 `pytest -q tests/test_projects.py` 重演端到端流程、跨项目访问拒绝、判定复核退回、篡改拒绝及备份恢复。
