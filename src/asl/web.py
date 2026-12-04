"""Chinese Web interface for the private project records service."""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import sqlite3
import tempfile
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from flask import Flask, abort, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import SecurityError
from werkzeug.middleware.proxy_fix import ProxyFix

from .capability import MAX_BYTES, load_registry, read_small
from .project_report import RESULTS, STATES, render_project
from .projects import DECISIONS, OBSERVATIONS, ProjectStore
from .run_archive import MAX_ARCHIVE_BYTES
from .web_auth import SESSION_SECONDS, WINDOW_SECONDS, AuthStore

ROLES = {"analyst": "检测人员", "reviewer": "复核人员", "approver": "批准人员"}
ACTIONS = {
    "contract-review": "reviewer", "plan": "analyst", "evidence": "analyst",
    "decision": "analyst", "review": "reviewer", "approve": "approver",
    "execution-evidence": "analyst", "submit-review": "analyst",
}
RECORD_STATES = {"OBSERVED": "已观察", "NOT_TESTED": "未测", "ERROR": "执行异常", "UNKNOWN": "未知"}
EVENTS = {
    "REQUEST_CREATED": "登记委托", "CONTRACT_REVIEWED": "合同评审", "PLAN_FROZEN": "冻结检测计划",
    "EVIDENCE_ADDED": "纳入原始记录", "DECISION_RECORDED": "保存逐题判定",
    "REVIEW_RETURNED": "退回技术复核", "REVIEW_ACCEPTED": "完成技术复核", "RECORD_APPROVED": "批准项目记录",
    "EXECUTION_EVIDENCE_LINKED": "关联执行原件", "REVIEW_SUBMITTED": "提交复核",
}
CONTRACT_BLOCKERS = {
    "CAPABILITY_NOT_REGISTERED": "能力未登记", "METHOD_NOT_READY": "方法未就绪",
    "SCOPE_NOT_DECLARED": "机构能力范围未声明", "CONTROLLED_MAPPING_REQUIRED": "缺少受控条款映射",
    "STANDARD_COPY_NOT_VERIFIED": "受控标准副本未校验",
}
REPORT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _suggested_cases(contract):
    cases = []
    for index, item in enumerate(contract["items"], 1):
        method = item["capability_snapshot"]
        if method:
            cases.append({
                "id": f"Q{index:03}",
                "capability_id": item["capability_id"],
                "procedure": f"按 {method['method_id']}（{method['method_version']}）核对"
                             f"「{method['parameter']}」，并保存要求的原始记录。",
            })
    return cases


def _env_settings():
    def configured_path(name, *, required=True):
        value = os.environ.get(name)
        if required and not value:
            raise ValueError(f"缺少 Web 配置 {name}")
        return Path(value) if value else None

    key = configured_path("ASL_WEB_KEY")
    if key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
        raise ValueError("会话密钥须为权限 0600 的私有文件")
    standard_config = configured_path("ASL_WEB_STANDARD_COPIES", required=False)
    standard_copies = json.loads(read_small(standard_config)) if standard_config else {}
    report_config = configured_path("ASL_WEB_REPORT_PROFILE", required=False)
    return {
        "SECRET_KEY": read_small(key),
        "PROJECT_DATABASE": configured_path("ASL_PROJECT_DB"),
        "ACCOUNT_DATABASE": configured_path("ASL_ACCOUNT_DB"),
        "REGISTRY": configured_path("ASL_WEB_REGISTRY", required=False),
        "STANDARD_COPIES": {source: Path(path) for source, path in standard_copies.items()},
        "REPORT_PROFILE": json.loads(read_small(report_config)) if report_config else None,
        "TRUSTED_HOSTS": [host.strip() for host in os.environ.get("ASL_WEB_HOSTS", "localhost,127.0.0.1").split(",")
                          if host.strip()],
        "HTTP_LOOPBACK": os.environ.get("ASL_WEB_HTTP_LOOPBACK") == "1",
        "TRUST_SINGLE_PROXY": os.environ.get("ASL_WEB_TRUST_SINGLE_PROXY") == "1",
    }


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def _loopback(addr):
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SESSION_COOKIE_NAME="asl_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=True,
        SESSION_REFRESH_EACH_REQUEST=False, PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        MAX_CONTENT_LENGTH=MAX_BYTES + 64 * 1024, MAX_FORM_MEMORY_SIZE=64 * 1024, MAX_FORM_PARTS=250,
        TRUSTED_HOSTS=("localhost", "127.0.0.1"), HTTP_LOOPBACK=False, TRUST_SINGLE_PROXY=False,
        REGISTRY=None, STANDARD_COPIES={}, REPORT_PROFILE=None,
    )
    app.config.update(_env_settings() if config is None else config)
    if not isinstance(app.secret_key, (str, bytes)) or len(app.secret_key) < 32:
        raise ValueError("Web 会话密钥长度须至少为 32 字节")
    if not app.config["TRUSTED_HOSTS"]:
        raise ValueError("须指定可信 Web 主机")
    if app.config["HTTP_LOOPBACK"]:
        if app.config["TRUST_SINGLE_PROXY"]:
            raise ValueError("回环演练与反向代理信任模式不能同时启用")
        app.config["SESSION_COOKIE_SECURE"] = False
        app.config["TRUSTED_HOSTS"] = ("localhost", "127.0.0.1")
    if app.config["TRUST_SINGLE_PROXY"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    projects = ProjectStore(app.config["PROJECT_DATABASE"])
    accounts = AuthStore(app.config["ACCOUNT_DATABASE"])
    app.jinja_env.globals.update(csrf_token=_csrf_token, roles=ROLES, states=STATES, results=RESULTS,
                                 observations=RECORD_STATES, events=EVENTS, contract_blockers=CONTRACT_BLOCKERS)

    def project_access(project, role=None):
        actual = projects.role_for(project, g.user["username"])
        if actual is None:
            abort(404)
        if role and role != actual:
            abort(403)
        return actual

    @app.before_request
    def before_request():
        if app.config["HTTP_LOOPBACK"] and not _loopback(request.remote_addr):
            abort(403)
        if request.endpoint == "health":
            return None
        g.user = accounts.person(session.get("token"))
        if g.user is None and request.endpoint not in (None, "login", "static"):
            session.clear()
            return redirect(url_for("login"), code=303)
        if request.method == "POST":
            if request.endpoint == "update_project" and request.view_args.get("operation") == "execution-evidence":
                project_access(request.view_args["project"], ACTIONS["execution-evidence"])
                request.max_content_length = MAX_ARCHIVE_BYTES + 64 * 1024
            expected, supplied = session.get("csrf"), request.form.get("csrf", "")
            if not expected or not supplied.isascii() or not hmac.compare_digest(expected, supplied):
                abort(400, "表单会话已失效，请刷新后再试。")

    @app.after_request
    def restrict_browser(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(503)
    def render_error(error):
        messages = {403: "当前账号没有操作权限。", 404: "请求的记录不可访问。",
                    413: "上传请求或表单过大。", 503: "当前服务无法读取记录，请稍后再试。"}
        return render_template("error.html", message=messages.get(error.code, error.description)), error.code

    @app.errorhandler(SecurityError)
    def rejected_host(error):
        return "请求主机不在允许范围。", 400, {"Content-Type": "text/plain; charset=utf-8"}

    @app.errorhandler(sqlite3.DatabaseError)
    def database_error(error):
        return render_template("error.html", message="当前无法读取记录，请稍后再试。"), 503

    @app.get("/healthz")
    def health():
        try:
            with projects.transaction() as db:
                db.execute("SELECT 1 FROM projects LIMIT 1").fetchone()
            with accounts.connect() as db:
                db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
        except (ValueError, sqlite3.DatabaseError):
            return "unavailable\n", 503
        return "ok\n", 200

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if g.user:
            return redirect(url_for("project_list"), code=303)
        if request.method == "GET":
            return render_template("login.html")
        token, limited = accounts.login(request.form.get("username", ""), request.form.get("password", ""),
                                        request.remote_addr or "unknown")
        if limited:
            return (render_template("login.html", message="尝试次数过多，请稍后再试。"), 429,
                    {"Retry-After": str(WINDOW_SECONDS)})
        if not token:
            return render_template("login.html", message="人员编号或密码错误。"), 401
        session.clear()
        session.permanent = True
        session["token"] = token
        return redirect(url_for("project_list"), code=303)

    @app.post("/logout")
    def logout():
        accounts.revoke(session.get("token"))
        session.clear()
        return redirect(url_for("login"), code=303)

    @app.get("/")
    def project_list():
        entries = projects.list_for(g.user["username"])
        return render_template("projects.html", projects=entries,
                               can_create=g.user["may_create"] and app.config["REGISTRY"])

    @app.route("/projects/new", methods=("GET", "POST"))
    def create_project():
        if not g.user["may_create"]:
            abort(403)
        registry = app.config["REGISTRY"]
        if not registry:
            abort(503)
        capabilities, _ = load_registry(registry)
        actor = g.user["username"]
        people = [username for username in accounts.enabled_people() if username != actor]
        if request.method == "GET":
            suggested_project = f"ASL-{date.today():%Y%m%d}-{secrets.token_hex(3)}"
            return render_template("create.html", capabilities=capabilities, people=people,
                                   suggested_project=suggested_project)
        form = request.form
        reviewer, approver = form.get("reviewer"), form.get("approver")
        try:
            if reviewer not in people or approver not in people:
                raise ValueError("复核和批准人员须为已启用的其他账号")
            required = {"project": "项目编号", "client": "委托方", "sample": "样品名称",
                        "version": "样品版本", "authorization": "授权记录编号", "scope": "授权检测范围"}
            for field, label in required.items():
                value = form.get(field, "").strip()
                if not value:
                    raise ValueError(f"请填写{label}")
            project = projects.create(
                registry, project=form.get("project"), client=form.get("client"), sample=form.get("sample"),
                sample_version=form.get("version"), authorization=form.get("authorization"),
                requested=form.getlist("capability"), analyst=actor, reviewer=reviewer, approver=approver,
                standard_copies=app.config["STANDARD_COPIES"], authorization_scope=form["scope"].strip(),
            )
        except sqlite3.IntegrityError:
            return render_template("create.html", capabilities=capabilities, people=people,
                                   message="该项目编号已存在。"), 409
        except ValueError as exc:
            return render_template("create.html", capabilities=capabilities, people=people, message=str(exc)), 400
        return redirect(url_for("project_detail", project=project), code=303)

    def render_project_page(project, role, message=None, status=200, *, planned_cases=None):
        try:
            record = projects.snapshot(project, g.user["username"])
        except ValueError:
            abort(503)
        latest = {entry["case_id"]: entry for entry in record["decisions"]}
        pending = record["review_pending"]
        step = {"REQUESTED": 2, "CONTRACT_REVIEWED": 2, "REVIEWED": 5, "APPROVED": 5}.get(record["state"])
        if step is None:
            step = 5 if pending else 4 if record["evidence"] else 3
        return render_template("project.html", record=record, role=role, message=message, latest=latest,
                               verdicts=DECISIONS, execution_states=OBSERVATIONS, pending=pending, step=step,
                               suggested_cases=_suggested_cases(record["contract"]) if planned_cases is None
                               else planned_cases), status

    @app.get("/projects/<project>")
    def project_detail(project):
        return render_project_page(project, project_access(project))

    @app.post("/projects/<project>/<operation>")
    def update_project(project, operation):
        if operation not in ACTIONS:
            abort(404)
        role = project_access(project, ACTIONS[operation])
        form = request.form
        actor = g.user["username"]
        reason = form.get("reason")
        planned_cases = None
        try:
            if operation == "contract-review":
                projects.review_contract(project, actor, reason)
            elif operation == "plan":
                identifiers, capabilities, procedures = (
                    form.getlist(name) for name in ("case", "capability", "procedure")
                )
                if len({len(identifiers), len(capabilities), len(procedures)}) != 1:
                    raise ValueError("方案表单缺少字段，请重新确认方案。")
                planned_cases = [{"id": identifier, "capability_id": capability, "procedure": procedure}
                                 for identifier, capability, procedure in zip(identifiers, capabilities, procedures)]
                projects.freeze_plan(project, actor, planned_cases)
            elif operation == "evidence":
                uploaded = request.files.get("record")
                if not uploaded:
                    raise ValueError("选择需要归档的原始记录文件")
                projects.add_evidence(project, actor, form.get("case"), content=uploaded.read(MAX_BYTES + 1),
                                      source=form.get("source", "").strip() or uploaded.filename,
                                      observation=form.get("observation"))
            elif operation == "decision":
                projects.decide(project, actor, form.get("case"), evidence_id=form.get("evidence_id"),
                                verdict=form.get("verdict"), rationale=reason)
            elif operation == "execution-evidence":
                uploaded = request.files.get("bundle")
                if not uploaded:
                    raise ValueError("请选择执行原件 ZIP")
                projects.attach_run(project, actor, [(form.get("case"), form.get("observation_id"))],
                                    upload=uploaded.stream, select_observation=True)
            elif operation == "submit-review":
                projects.submit_review(project, actor)
            elif operation == "review":
                if form.get("decision") not in ("accept", "return"):
                    raise ValueError("请选择通过或退回")
                projects.review(project, actor, rationale=reason, accept=form["decision"] == "accept",
                                require_submission=True)
            elif operation == "approve":
                projects.approve(project, actor, reason)
        except ValueError as exc:
            return render_project_page(project, role, str(exc), 400, planned_cases=planned_cases or None)
        return redirect(url_for("project_detail", project=project), code=303)

    @app.get("/projects/<project>/evidence/<case>/<evidence_id>")
    def download_evidence(project, case, evidence_id):
        project_access(project)
        try:
            raw = projects.evidence_bytes(project, g.user["username"], case, evidence_id)
        except ValueError:
            abort(404)
        return send_file(BytesIO(raw), mimetype="application/octet-stream", as_attachment=True,
                         download_name=evidence_id + ".bin")

    @app.get("/projects/<project>/runs/<run_id>")
    def download_run(project, run_id):
        project_access(project)
        stream = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        try:
            projects.export_run(project, g.user["username"], run_id, stream)
            stream.seek(0)
            return send_file(stream, mimetype="application/zip", as_attachment=True, download_name=run_id + ".zip")
        except ValueError:
            stream.close()
            abort(404)
        except BaseException:
            stream.close()
            raise

    @app.get("/projects/<project>/report")
    def download_report(project):
        project_access(project)
        try:
            record = projects.snapshot(project, g.user["username"], verify_runs=True)
            report = render_project(record, app.config["REPORT_PROFILE"])
        except ValueError:
            abort(503)
        return send_file(BytesIO(report), mimetype=REPORT_TYPE, as_attachment=True,
                         download_name=project + "-draft.docx")

    return app
