"""站点访问密码加密层。

方案：PBKDF2-HMAC-SHA256（150k 轮）从访问密码派生 32 字节密钥，
AES-256-GCM 加密每个数据文件。与前端 Web Crypto（SubtleCrypto）的
decrypt 流程参数完全对齐，站点数据加密落盘、密码不进仓库。
"""

import base64
import hashlib
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KDF_ITERATIONS = 150_000
CHECK_PLAINTEXT = b"github-hot-gate-ok"  # 校验密文：解出来等于它即密码正确


def derive_key(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, KDF_ITERATIONS, dklen=32)


def new_gate(password: str) -> tuple[bytes, bytes]:
    """每次组装生成新 salt + 密钥，返回 (salt, key)。"""
    salt = os.urandom(16)
    return salt, derive_key(password, salt)


def encrypt_bytes(key: bytes, plaintext: bytes) -> dict:
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, plaintext, None)
    return {
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def build_meta(salt: bytes, key: bytes) -> dict:
    """解锁元数据：salt + 迭代次数 + 一段已知校验密文（供前端验证密码）。"""
    meta = {
        "v": 1,
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    meta.update(encrypt_bytes(key, CHECK_PLAINTEXT))
    return meta
