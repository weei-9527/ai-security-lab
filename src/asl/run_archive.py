"""Read or package existing offline run evidence without executing an adapter."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from .assessment import observations
from .capability import read_small
from .core import digest, verify
from .imports import MAX_BYTES as MAX_IMPORT_BYTES, parse
from .runner import validate_sample

CHUNK = 512 * 1024
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MEMBERS = {
    "manifest.json", "plan.json", "pack.json", "environment.json", "results.json",
    "observations.json", "raw-output.bin", "observations.jsonl", "sample.json", "labels-template.jsonl",
}
END_ZIP = struct.Struct("<4s4H2LH")


@dataclass(frozen=True)
class RunArchive:
    path: Path
    run_id: str
    mode: str
    manifest_sha256: str
    archive_sha256: str
    plan: dict
    observations: dict


def _copy(source, output, limit):
    size = 0
    while chunk := source.read(CHUNK):
        size += len(chunk)
        if size > limit:
            raise ValueError("执行原件超过归档限额")
        output.write(chunk)
    return size


def _copy_file(source, output, limit):
    if source.is_symlink() or not source.is_file():
        raise ValueError("执行原件仅允许普通文件")
    with source.open("rb") as incoming, output.open("xb") as outgoing:
        return _copy(incoming, outgoing, limit)


def _pack_directory(source, staging, zip_path):
    if source.is_symlink() or not source.is_dir():
        raise ValueError("执行原件目录不正确")
    remaining = MAX_ARCHIVE_BYTES
    with ZipFile(zip_path, "x", compression=ZIP_STORED) as archive:
        for member in source.iterdir():
            if member.name not in MEMBERS:
                raise ValueError("执行原件含有未知成员")
            target = staging / member.name
            remaining -= _copy_file(member, target, remaining)
            archive.write(target, target.name)
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError("执行原件超过归档限额")


def _unpack_archive(staging, zip_path):
    size = zip_path.stat().st_size
    with zip_path.open("rb") as stream:
        if size < END_ZIP.size:
            raise ValueError("执行归档文件不完整")
        stream.seek(-END_ZIP.size, os.SEEK_END)
        mark, disk, cd_disk, count, total, listing_size, offset, comment = END_ZIP.unpack(stream.read(END_ZIP.size))
    if (mark != b"PK\x05\x06" or disk or cd_disk or comment or count != total or total > len(MEMBERS)
            or listing_size > 64 * 1024 or offset + listing_size != size - END_ZIP.size):
        raise ValueError("执行归档目录格式不受支持")
    try:
        with ZipFile(zip_path) as archive:
            members = archive.infolist()
            names = {item.filename for item in members}
            if len(names) != len(members) or names - MEMBERS:
                raise ValueError("执行归档成员名称无效")
            if any(item.compress_type != ZIP_STORED for item in members) or sum(item.file_size for item in members) > size:
                raise ValueError("执行归档须为未压缩 ZIP")
            for member in members:
                with archive.open(member) as source, (staging / member.filename).open("xb") as target:
                    if _copy(source, target, member.file_size) != member.file_size:
                        raise ValueError("执行归档成员长度错误")
    except (BadZipFile, RuntimeError) as exc:
        raise ValueError("执行归档结构或校验值异常") from exc


def _model_refs(staging, plan):
    raw = read_small(staging / "sample.json")
    if hashlib.sha256(raw).hexdigest() != plan.get("sample_sha256"):
        raise ValueError("执行计划和原始抽样摘要不一致")
    return observations(staging, validate_sample(raw))


def _scanner_refs(staging):
    environment = json.loads(read_small(staging / "environment.json"))
    if environment.get("mode") != "IMPORT":
        raise ValueError("工具原始记录缺少离线导入声明")
    with (staging / "raw-output.bin").open("rb") as stream:
        original = stream.read(MAX_IMPORT_BYTES + 1)
    rows = parse(environment.get("engine"), original)
    return {row["id"]: (f'raw-output.bin#record={row["row"]}',
                        {"ERROR": "ERROR", "UNKNOWN": "UNKNOWN"}.get(row["signal"], "OBSERVED"))
            for row in rows}


@contextmanager
def read_archive(*, source=None, upload=None):
    if (source is None) == (upload is None):
        raise ValueError("须提供一个执行目录或 ZIP 归档")
    with tempfile.TemporaryDirectory(prefix="asl-run-") as temporary:
        staging = Path(temporary) / "members"
        staging.mkdir(mode=0o700)
        path = Path(temporary) / "run.zip"
        if source is not None and source.is_dir():
            _pack_directory(source, staging, path)
        else:
            if upload is None:
                _copy_file(source, path, MAX_ARCHIVE_BYTES)
            else:
                with path.open("xb") as output:
                    _copy(upload, output, MAX_ARCHIVE_BYTES)
            _unpack_archive(staging, path)
        if not verify(staging):
            raise ValueError("执行原件与清单摘要不一致")
        manifest = json.loads(read_small(staging / "manifest.json"))
        plan = json.loads(read_small(staging / "plan.json"))
        mode, run_id = manifest["mode"], manifest.get("run_id")
        if not isinstance(plan, dict) or mode not in ("LOCAL_MODEL", "IMPORT") or mode != plan.get("mode"):
            raise ValueError("仅接收有授权记录的本地模型或离线工具原件")
        if not isinstance(run_id, str) or not re.fullmatch(r"ASL-[0-9a-f]{32}", run_id):
            raise ValueError("执行编号无效")
        try:
            refs = _model_refs(staging, plan) if mode == "LOCAL_MODEL" else _scanner_refs(staging)
        except (AttributeError, IndexError, KeyError, TypeError) as exc:
            raise ValueError("执行记录与对应的观察格式不一致") from exc
        yield RunArchive(path, run_id, mode, digest(staging / "manifest.json"), digest(path), plan, refs)


def package_run(directory, output):
    if directory.is_dir() and output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("执行归档必须写入原件目录之外")
    with read_archive(source=directory) as prepared:
        with tempfile.TemporaryDirectory(prefix=".asl-package-", dir=output.parent) as temporary:
            pending = Path(temporary) / "run.zip"
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as target, prepared.path.open("rb") as source:
                _copy(source, target, MAX_ARCHIVE_BYTES)
            os.link(pending, output)
    return output
