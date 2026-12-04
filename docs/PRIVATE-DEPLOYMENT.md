# Docker Compose 私有部署和恢复

使用 Linux Docker Engine 与 Compose v2。部署包含非 root Gunicorn 应用和 Caddy HTTPS 入口，默认仅发布到宿主机回环地址。应用位于内部网络，只有入口代理连接前端网络。镜像构建访问 Docker Hub 和 PyPI。运行环境可通过机构镜像库和已构建镜像离线交付。

## 配置和启动

1. 复制 `deploy/compose.env.example` 到本地 `.env`。按实际机构填写服务 DNS 名称、私有数据目录、配置目录和证书路径。默认端口为 8443。需要局域网访问时选择明确的监听地址，并在机构防火墙限制来源。
2. 将数据目录权限设为 0700，所有者为 `ASL_UID` 和 `ASL_GID`。目录初始化会生成项目库、账号库和随机会话密钥。配置目录由管理员维护，容器只读挂载到 `/etc/asl`。将已确认的能力库和所需的受控副本存放在该目录。
3. 提供客户端信任的机构 TLS 证书链与匹配私钥。文件须可由专用代理用户 `ASL_TLS_UID` 读取。私钥不随仓库或应用镜像分发。容器通过只读文件访问证书。
4. 在候选版本的仓库根目录运行一次启动命令。Compose 会初始化数据库和会话密钥，并在应用通过健康检查后启动 HTTPS 入口。

```bash
docker compose up -d --build --wait
```

首次启动后，管理员从交互终端创建三个独立账号。命令会提示设置密码，不把密码写入命令或配置文件。也可用 `docker compose ps` 查看服务状态。

```bash
docker compose exec web asl web-account --db /var/lib/asl/accounts.sqlite set tester01 --may-create
docker compose exec web asl web-account --db /var/lib/asl/accounts.sqlite set reviewer01
docker compose exec web asl web-account --db /var/lib/asl/accounts.sqlite set approver01
```

将站点地址 `https://<站点域名>:8443` 和 [检测员 10 分钟手册](PROJECT-WEB.md) 发给参与人员。正式能力登记由管理员设置 `ASL_REGISTRY_FILE`。受控标准副本映射和 Word 模板参数可用 `ASL_STANDARD_COPIES_FILE` 和 `ASL_REPORT_PROFILE_FILE` 指向容器内只读配置。默认演示能力有方法和范围阻塞，供验收中文提示。演练成功路径时使用机构批准的演练能力，或在隔离的合成测试环境使用 CI 样例。健康接口 `/healthz` 检查两个数据库是否可读，应用端口由内部网络承载。

Python 和 Caddy 基础镜像由 Docker Hub 官方镜像的清单摘要固定。代理补丁版本固定在 `deploy/Dockerfile.proxy`，来源为 Alpine v3.24 官方软件包库。Python 运行依赖固定在 `deploy/requirements.txt`，由 PyPI 提供。构建阶段使用固定版本的 setuptools。CI 的容器测试覆盖 HTTPS、会话 Cookie、非 root 运行、应用网络隔离和新数据目录恢复。机构生产安装仍需验收实际网络策略、证书、身份管理和恢复时间。

## 完整备份与恢复

备份包含项目库和账号库。从账号库副本清除临时会话和限流记录。归档不包含站点 TLS 私钥、Web 会话签名密钥、机构能力库或标准原文。机构须在其私有文控流程中保全站点配置、能力库与受控副本。归档包含客户项目、原始证据和口令摘要，由机构限制读取、使用加密备份存储，并按规定保留。

在维护窗口停止 Web 服务，保证两个数据库快照处于同一业务时点。以下假定宿主机私有备份目录 `/srv/asl/backup` 已由应用运行用户持有并可写，输出文件名每次应使用新日期或批次号。

```bash
docker compose stop proxy web
docker compose run --rm --no-deps -T -v /srv/asl/backup:/backups web \
  python -m asl.deployment backup /var/lib/asl /backups/asl-2026-12-04.zip
docker compose up -d --wait
```

将备份输出的 SHA-256 摘要独立登记在机构备份清单。恢复先校验登记摘要、归档成员、数据库关联和证据摘要，再创建新数据目录。恢复会生成新的会话密钥，管理员和检测人员须重新登录。

```bash
docker compose run --rm --no-deps -T -v /srv/asl/backup:/backups web \
  python -m asl.deployment restore /backups/asl-2026-12-04.zip /backups/restored-2026-12-04 \
  --sha256 已登记的归档摘要
```

在独立恢复环境将 `ASL_DATA_DIR` 指向新目录，验证批准记录、原始证据下载、账号启停和 Word 草稿。通过后再切换生产目录。原目录、原镜像与原配置应依机构保存期保留，供回滚和责任审计。

升级前备份并演练恢复，将新旧镜像分别标记为明确的内部版本。应用升级用新镜像及已验证的数据目录做一次平行验收。若要回滚，在维护窗口恢复上次验证过的应用镜像标签 `ASL_IMAGE`、代理镜像标签 `ASL_PROXY_IMAGE`、数据目录和配置，以 `docker compose up -d --no-build --wait` 启动。记录两次部署间的业务变更，按机构流程补录或保全。

## 保留和完整性控制

机构负责指定不同记录类型的保存期限、保护状态、归档及处置审批。部署工具保存、校验和恢复归档。处置动作由获授权的机构人员实施并登记，客户证据应结合本地存储、NAS 快照和独立备份保全。

## 独立签名与验签恢复

如机构要求签名归档，使用备份输出的已登记 SHA-256 生成规范回执。回执只包含用途、格式版本和摘要。可交给独立保管员签名。

```bash
python -m asl.deployment receipt --sha256 已登记的归档摘要 --out archive.receipt
```

保管员在独立设备上使用机构托管的 Ed25519 私钥。将签名和可信公钥指纹随受控登记保全，保持私钥与部署服务、备份目录及项目账户隔离。

```bash
openssl pkeyutl -sign -rawin -inkey /机构签名设备/Ed25519私钥.pem \
  -in archive.receipt -out archive.sig
```

恢复时从独立可信来源取得 PEM 公钥。恢复工具核对 Ed25519 签名、回执摘要和真实归档，再创建新数据目录。成功输出可用于记录校验公钥的 SHA-256 指纹。

```bash
docker compose run --rm --no-deps -T -v /srv/asl/backup:/backups web \
  python -m asl.deployment restore /backups/asl-2026-12-04.zip /backups/restored-2026-12-04 \
  --sha256 已登记的归档摘要 --signature /backups/archive.sig --public-key /backups/trusted.pem
```

核验通过表明归档摘要由对应密钥签名。签署人身份、密钥撤销、归档日期及批准状态由机构通过独立可信记录管理。现有摘要恢复接口可用于机构批准的旧档案流程。
