"""Bind supply-chain audit reports to the deployed images and runtime lock."""
import argparse
import hashlib
import json
import re
import tarfile
from collections import Counter
from pathlib import Path


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def saved_image_identity(archive, image):
    with tarfile.open(archive) as files:
        entry = files.getmember("manifest.json")
        if not entry.isfile() or entry.size > 1024 * 1024:
            raise ValueError("Docker 导出清单不是预期的普通文件")
        manifests = json.load(files.extractfile(entry))
        if len(manifests) != 1:
            raise ValueError("每份 Docker 导出包应只含一份受测镜像")
        entry = files.getmember(manifests[0]["Config"])
        if not entry.isfile() or entry.size > 1024 * 1024:
            raise ValueError("Docker 导出镜像配置不是预期的普通文件")
        config = files.extractfile(entry).read()
    exported = json.loads(config)
    layers = exported["rootfs"]["diff_ids"]
    if not layers or any(not re.fullmatch(r"sha256:[0-9a-f]{64}", layer) for layer in layers):
        raise ValueError("导出镜像缺少可验证的文件系统层摘要")
    if layers != image["RootFS"]["Layers"]:
        raise ValueError("Docker 导出包与运行镜像的文件系统层不一致")
    if (exported["os"], exported["architecture"]) != (image["Os"], image["Architecture"]):
        raise ValueError("Docker 导出包与运行镜像平台不一致")
    for field in ("Entrypoint", "Cmd", "Env", "User", "WorkingDir"):
        if (exported["config"].get(field) or None) != (image["Config"].get(field) or None):
            raise ValueError(f"Docker 导出包与运行镜像的配置字段不一致：{field}")
    return {"image_id": image["Id"], "archive_config_id": "sha256:" + hashlib.sha256(config).hexdigest(),
            "diff_ids": layers, "archive_sha256": _sha(archive)}


def _canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _locked_packages(lock):
    pins = {}
    for raw in lock.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            name, version = line.split("==")
        except ValueError as exc:
            raise ValueError("部署依赖必须按版本固定") from exc
        key = _canonical(name)
        if not key or not version or key in pins:
            raise ValueError("部署依赖缺少版本或重复")
        pins[key] = version
    if not pins:
        raise ValueError("未找到运行时依赖")
    return pins


def _python_inventory(source, lock):
    installed = {}
    for package in _read(source):
        name = _canonical(package["name"])
        if name in installed:
            raise ValueError(f"镜像含重复 Python 包：{name}")
        installed[name] = package
    if "ai-security-lab" not in installed:
        raise ValueError("应用镜像缺少 ASL Python 包")
    pins = _locked_packages(lock)
    for name, version in pins.items():
        if installed.get(name, {}).get("version") != version:
            raise ValueError(f"应用镜像 Python 版本与部署锁不一致：{name} {version}")
    return {
        "observed": len(installed),
        "verified_pins": len(pins),
        "other_installed": sorted(installed.keys() - pins.keys()),
        "missing_notices": sorted(name for name, package in installed.items() if not package["notice_sha256"]),
    }


def _findings(report, diff_ids):
    if report["Metadata"].get("DiffIDs") != diff_ids:
        raise ValueError("扫描报告的文件系统层摘要与 Docker 导出包不一致")
    if not report.get("Results") or not report["Metadata"].get("OS"):
        raise ValueError("扫描报告缺少系统或扫描目标")
    records = []
    for result in report["Results"]:
        for finding in result.get("Vulnerabilities") or ():
            records.append({
                "target": result["Target"], "id": finding["VulnerabilityID"],
                "package": finding["PkgName"], "installed": finding["InstalledVersion"],
                "fix": finding.get("FixedVersion") or None, "severity": finding.get("Severity", "UNKNOWN"),
            })
    return sorted(records, key=lambda entry: (entry["package"], entry["id"], entry["target"]))


def _image(directory, label, image_id):
    sbom_path = directory / f"{label}.cdx.json"
    scan_path = directory / f"{label}.scan.json"
    sbom = _read(sbom_path)
    if sbom.get("bomFormat") != "CycloneDX" or not sbom.get("components"):
        raise ValueError("镜像 CycloneDX 清单缺少组件")
    identity_path = directory / f"{label}.image.json"
    identity = _read(identity_path)
    if identity["image_id"] != image_id:
        raise ValueError("Docker 导出包的镜像 ID 与运行镜像不一致")
    scan = _read(scan_path)
    findings = _findings(scan, identity["diff_ids"])
    components = sbom["components"]
    return {
        "image_id": image_id, "scanner_image_id": scan["Metadata"].get("ImageID"),
        "archive_config_id": identity["archive_config_id"],
        "archive_sha256": identity["archive_sha256"], "image_identity_sha256": _sha(identity_path),
        "components": len(components),
        "component_license_missing": sum(not component.get("licenses") for component in components),
        "vulnerability_counts": dict(Counter(row["severity"] for row in findings)),
        "sbom_sha256": _sha(sbom_path), "scan_sha256": _sha(scan_path), "findings": findings,
    }


def summarize(directory, lock, *, commit, scanner, web_id, proxy_id):
    db = directory / "vulnerability-db.json"
    if not _read(db).get("UpdatedAt"):
        raise ValueError("缺少漏洞数据库的更新时间")
    python = directory / "python-notices.json"
    return {
        "validated_source_commit": commit,
        "scanner_image": scanner,
        "database_metadata_sha256": _sha(db),
        "python_inventory_sha256": _sha(python),
        "deployment_lock_sha256": _sha(lock),
        "python_inventory": _python_inventory(python, lock),
        "images": {"web": _image(directory, "web", web_id), "proxy": _image(directory, "proxy", proxy_id)},
        "disposition": "REQUIRES_REVIEW",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("lock", type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--scanner", required=True)
    parser.add_argument("--web-id", required=True)
    parser.add_argument("--proxy-id", required=True)
    args = parser.parse_args()
    result = summarize(args.directory, args.lock, commit=args.commit, scanner=args.scanner,
                       web_id=args.web_id, proxy_id=args.proxy_id)
    with (args.directory / "summary.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    for image, item in result["images"].items():
        print(image, json.dumps(item["vulnerability_counts"], sort_keys=True),
              f"components={item['components']}", f"license_unknown={item['component_license_missing']}")


if __name__ == "__main__":
    main()
