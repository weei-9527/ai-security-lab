import hashlib
import io
import json
import runpy
import tarfile
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
functions = runpy.run_path(str(DEPLOY / "summarize_audit.py"))
summarize = functions["summarize"]
saved_image_identity = functions["saved_image_identity"]
LAYERS = ["sha256:" + "a" * 64]


def store(path, value):
    path.write_text(json.dumps(value))


def report(tmp_path, *, web_id="sha256:web", proxy_id="sha256:proxy"):
    lock = tmp_path / "requirements.txt"
    lock.write_text("typing_extensions==4.16.0\nFlask==3.1.3\n")
    store(tmp_path / "python-notices.json", [
        {"name": "AI_Security_Lab", "version": "0.1.0.dev0", "notice_sha256": {"LICENSE": "demo"}},
        {"name": "typing_extensions", "version": "4.16.0", "notice_sha256": {}},
        {"name": "Flask", "version": "3.1.3", "notice_sha256": {"LICENSE": "demo"}},
    ])
    store(tmp_path / "vulnerability-db.json", {"UpdatedAt": "2026-12-04T01:00:00Z"})
    for label, image_id in (("web", web_id), ("proxy", proxy_id)):
        store(tmp_path / f"{label}.cdx.json", {"bomFormat": "CycloneDX", "components": [
            {"name": "runtime", "licenses": [{"license": {"id": "MIT"}}]}, {"name": "platform"},
        ]})
        vulnerabilities = [{"VulnerabilityID": "SYNTHETIC-001", "PkgName": "fixture", "InstalledVersion": "1",
                            "FixedVersion": "2", "Severity": "HIGH"}] if label == "web" else []
        store(tmp_path / f"{label}.image.json", {
            "image_id": image_id, "archive_config_id": "config-digest",
            "diff_ids": LAYERS, "archive_sha256": "synthetic",
        })
        store(tmp_path / f"{label}.scan.json", {
            "Metadata": {"ImageID": "scanner-container-config", "DiffIDs": LAYERS, "OS": {"Family": "fixture"}},
            "Results": [{"Target": "fixture", "Vulnerabilities": vulnerabilities}],
        })
    return lock


def test_audit_binds_artifacts_to_image_inputs_and_keeps_findings(tmp_path):
    lock = report(tmp_path)
    result = summarize(tmp_path, lock, commit="synthetic", scanner="fixture",
                       web_id="sha256:web", proxy_id="sha256:proxy")
    assert result["python_inventory"]["verified_pins"] == 2
    assert result["python_inventory"]["missing_notices"] == ["typing-extensions"]
    assert result["images"]["web"]["findings"] == [{
        "target": "fixture", "id": "SYNTHETIC-001", "package": "fixture", "installed": "1", "fix": "2",
        "severity": "HIGH",
    }]
    assert result["images"]["web"]["vulnerability_counts"] == {"HIGH": 1}
    assert result["images"]["web"]["scanner_image_id"] == "scanner-container-config"
    assert result["images"]["proxy"]["vulnerability_counts"] == {}
    assert result["images"]["proxy"]["component_license_missing"] == 1
    assert result["images"]["web"]["sbom_sha256"] == hashlib.sha256(
        (tmp_path / "web.cdx.json").read_bytes()
    ).hexdigest()
    assert result["disposition"] == "REQUIRES_REVIEW"


@pytest.mark.parametrize("failure,message", [
    ("wrong_image", "镜像 ID"),
    ("different_rootfs", "文件系统层摘要"),
    ("unlocked", "部署锁不一致"),
    ("missing_components", "缺少组件"),
    ("empty_results", "扫描目标"),
    ("missing_db_metadata", "更新时间"),
])
def test_incomplete_audit_evidence_is_rejected(tmp_path, failure, message):
    lock = report(tmp_path, web_id="sha256:unexpected" if failure == "wrong_image" else "sha256:web")
    if failure == "unlocked":
        lock.write_text("Flask==3.1.2\n")
    elif failure == "different_rootfs":
        path = tmp_path / "web.scan.json"
        value = json.loads(path.read_text())
        value["Metadata"]["DiffIDs"] = ["sha256:" + "b" * 64]
        store(path, value)
    elif failure == "missing_components":
        store(tmp_path / "proxy.cdx.json", {"bomFormat": "CycloneDX", "components": []})
    elif failure == "empty_results":
        path = tmp_path / "proxy.scan.json"
        value = json.loads(path.read_text())
        value["Results"] = []
        store(path, value)
    elif failure == "missing_db_metadata":
        store(tmp_path / "vulnerability-db.json", {})
    with pytest.raises(ValueError, match=message):
        summarize(tmp_path, lock, commit="synthetic", scanner="fixture",
                  web_id="sha256:web", proxy_id="sha256:proxy")


def test_docker_export_binds_exact_config_and_rootfs(tmp_path):
    config = json.dumps({"rootfs": {"diff_ids": LAYERS}, "os": "linux", "architecture": "amd64",
                         "config": {"Cmd": ["web"], "Entrypoint": []}}).encode()
    source = tmp_path / "image.tar"
    with tarfile.open(source, mode="w") as image:
        for name, payload in (("config.json", config), ("manifest.json", b'[{"Config":"config.json"}]')):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            image.addfile(info, io.BytesIO(payload))
    image = {"Id": "platform-index-digest", "RootFS": {"Layers": LAYERS},
             "Os": "linux", "Architecture": "amd64", "Config": {"Cmd": ["web"], "Entrypoint": None}}
    assert saved_image_identity(source, image) == {
        "image_id": image["Id"], "diff_ids": LAYERS,
        "archive_config_id": "sha256:" + hashlib.sha256(config).hexdigest(),
        "archive_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }
    with pytest.raises(ValueError, match="文件系统层"):
        saved_image_identity(source, image | {"RootFS": {"Layers": []}})
    with pytest.raises(ValueError, match="配置字段.*Cmd"):
        saved_image_identity(source, image | {"Config": {"Cmd": ["other"]}})
