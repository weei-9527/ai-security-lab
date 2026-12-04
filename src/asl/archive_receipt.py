"""Verify detached Ed25519 signatures for deployment archive receipts."""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .capability import read_small

ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")


def receipt_bytes(digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("归档摘要须为 64 位小写 SHA-256 十六进制")
    return f"ASL-DEPLOYMENT-BACKUP v1\nsha256={digest}\n".encode("ascii")


def _public_key(path):
    lines = read_small(path).splitlines()
    if len(lines) < 3 or lines[0] != b"-----BEGIN PUBLIC KEY-----" or lines[-1] != b"-----END PUBLIC KEY-----":
        raise ValueError("可信公钥须为单个 PEM 格式的 Ed25519 公钥")
    try:
        der = base64.b64decode(b"".join(lines[1:-1]), validate=True)
    except binascii.Error as exc:
        raise ValueError("可信公钥 PEM 编码无效") from exc
    if len(der) != len(ED25519_SPKI) + 32 or not der.startswith(ED25519_SPKI):
        raise ValueError("可信公钥须为 Ed25519")
    return der


def verify_receipt(digest, signature_path, public_key_path):
    receipt = receipt_bytes(digest)
    key = _public_key(public_key_path)
    signature = read_small(signature_path)
    if len(signature) != 64:
        raise ValueError("Ed25519 签名长度不正确")
    openssl = shutil.which("openssl")
    if not openssl:
        raise ValueError("归档验签需要 OpenSSL")
    with tempfile.TemporaryDirectory(prefix="asl-receipt-") as temporary:
        root = Path(temporary)
        (root / "receipt").write_bytes(receipt)
        (root / "key.der").write_bytes(key)
        (root / "signature").write_bytes(signature)
        try:
            result = subprocess.run(
                [openssl, "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                 "-inkey", str(root / "key.der"), "-in", str(root / "receipt"),
                 "-sigfile", str(root / "signature")],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("归档签名校验超时") from exc
        if result.returncode:
            raise ValueError("归档签名校验失败")
    return "sha256:" + hashlib.sha256(key).hexdigest()
