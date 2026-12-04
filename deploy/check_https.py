"""Exercise the real HTTPS entrypoint against disposable synthetic account data."""
import argparse
import io
import re
import ssl
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener
from zipfile import ZipFile

DEMO_PASSWORD = "ASL synthetic deployment test only"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("certificate")
    parser.add_argument("--existing", action="store_true")
    parser.add_argument("--synthetic-run-id")
    args = parser.parse_args()
    target = urlsplit(args.url)
    if target.scheme != "https" or target.hostname != "localhost" or not target.port or target.username:
        parser.error("仅验证本地合成 HTTPS 部署")
    context = ssl.create_default_context(cafile=args.certificate)
    cookie_jar = CookieJar()
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookie_jar), HTTPSHandler(context=context))

    def request(path, fields=None):
        data = urlencode(fields, doseq=True).encode() if fields is not None else None
        try:
            with client.open(Request(args.url + path, data=data), timeout=10) as response:
                return response.status, response.read().decode(), response.geturl()
        except HTTPError as error:
            return error.code, error.read().decode(), error.geturl()

    def csrf(path):
        code, body, _ = request(path)
        assert code == 200, (path, code)
        return re.search(r'name="csrf" value="([^"]+)"', body)[1]

    assert request("/healthz")[:2] == (200, "ok\n")
    assert request("/projects/CI-PROJECT")[2].endswith("/login")
    assert request("/login", {"username": "ci-analyst", "password": DEMO_PASSWORD})[0] == 400
    csrf_login = csrf("/login")
    assert request("/login", {"username": "ci-analyst", "password": DEMO_PASSWORD, "csrf": csrf_login})[2].endswith("/")
    assert any(cookie.name == "asl_session" and cookie.secure for cookie in cookie_jar)
    if not args.existing:
        assert request("/projects/new", {
            "csrf": csrf("/projects/new"), "project": "CI-PROJECT", "client": "合成委托方",
            "sample": "合成样品", "version": "1", "authorization": "CI-SYNTHETIC", "scope": "限离线合成演练",
            "capability": "ASL-DEMO-RAG-001", "reviewer": "ci-reviewer", "approver": "ci-approver",
        })[2].endswith("/projects/CI-PROJECT")
    code, content, _ = request("/projects/CI-PROJECT")
    assert code == 200 and "合成委托方" in content and "方法未就绪" in content
    assert request("/projects/CI-PROJECT/approve", {"csrf": csrf("/projects/CI-PROJECT"), "reason": "越权测试"})[0] == 403
    if args.synthetic_run_id:
        assert re.fullmatch(r"ASL-[0-9a-f]{32}", args.synthetic_run_id)
        code, body, _ = request("/projects/CI-EVIDENCE")
        assert code == 200 and "raw-output.bin#record=1" in body
        with client.open(args.url + "/projects/CI-EVIDENCE/runs/" + args.synthetic_run_id, timeout=10) as response:
            assert response.headers["Content-Type"] == "application/zip"
            with ZipFile(io.BytesIO(response.read())) as archive:
                assert archive.read("raw-output.bin") == b'{"results":{"results":[{"success":false}]}}'
    print("HTTPS、登录、项目隔离和合成委托验证通过")


if __name__ == "__main__":
    main()
