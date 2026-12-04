import io
import re
import sqlite3
from pathlib import Path

import pytest
import yaml
from docx import Document

pytest.importorskip("flask")

from asl.projects import ProjectStore, initialize
from asl.web import create_app
from asl.web_auth import AuthStore

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "capabilities.demo.yaml"
CAPABILITY = "ASL-DEMO-RAG-001"
PASSWORD = "synthetic offline test password"
BASE = "https://localhost"
TEAM = ("alice", "bob", "charlie", "external")


@pytest.fixture(scope="module")
def stored_accounts(tmp_path_factory):
    path = tmp_path_factory.mktemp("auth") / "accounts.sqlite"
    accounts = AuthStore(path)
    accounts.initialize()
    for username in TEAM:
        accounts.set_account(username, PASSWORD, may_create=username == "alice")
    return path


@pytest.fixture
def web(tmp_path, stored_accounts):
    auth_path = tmp_path / "accounts.sqlite"
    auth_path.touch(mode=0o600)
    with sqlite3.connect(stored_accounts) as source, sqlite3.connect(auth_path) as target:
        source.backup(target)
    records = initialize(tmp_path / "projects.sqlite")
    registry = tmp_path / "registry.yaml"
    data = yaml.safe_load(EXAMPLE.read_text())
    data["capabilities"][0].update(
        method_status="METHOD_CONFIRMED", method_record_reference="TEST:M", method_authorizer="method-owner",
        scope_status="DECLARED_IN_SCOPE", scope_reference="TEST:S", scope_reviewer="scope-owner",
    )
    registry.write_text(yaml.safe_dump(data, allow_unicode=True))
    return create_app({
        "TESTING": True, "SECRET_KEY": b"example-secret-for-tests-only" * 2,
        "PROJECT_DATABASE": records, "ACCOUNT_DATABASE": auth_path, "REGISTRY": registry,
    })


def token(client, path, *, expected=200):
    page = client.get(path, base_url=BASE)
    assert page.status_code == expected
    raw = page.get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', raw).group(1)


def signing_in(app, actor):
    client = app.test_client()
    response = client.post("/login", base_url=BASE, data={
        "username": actor, "password": PASSWORD, "csrf": token(client, "/login"),
    })
    assert response.status_code == 303
    cookie = response.headers["Set-Cookie"]
    assert all(name in cookie for name in ("Secure", "HttpOnly", "SameSite=Lax"))
    return client


def post(client, path, body, *, from_page, status=303):
    response = client.post(path, base_url=BASE, data=body | {"csrf": token(client, from_page)})
    assert response.status_code == status, response.get_data(as_text=True)[:500]
    return response


def create_record(analyst, project="P001"):
    return post(analyst, "/projects/new", {
        "project": project, "client": "<script>样例</script>", "sample": "合成样品", "version": "1.0",
        "authorization": "SYNTHETIC-AUTH", "scope": "仅限合成样品和离线演练", "capability": CAPABILITY, "reviewer": "bob", "approver": "charlie",
        "analyst": "external",
    }, from_page="/projects/new")


def test_private_web_project_end_to_end(web):
    analyst, reviewer, approver = [signing_in(web, username) for username in TEAM[:3]]
    assert create_record(analyst).headers["Location"] == "/projects/P001"
    detail = "/projects/P001"
    assert "P001" in reviewer.get("/", base_url=BASE).get_data(as_text=True)
    page = analyst.get(detail, base_url=BASE).get_data(as_text=True)
    assert "&lt;script&gt;样例&lt;/script&gt;" in page and "<script>样例</script>" not in page
    post(reviewer, detail + "/contract-review", {"reason": "检查合成合同"}, from_page=detail)
    proposal = analyst.get(detail, base_url=BASE).get_data(as_text=True)
    assert 'value="Q001"' in proposal and "SOP-DEMO-RAG" in proposal
    post(analyst, detail + "/plan", {
        "case": "Q01", "capability": CAPABILITY, "procedure": "核对合成样品材料",
    }, from_page=detail)
    active = analyst.get(detail, base_url=BASE).get_data(as_text=True)
    assert "当前 Web 未配置可用运行器" in active
    assert "请逐项保存人工判定后提交" in active
    premature = post(analyst, detail + "/submit-review", {}, from_page=detail, status=400)
    assert "缺少逐题判定" in premature.get_data(as_text=True)
    early_review = post(reviewer, detail + "/review", {"decision": "accept", "reason": "提前复核"},
                        from_page=detail, status=400)
    assert "请等待检测人员" in early_review.get_data(as_text=True)
    report_data = b"synthetic evidence\x00"
    post(analyst, detail + "/evidence", {
        "case": "Q01", "source": "原始记录 R1", "observation": "OBSERVED",
        "record": (io.BytesIO(report_data), "synthetic.html"),
    }, from_page=detail)
    projects = ProjectStore(web.config["PROJECT_DATABASE"])
    record = projects.snapshot("P001", "alice")
    evidence = record["evidence"][0]["id"]
    assert record["evidence"][0]["actor"] == "alice"
    retrieved = reviewer.get(f"{detail}/evidence/Q01/{evidence}", base_url=BASE)
    assert retrieved.data == report_data and retrieved.mimetype == "application/octet-stream"
    assert retrieved.headers["Content-Disposition"].startswith("attachment")
    post(analyst, detail + "/decision", {
        "case": "Q01", "evidence_id": evidence, "verdict": "PASS", "reason": "合成判据达成",
    }, from_page=detail)
    post(analyst, detail + "/submit-review", {}, from_page=detail)
    duplicate = post(analyst, detail + "/submit-review", {}, from_page=detail, status=400)
    assert "项目已提交复核" in duplicate.get_data(as_text=True)
    locked = post(analyst, detail + "/decision", {
        "case": "Q01", "evidence_id": evidence, "verdict": "FAIL", "reason": "提交后修改",
    }, from_page=detail, status=400)
    assert "等待复核人员" in locked.get_data(as_text=True)
    post(reviewer, detail + "/review", {"decision": "return", "reason": "补充判定理由"}, from_page=detail)
    post(analyst, detail + "/decision", {
        "case": "Q01", "evidence_id": evidence, "verdict": "PASS", "reason": "补充合成判据达成依据",
    }, from_page=detail)
    post(analyst, detail + "/submit-review", {}, from_page=detail)
    post(reviewer, detail + "/review", {"decision": "accept", "reason": "复核了原始材料"}, from_page=detail)
    post(approver, detail + "/approve", {"reason": "同意合成记录内部批准"}, from_page=detail)
    final = projects.snapshot("P001", "alice")
    assert final["state"] == "APPROVED"
    assert [event["actor"] for event in final["events"][-2:]] == ["bob", "charlie"]
    submissions = [event["detail"]["revisions"] for event in final["events"] if event["action"] == "REVIEW_SUBMITTED"]
    assert submissions == [{"Q01": 1}, {"Q01": 2}]
    docx = reviewer.get(detail + "/report", base_url=BASE)
    assert docx.status_code == 200 and "attachment" in docx.headers["Content-Disposition"]
    paragraphs = "\n".join(p.text for p in Document(io.BytesIO(docx.data)).paragraphs)
    assert all(text in paragraphs for text in ("DRAFT", evidence, "复核了原始材料", "同意合成记录内部批准", "仅限合成样品和离线演练"))
    with projects.transaction(write=True) as db:
        db.execute("UPDATE evidence SET content=? WHERE id=?", (b"changed", evidence))
    assert reviewer.get(detail, base_url=BASE).status_code == 503
    assert reviewer.get(detail + "/report", base_url=BASE).status_code == 503
    assert reviewer.get(f"{detail}/evidence/Q01/{evidence}", base_url=BASE).status_code == 404


def test_isolation_permissions_csrf_headers_and_upload_limits(web):
    anonymous = web.test_client()
    assert anonymous.get("/", base_url=BASE).headers["Location"] == "/login"
    assert anonymous.post("/login", base_url=BASE).status_code == 400
    assert anonymous.get("/login", base_url="https://wrong.example").status_code == 400
    analyst = signing_in(web, "alice")
    reviewer = signing_in(web, "bob")
    other = signing_in(web, "external")
    create_record(analyst)
    detail = "/projects/P001"
    assert "P001" not in other.get("/", base_url=BASE).get_data(as_text=True)
    assert other.get(detail, base_url=BASE).status_code == 404
    assert other.get(detail + "/report", base_url=BASE).status_code == 404
    assert other.get(detail + "/evidence/Q01/not-visible", base_url=BASE).status_code == 404
    assert other.get("/projects/new", base_url=BASE).status_code == 403
    post(other, detail + "/approve", {"reason": "非成员"}, from_page="/", status=404)
    post(analyst, detail + "/contract-review", {"reason": "指定他人身份", "actor": "bob"},
         from_page=detail, status=403)
    assert reviewer.post(detail + "/contract-review", base_url=BASE, data={"reason": "缺少令牌"}).status_code == 400
    assert reviewer.post(detail + "/contract-review", base_url=BASE, data={
        "reason": "错误令牌", "csrf": "外部请求",
    }).status_code == 400
    post(reviewer, detail + "/contract-review", {"reason": "允许合成计划"}, from_page=detail)
    post(analyst, detail + "/plan", {"case": "Q1", "capability": CAPABILITY, "procedure": "样例"},
         from_page=detail)
    post(analyst, detail + "/evidence", {"case": "Q1", "source": "合成", "observation": "OBSERVED",
                                          "record": (io.BytesIO(b"a" * (3 * 1024 * 1024)), "large.bin")},
         from_page=detail, status=413)
    response = analyst.get(detail, base_url=BASE)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert not ProjectStore(web.config["PROJECT_DATABASE"]).snapshot("P001", "alice")["evidence"]


def test_session_revocation_and_auth_throttle(web):
    client = signing_in(web, "alice")
    csrf = token(client, "/")
    stolen = client.get_cookie("asl_session").value
    assert client.post("/logout", base_url=BASE, data={"csrf": csrf}).status_code == 303
    replay = web.test_client()
    replay.set_cookie("asl_session", stolen)
    assert replay.get("/", base_url=BASE).headers["Location"] == "/login"
    client = signing_in(web, "bob")
    accounts = AuthStore(web.config["ACCOUNT_DATABASE"])
    accounts.disable("bob")
    assert client.get("/", base_url=BASE).headers["Location"] == "/login"
    with accounts.connect() as db:
        stored = db.execute("SELECT password_hash FROM accounts WHERE username='alice'").fetchone()[0]
        assert PASSWORD not in stored and stored.startswith("scrypt:")
    guest = web.test_client()
    csrf = token(guest, "/login")
    for _ in range(8):
        failed = guest.post("/login", base_url=BASE, data={
            "csrf": csrf, "username": "unknown", "password": "incorrect",
        })
        assert failed.status_code == 401
    assert guest.post("/login", base_url=BASE, data={
        "csrf": csrf, "username": "unknown", "password": "incorrect",
    }).status_code == 429


def test_http_demo_rejects_nonlocal_requests(web):
    demo = create_app(web.config | {"HTTP_LOOPBACK": True})
    browser = demo.test_client()
    assert browser.get("/login", environ_overrides={"REMOTE_ADDR": "192.0.2.9"}).status_code == 403
    assert browser.get("/login", base_url="http://wrong.example").status_code == 400
    assert browser.get("/login").status_code == 200


def test_offline_execution_archive_on_web(web, tmp_path):
    from asl.imports import import_bundle
    from asl.run_archive import package_run

    analyst, reviewer, other = [signing_in(web, username) for username in ("alice", "bob", "external")]
    create_record(analyst)
    detail = "/projects/P001"
    post(reviewer, detail + "/contract-review", {"reason": "检查合成测试范围"}, from_page=detail)
    post(analyst, detail + "/plan", {"case": "Q01", "capability": CAPABILITY, "procedure": "核对原始观察"},
         from_page=detail)
    raw = tmp_path / "scanner.json"
    raw.write_text('{"results":{"results":[{"success":false}]}}')
    bundle = import_bundle(raw, tmp_path / "runs", engine="promptfoo", tool_version="fixture", project="P001",
                           sample="合成样品", sample_version="1.0", operator="synthetic", authorization="SYNTHETIC-AUTH")
    archive = package_run(bundle, tmp_path / "package.zip").read_bytes()

    def fields():
        return {"case": "Q01", "bundle": (io.BytesIO(archive), "existing.zip")}

    post(other, detail + "/execution-evidence", fields(), from_page="/", status=404)
    post(reviewer, detail + "/execution-evidence", fields(), from_page=detail, status=403)
    post(analyst, detail + "/execution-evidence", fields(), from_page=detail)
    page = reviewer.get(detail, base_url=BASE).get_data(as_text=True)
    assert "PF-0001" in page and "raw-output.bin#record=1" in page
    archive_url = f"{detail}/runs/{bundle.name}"
    assert other.get(archive_url, base_url=BASE).status_code == 404
    downloaded = reviewer.get(archive_url, base_url=BASE)
    assert downloaded.mimetype == "application/zip" and downloaded.data == archive
    assert downloaded.headers["Content-Disposition"].startswith("attachment")

    raw.write_text('{"results":{"results":[{"success":false},{"success":true}]}}')
    combined = import_bundle(raw, tmp_path / "runs", engine="promptfoo", tool_version="fixture", project="P001",
                             sample="合成样品", sample_version="1.0", operator="synthetic", authorization="SYNTHETIC-AUTH")
    combined_archive = package_run(combined, tmp_path / "combined.zip").read_bytes()
    rejected = post(analyst, detail + "/execution-evidence", {
        "case": "Q01", "bundle": (io.BytesIO(combined_archive), "combined.zip"),
    }, from_page=detail, status=400)
    assert "原件包含多条观察且无法匹配" in rejected.get_data(as_text=True)
    assert len(ProjectStore(web.config["PROJECT_DATABASE"]).snapshot("P001", "alice")["runs"]) == 1


def test_wizard_validation_and_blocked_capability(web):
    analyst, reviewer = [signing_in(web, username) for username in TEAM[:2]]
    start = analyst.get("/projects/new", base_url=BASE).get_data(as_text=True)
    assert 'aria-current="step"' in start and 'name="project" maxlength="80" value="ASL-' in start
    fields = {
        "project": "BLOCKED-001", "client": "演练委托", "sample": "合成样品", "version": "1",
        "authorization": "SYNTHETIC-AUTH", "capability": "ASL-DEMO-AGENT-001",
        "reviewer": "bob", "approver": "charlie",
    }
    missing = post(analyst, "/projects/new", fields, from_page="/projects/new", status=400)
    assert "请填写授权检测范围" in missing.get_data(as_text=True)
    post(analyst, "/projects/new", fields | {"scope": "离线合成"}, from_page="/projects/new")
    detail = "/projects/BLOCKED-001"
    page = reviewer.get(detail, base_url=BASE).get_data(as_text=True)
    assert "方法未就绪" in page and "请将上述原因交给管理员处理" in page
    assert "完成合同评审" not in page
    attempt = post(reviewer, detail + "/contract-review", {"reason": "尝试越过阻塞"}, from_page=detail, status=400)
    assert "存在未解决" in attempt.get_data(as_text=True)
