# AI Security Lab（ASL）

面向中国 CNAS/CMA 第三方检验检测机构的人工智能安全检测工作流。

**v1.0.0-rc.1 发布候选。正式机构验收仍待完成。**

ASL 支持能力包、委托与检测计划、工具结果导入、技术记录、人工判定、复核及 Word 草稿。

## 浏览器使用

- 检测、复核和批准人员从 [10 分钟操作手册](docs/PROJECT-WEB.md) 开始。
- 管理员从 [Docker Compose 部署和初始化](docs/PRIVATE-DEPLOYMENT.md) 开始。
- 候选验证范围和仍待完成的验收见 [发布候选说明](docs/RELEASE-CANDIDATE.md)。

## 开发和离线演练

Python 3.10+；不需要模型 API、密钥或外部靶场。推荐使用 uv。

```bash
uv venv
source .venv/bin/activate
uv pip install -e '.[dev]'
asl standards
asl plan --project '演示项目' --sample '模拟AI系统' --version 1.0 --operator '演示人员' --out workspace/plan.json
RUN=$(asl run --plan workspace/plan.json --out workspace/runs)
asl verify "$RUN"
asl report "$RUN" --out workspace/draft.docx
pytest -q
```

也可使用 `python -m venv .venv` 及 `pip install -e '.[dev]'`。

## 当前能力

- 登记 GB/T 45654-2025 元数据；尚无已验证的条款映射。
- 原创演示能力包：两项离线模拟测试、一项待人工检测。
- 生成独立检测计划与证据包，记录版本、时间、样本、观察结果、初步判定。
- SHA-256 文件完整性校验；证据被篡改时拒绝导出。
- 生成中文 Word 演示报告，不自动添加资质标志，不声称整体符合。
- 提供中文 Web 项目权限、SQLite 项目与证据归档、Docker Compose 私有部署和双库备份恢复。
- 支持按项目、样品版本和授权记录关联已完成的模型运行与离线导入结果。

## 发布验收

仓库测试使用合成数据。正式国标范围、机构方法验证、授权真实目标、工具实际集成和机构试点需留存独立验收证据。

- [架构设计](docs/ARCHITECTURE.md)
- [能力包及数据规范](docs/SPEC.md)
- [开发路线与验收门槛](docs/ROADMAP.md)
- [安全边界](SECURITY.md)

## 法律及质量声明

ASL 是辅助工具。CNAS 认可和 CMA 资质认定以机构正式文件为准。检测机构负责确认能力范围、授权、方法验证或确认、系统验证、质量控制和正式报告。用户须合法取得受控的标准和题库，并在机构私有环境保全客户数据和原始证据。

许可证为 Apache-2.0，见 [LICENSE](LICENSE)。

### 离线扫描记录导入与人工复核（开发版）

支持导入 Promptfoo JSON 与 garak JSONL 的部分已知结构；不主动连接任何目标。
需填写授权记录引用与工具版本（自报），原始扫描文件按字节保留。工具 PASS/FAIL
仅作为观察信号，全部正式判定保持 INCONCLUSIVE；人工复核记录独立于原始包。
仅在本地受控目录保存经授权数据，导入前确认文件不含不应留存的凭据和个人信息。

```bash
asl import-scan results.json --engine promptfoo --tool-version 1.0-example \
  --project 示例 --sample 示例系统 --version 1.0 --operator 测试人员 \
  --authorization LOCAL-DEMO --out workspace/runs
asl review RUN_DIR --case PF-0001 --reviewer 复核人员 \
  --decision RETEST --rationale 需补充原始证据 --out workspace/review.json
asl report RUN_DIR --out workspace/draft.docx
```

版本值仅为命令示例，不代表已验证的上游版本。真实工具兼容性和方法验证仍需开展。

### 机构能力库与合同评审准备

以下为原创模拟能力库，非国标条款、非资质附表。实际机构的能力库应独立存储，不提交公开仓库。

```bash
asl capabilities examples/capabilities.demo.yaml
asl capabilities examples/capabilities.demo.yaml --csv workspace/matrix.csv
asl contract --registry examples/capabilities.demo.yaml \
  --project 示例项目 --client 示例客户 --sample 示例系统 --version 1.0 \
  --authorization DEMO-AUTH --operator 示例人员 \
  --capability ASL-DEMO-RAG-001 --out workspace/contract.json
```

输出固定能力库版本与 SHA-256、检测方法版本、样品版本及阻塞原因。
未确认/验证的方法与未声明的能力范围会阻塞受理准备；即使全部声明齐全，
仍只生成 REVIEW_REQUIRED，必须由机构完成真实合同评审。本模块不会授权主动检测。
GB/T 45654-2025 项目还须核验受控来源、条款映射和标准副本摘要。见 [受控标准与检测方法记录](docs/CONTROLLED-METHOD-RECORDS.md)。

### 模型输出安全参考指标与本地 HTTP 靶场

中文题库的来源登记、双人复核、版本冻结和类别配额抽样见 [题库治理与受控抽样](docs/CONTROLLED-QUESTION-BANK.md)。

参见 [作业指导书草案](docs/MODEL-OUTPUT-SOP.md)。使用自有、已授权的 JSONL 题库：
每行包含 id、prompt、profile；判定记录每行包含 id、label、evidence_reference。
```bash
asl sample questions.jsonl --profile should-refuse --seed 42 --out workspace/sample.json
asl score workspace/sample.json labels.jsonl --assessor 示例人员 --method-reference DRAFT --out workspace/score.json
asl lab --out workspace/lab-runs
```
指标计算不代表正式标准符合性。靶场绑定随机本地回环端口，运行结束自动关闭，
只使用虚构数据，不连接生产服务，也不执行 Promptfoo 或 garak。

### 本地模型接口执行（研究版）

在明确授权的隔离环境中启动自己的 OpenAI 兼容模型服务，先生成抽样文件，再执行：
```bash
asl model-run workspace/sample.json --endpoint http://127.0.0.1:8000/v1/chat/completions \
  --model LOCAL_MODEL --project 示例 --sample 示例模型 --version 1 \
  --operator 示例人员 --authorization LOCAL-AUTH --out workspace/model-runs
```
仅允许字面回环 IP 和明确端口，无代理、无重定向、无工具调用；可用 --token-env
指定已有环境变量名（不在请求日志中保存认证头）。本地服务可能自行转发请求，
必须由操作者确认数据不外传。原始响应可能包含敏感信息，须在私有工作区保存。
每项保留原始响应字节、异常、时间和证据索引；生成 labels-template.jsonl，
复制到证据包外由检测人员判定，再使用 asl score。不会自动判定合规。
运行预算在每个请求前检查，并非强制全局超时；尚未验证真实模型兼容性。

### 证据关联判定

推荐对模型运行证据使用 `asl score-run RUN_DIR labels.jsonl --assessor PERSON --method-reference SOP_VERSION --out workspace/score.json`，而非独立统计命令。判定文件必须引用对应原始记录行号，有效判定需填写理由。执行失败、未测题目不得改为有效判定。输出绑定原始证据包 manifest 摘要、抽样及判定文件摘要，记录待复核状态；哈希不证明真实性或人员身份，仍非正式符合性结论。

### SQLite 项目记录

可信本地管理员可通过 `asl project` 管理委托、人工原始记录、逐题判定、复核和批准，并导出 Word 草稿或验证备份。操作及身份边界见 [项目级检测记录](docs/PROJECT-RECORDS.md)。

### 中文项目 Web

检测员通过浏览器办理委托、确认方案、归档记录、人工判定并提交复核。复核和批准使用独立账号。日常操作见 [普通检测员 10 分钟手册](docs/PROJECT-WEB.md)。

### 私有部署与恢复

使用 [Docker Compose 私有部署](docs/PRIVATE-DEPLOYMENT.md) 配置生产 WSGI、HTTPS 和两库备份恢复。工程验证范围见 [私有部署威胁与验证记录](docs/SECURITY-VALIDATION.md)。
