# 中文检测项目 Web

实验室可通过 Web 登记委托、核对样品与能力、冻结计划、上传原始记录、逐题人工判定、退回复核和批准项目记录。Word 报告始终作为草稿下载。项目数据和角色校验与 CLI 共用同一服务层。

## 在回环地址演练

在已存在的私有工作目录中初始化。已有项目库可直接使用。为每位人员设置独立账号，人员编号与原项目角色记录大小写一致。只有设有 `--may-create` 的账号可以发起委托，创建者担任该项目的检测人员。

```bash
pip install -e '.[web]'
asl project --db workspace/projects.sqlite init
asl web-account --db workspace/accounts.sqlite init --key workspace/session.key
asl web-account --db workspace/accounts.sqlite set tester01 --may-create
asl web-account --db workspace/accounts.sqlite set reviewer01
asl web-account --db workspace/accounts.sqlite set approver01
```

命令在交互终端读取密码。修改密码或停用账号会废止该账号现有 Web 会话。

```bash
ASL_PROJECT_DB=workspace/projects.sqlite \
ASL_ACCOUNT_DB=workspace/accounts.sqlite \
ASL_WEB_KEY=workspace/session.key \
ASL_WEB_REGISTRY=examples/capabilities.demo.yaml \
ASL_WEB_HTTP_LOOPBACK=1 \
flask --app asl.web:create_app run --host 127.0.0.1
```

打开 `http://127.0.0.1:5000`。原有示例能力未就绪，可演练登记委托和查看合同阻塞。在机构审查场景，将 `ASL_WEB_REGISTRY` 指向受控的私有能力库。机构已登记 GB/T 45654-2025 标准副本时，可通过 `ASL_WEB_STANDARD_COPIES` 指定私有 JSON 文件，内容为来源控制号到本地受控副本路径的映射。Word 格式可用 `ASL_WEB_REPORT_PROFILE` 指定与 CLI 格式相同的 JSON 配置。

## 操作顺序

1. 检测人员登记委托、样品版本和能力，指定不同的复核和批准人员。
2. 复核人员确认范围、方法和标准副本后完成合同评审。
3. 检测人员冻结计划后上传原始记录，或关联已有执行原件中的指定观察。随后为该用例填写人工判定。见 [关联执行原件](PROJECT-RECORDS.md#关联已完成的执行原件)。
4. 复核人员接受判定或退回补正。批准人员在复核完成后批准项目记录。
5. 项目成员可下载授权范围内的原始记录或可配置 Word 草稿。操作记录保留判定、复核和批准活动。

## 部署边界

回环演练使用 Flask 开发服务器和合成数据。部署到机构环境需由生产 WSGI 服务和 HTTPS 入口承载，明确设置 `ASL_WEB_HOSTS` 允许的主机名，移除 `ASL_WEB_HTTP_LOOPBACK`。账号库与会话密钥须仅供管理员及 Web 服务账户访问。项目库和账号库分别存储，NAS 备份覆盖需包含两者及私有配置。更换服务签名密钥会使旧会话 Cookie 失效。

Web 校验会话、表单令牌、登录次数、项目成员、项目角色和状态。直接访问 SQLite 或可信 CLI 属于管理员权限。局域网访问策略和 TLS 由机构部署配置控制。Web 支持导入已完成的执行原件。独立的执行授权、真实模型验证和受控题库运维仍须按机构流程验收。

Web 依赖安装源为 PyPI，Flask、Werkzeug 及其运行依赖的版本固定在 `pyproject.toml`。测试通过 Flask WSGI 请求演练登录、委托到批准、报告下载、跨项目访问拒绝及会话撤销。[Flask 安全说明](https://flask.palletsprojects.com/en/stable/web-security/)
