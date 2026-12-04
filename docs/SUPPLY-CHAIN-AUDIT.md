# 部署镜像供应链审查

私有部署 CI 在恢复演练后扫描正在使用的 Web 与 HTTPS 代理镜像。审计任务比对运行镜像和 Docker 导出包的启动配置、平台及文件系统层摘要，下载公开漏洞数据库后在断网容器中检查镜像 tar。扫描器不挂载 Docker socket、项目库、证据目录或 TLS 私钥。上传到 GitHub 的是软件清单、扫描结果、许可证摘要与校验记录。

## 查阅审计产物

在对应提交的 GitHub Actions 运行页打开 `image-supply-chain-audit`。每次运行留存以下内容。

| 文件 | 验收用途 |
| --- | --- |
| `summary.json` | 校验代码提交、扫描器镜像摘要、两份受测镜像 ID、各产物摘要及所见漏洞 |
| `web.cdx.json`、`proxy.cdx.json` | 检查实际镜像的 CycloneDX 软件成分清单及许可证信息覆盖 |
| `web.scan.json`、`proxy.scan.json` | 检查组件、版本、已知风险、已公布修复版本及许可证扫描记录 |
| `web.image.json`、`proxy.image.json` | 核对运行镜像 ID、导出包配置摘要、文件系统层摘要及实际扫描的 tar 摘要 |
| `python-notices.json` | 核对应用镜像已安装的 Python 包、许可证元数据及随轮子分发的许可文件摘要 |
| `vulnerability-db.json` | 查阅本次使用的数据更新时间和下载记录 |

Python 包版本与 `deploy/requirements.txt` 不一致、镜像 ID 不一致或审计结果缺失时，任务失败。已知漏洞与许可证缺失项保留在报告中，供人工复核。报告状态始终要求处置审查。CI 成功表示扫描和证据生成完成，发布判定还需对发现的问题和适用环境完成复核。

## 已核对的直接运行依赖

本表记录本批锁定版本在上游公开元数据中的许可声明。旧版轮子可能只声明许可证分类，细节以保留在安装包中的许可文件为准。[PyPI 版本元数据](https://docs.pypi.org/api/json/)

| 组件 | 固定版本 | 上游许可声明 |
| --- | --- | --- |
| blinker | 1.9.0 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| Flask | 3.1.3 | BSD-3-Clause |
| gunicorn | 27.0.1 | MIT |
| itsdangerous | 2.2.0 | BSD 分类 |
| Jinja2 | 3.1.6 | BSD 分类 |
| lxml | 6.2.1 | BSD-3-Clause，轮子内原生库按各自许可文件复核 |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| python-docx | 1.2.0 | MIT |
| PyYAML | 6.0.4 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| Werkzeug | 3.1.9 | BSD-3-Clause |

Python 和 Caddy 镜像的项目许可证与各自镜像内的系统包、原生库和 Go 模块许可证分别复核。保留运行镜像内组件附带的许可及通知文件。清单里缺少许可证属性的组件需单独查验上游来源、版本和分发义务。[Python 许可](https://docs.python.org/3/license.html) · [Caddy 许可](https://github.com/caddyserver/caddy/blob/master/LICENSE)

## 基础镜像的修复依据

首次实际镜像审计在 Debian Bookworm 应用镜像中列出 SQLite 和 zlib 的严重记录。应用基础镜像升级为 Docker Hub 官方 Python 3.12 Debian Trixie 镜像，两个问题在 Debian Trixie 的安全追踪记录中为已修复。复核以升级后的镜像扫描为准。[SQLite 修复记录](https://security-tracker.debian.org/tracker/CVE-2025-7458) · [zlib 修复记录](https://security-tracker.debian.org/tracker/source-package/zlib)

代理采用同一官方 Caddy 基础镜像，固定安装 Alpine v3.24 发布的 BusyBox 与 OpenSSL 修复包。Caddy 二进制内置 Go 模块的风险仍由实际镜像扫描和责任人员按使用范围核查。[Alpine 软件包库](https://pkgs.alpinelinux.org/packages?branch=v3.24&repo=main)

应用镜像固定安装 Debian 已修复的 `libzstd1=1.5.7+dfsg-1+deb13u1`。代理使用固定摘要的官方构建镜像重建 Caddy v2.11.4，采用 `golang.org/x/net` v0.62.0。构建检查二进制实际记录的模块版本，并在 `/usr/share/doc/asl-proxy` 保留 Caddy 与该 Go 模块的上游许可文件。容器演练复验 HTTPS、恢复和镜像扫描。新版扫描进一步涉及 Go 标准库、go-jose v4、Klauspost Compress 和 gRPC。构建使用固定摘要的 Go 1.26.11 工具链及已发布的修复版模块，保留实际二进制构建信息和更新组件的许可文件。[Debian 修复记录](https://security-tracker.debian.org/tracker/CVE-2026-124851) · [官方 xcaddy 构建说明](https://github.com/caddyserver/xcaddy#custom-builds)

机构验收记录至少应保存受测镜像 ID、软件清单、未决问题、影响判断、修复或风险接受依据、许可证审查结果和责任人员签批。重新构建或升级镜像后重新留存审计证据。[Trivy 镜像扫描](https://trivy.dev/docs/latest/target/container_image/) · [发布总验收清单](https://github.com/weei-9527/ai-security-lab/issues/12)
