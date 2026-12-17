"""Shared exceptions and local credential primitives."""

import hashlib, hmac, secrets


class Forbidden(PermissionError):
    pass


def password_hash(password):
    if not isinstance(password, str) or not password.strip() or len(password) < 6 or len(password) > 256:
        raise ValueError("密码需6—256位，不能全为空格")
    salt = secrets.token_bytes(16)
    return salt + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def check_password(password, digest):
    if not digest or not isinstance(password, str) or len(password) > 256:
        return False
    return hmac.compare_digest(
        digest[16:],
        hashlib.pbkdf2_hmac("sha256", password.encode(), digest[:16], 600_000),
    )
