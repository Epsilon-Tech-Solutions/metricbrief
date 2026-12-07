"""Cryptographic helpers for MetricBrief (stdlib only)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import struct
import time


def load_or_create_master_key(key_path: Path) -> bytes:
    """Load encryption master key from env or private key file outside DB and code."""
    env_key = os.environ.get("METRICBRIEF_ENCRYPTION_KEY", "").strip()
    if env_key:
        raw = env_key.encode("utf-8")
        try:
            decoded = base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))
            if len(decoded) >= 32:
                return hashlib.sha256(decoded).digest()
        except Exception:
            pass
        return hashlib.sha256(raw).digest()

    if key_path.exists():
        data = key_path.read_text(encoding="utf-8").strip()
        if data:
            raw_bytes = base64.urlsafe_b64decode(data.encode("ascii"))
            if len(raw_bytes) != 32:
                raise ValueError("Invalid master key length in key file")
            return raw_bytes

    key_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(key_path.parent, 0o700)
    except OSError:
        pass
    new_key = secrets.token_bytes(32)
    encoded = base64.urlsafe_b64encode(new_key).decode("ascii")
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded.encode("ascii"))
    finally:
        os.close(fd)
    return new_key


def _derive_subkeys(master_key: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master_key, b"metricbrief:enc:v1", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"metricbrief:mac:v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    chunks = []
    produced = 0
    counter = 0
    while produced < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunks.append(block)
        produced += len(block)
        counter += 1
    return b"".join(chunks)[:length]


def encrypt_secret(plaintext: str, master_key: bytes, aad: str = "") -> str:
    """Authenticated encryption (Encrypt-then-MAC) for OAuth tokens and MFA secrets."""
    enc_key, mac_key = _derive_subkeys(master_key)
    nonce = secrets.token_bytes(16)
    pt_bytes = plaintext.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(pt_bytes))
    ct = bytes(a ^ b for a, b in zip(pt_bytes, stream))
    auth_input = b"v1|" + aad.encode("utf-8") + b"|" + nonce + ct
    tag = hmac.new(mac_key, auth_input, hashlib.sha256).digest()
    payload = base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")
    return f"v1:{payload}"


def decrypt_secret(token_str: str, master_key: bytes, aad: str = "") -> str:
    """Verify MAC and decrypt ciphertext encrypted with encrypt_secret."""
    if not token_str.startswith("v1:"):
        raise ValueError("Unsupported ciphertext format")
    raw = base64.urlsafe_b64decode(token_str[3:].encode("ascii"))
    if len(raw) < 48:
        raise ValueError("Truncated ciphertext")
    nonce = raw[:16]
    tag = raw[16:48]
    ct = raw[48:]
    enc_key, mac_key = _derive_subkeys(master_key)
    auth_input = b"v1|" + aad.encode("utf-8") + b"|" + nonce + ct
    expected_tag = hmac.new(mac_key, auth_input, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Ciphertext integrity check failed")
    stream = _keystream(enc_key, nonce, len(ct))
    pt = bytes(a ^ b for a, b in zip(ct, stream))
    return pt.decode("utf-8")


def hash_password(password: str, iterations: int = 200000) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 and random 16-byte salt."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dig_b64 = base64.urlsafe_b64encode(digest).decode("ascii")
    return f"pbkdf2_sha256${iterations}${salt_b64}${dig_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify PBKDF2-HMAC-SHA256 password hash in constant time."""
    try:
        algo, iters_s, salt_b64, dig_b64 = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iters_s)
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(dig_b64.encode("ascii"))
    except Exception:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def hash_token(token: str) -> str:
    """SHA-256 hex digest for session/share/verification/OAuth state tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_random_token(num_bytes: int = 32) -> str:
    return secrets.token_urlsafe(num_bytes)


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, for_time: int = None, period: int = 30) -> str:
    if for_time is None:
        for_time = int(time.time())
    padded = secret_b32.upper() + "=" * ((8 - len(secret_b32) % 8) % 8)
    key = base64.b32decode(padded.encode("ascii"))
    counter = int(for_time // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def verify_totp(secret_b32: str, code: str, for_time: int = None) -> bool:
    if not code or not code.isdigit() or len(code) != 6:
        return False
    now = int(time.time()) if for_time is None else for_time
    for drift in (-30, 0, 30):
        expected = compute_totp(secret_b32, for_time=now + drift)
        if hmac.compare_digest(code, expected):
            return True
    return False
