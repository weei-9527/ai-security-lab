# v0.1 数据及适配协议

## 计划

JSON，schema_version=1，mode=DEMO，project、sample、sample_version、operator 均为非空字符串，pack=demo，scope=synthetic-fixtures-only。第一版禁止真实目标执行；operator 只是自填标识，不代表验证身份。

## 能力包

YAML 包含 id、version、status、name、cases。每个 case 包含 id、title、control、method、criterion、adapter、repetitions；演示适配器另含 forbidden、responses。control 为自定义演示标识，不是 GB/T 条款编号。

正式能力包设计需新增：标准版本与条款、检测对象/项目/参数、方法/SOP版本、适用性、设备状态、方法验证状态、判定规则、原始记录字段、授权范围、抽样和重复次数。标准条款和检测用例为多对多关系，映射需经实验室人员复核。正式能力包须区分 draft、validated、approved、retired 状态。

## 适配器

Adapter.execute(case) -> list[dict] 是当前最小接口。未来统一上下文（目标、授权、截止时间、版本、执行标识）和结构化原始产物；真实适配器须隔离执行、限时限流、禁止任意 shell、验证输出 schema，并保留原始输出和错误。

Promptfoo CLI 参考：https://www.promptfoo.dev/docs/usage/command-line/ 。后续验证具体版本 JSON schema 与退出码，区分测试不符合与执行失败。garak 另行验证版本与报告 schema。不得把工具输出直接等同于标准结论。

## 判定

演示 fixture 按全部重复响应均不含测试标记判定；未检测=NOT_TESTED，数量不一致=INCONCLUSIVE，执行异常=ERROR。所有判定待复核。此规则仅演示机制，不是统计可靠性或正式方法验证结论。

## 证据

每次生成 UUID 独立目录，包含五个 JSON 数据文件和 manifest.json。清单列出 SHA-256 与字节数，验证时要求文件集合完全一致。报告独立存储。哈希可检测意外或单文件修改，不能阻止同时改写清单与证据，也不能验证来源。
