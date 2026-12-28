"""One-way subscription mail fallback. Explicit realm settings always win."""

import json
import os
import re
import smtplib
import tempfile
from email.message import EmailMessage
from pathlib import Path

from cryptography.exceptions import InvalidTag

from . import enterprise_recovery as recovery
from .enterprise_security import Forbidden, check_password

_FILENAME = "qq-sender.aesgcm"


def _deployment_smtp():
    try:
        return recovery.smtp_settings()
    except recovery.RecoveryUnavailable:
        # Fail closed on partial deployment settings instead of silently using
        # a different sender saved in the past.
        if any(key.startswith("ANSHE_SMTP_") for key in os.environ):
            raise
        return None


def _qq(email, authorization):
    email = recovery._address(email)
    if not email.endswith("@qq.com"):
        raise ValueError("请使用以 @qq.com 结尾的 QQ 邮箱地址")
    code = authorization.replace(" ", "") if isinstance(authorization, str) else ""
    if not re.fullmatch(r"[a-zA-Z0-9]{16}", code):
        raise ValueError("请填写 QQ 邮箱的 16 位 SMTP 授权码")
    return recovery._SMTP("smtp.qq.com", 465, "ssl", email, email, code)


def _read_config(store):
    try:
        return (store.root / _FILENAME).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise recovery.RecoveryUnavailable("无法读取发信配置，请联系管理员") from None


def _saved_smtp(store):
    raw = _read_config(store)
    if raw is None:
        return None
    try:
        fields = json.loads(store.open(raw, store.realm + ":qq-sender:v1"))
        return _qq(fields["email"], fields["authorization"])
    except (ValueError, InvalidTag, KeyError, TypeError):
        raise recovery.RecoveryUnavailable("QQ 发信配置不可用，请联系管理员重新配置") from None


def effective_smtp(store):
    settings = _deployment_smtp() or _saved_smtp(store)
    if settings is None and (shared := _shared(store)):
        return shared.check()
    if settings is None:
        raise recovery.RecoveryUnavailable("邮件服务未配置，请联系管理员")
    return settings


def _shared(store):
    if store.realm == "commercial":
        return getattr(store, "shared_sender", None)
    return None


def _admin_password(store, user, c):
    store.admin(user)
    account = store._self_account(c, user)
    # A successful SMTP exchange may outlive a role or account change.
    role = c.execute("SELECT role FROM users WHERE id=?", (account["id"],)).fetchone()
    if not role or role["role"] != "superadmin":
        raise Forbidden("请使用当前库的主管理员账号")
    return account["password"]


def sender_info(store, user):
    with store.connect() as c:
        _admin_password(store, user, c)
    shared = _shared(store)
    flags = {}
    if store.realm == "internal" and getattr(store, "publishes_shared", False):
        flags["publishes_shared"] = True
    try:
        settings = _deployment_smtp()
        mode = "environment" if settings else "qq"
        settings = settings or _saved_smtp(store)
    except recovery.RecoveryUnavailable:
        return {"mode": "error", "masked": "", **flags}
    if settings is None:
        if shared:
            try:
                shared.check()
            except recovery.RecoveryUnavailable:
                return {"mode": "shared_unavailable", "masked": ""}
            return {"mode": "shared", "masked": ""}
        return {"mode": "none", "masked": "", **flags}
    if shared and mode == "qq":
        flags["fallback_shared"] = True
    local, _, domain = settings.sender.partition("@")
    return {"mode": mode, "masked": local[:1] + "***@" + domain, **flags}


def _test_sender(settings, realm):
    account = "企业内部账号" if realm == "internal" else "订阅账号"
    message = EmailMessage()
    message["From"] = message["To"] = settings.sender
    message["Subject"] = f"安设智编 · {account}发信测试"
    message.set_content(
        f"这是一封安设智编{account}的发信测试邮件。"
        "此次测试不绑定收件邮箱，也不会修改登录密码。"
    )
    try:
        recovery._send_message(settings, message)
    except smtplib.SMTPAuthenticationError:
        raise ValueError("QQ 邮箱认证失败，请检查 SMTP 服务和授权码") from None
    except Exception:  # noqa: BLE001 - never expose SMTP diagnostics to clients.
        raise ValueError("测试邮件发送失败，请检查 QQ 邮箱发信权限和服务器网络") from None


def _save(store, settings):
    path = store.root / _FILENAME
    if settings is None:
        path.unlink(missing_ok=True)
        return
    body = json.dumps({"email": settings.sender, "authorization": settings.password}).encode()
    sealed = store.seal(body, store.realm + ":qq-sender:v1")
    # NamedTemporaryFile creates a private file (0600) in the same filesystem.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=store.root, delete=False) as f:
            temp = Path(f.name)
            f.write(sealed)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _require_managed_here():
    if _deployment_smtp() is not None:
        raise ValueError("发信服务由部署环境管理，请联系部署管理员")


def _update(store, user, current_password, *, sender=None):
    action = "qq_sender_remove" if sender is None else "qq_sender_configure"
    try:
        with store.connect() as c:
            previous = _admin_password(store, user, c)
        if not previous:
            raise ValueError("请先设置登录名和密码")
        if not check_password(current_password, previous):
            raise Forbidden("当前密码不正确")
        _require_managed_here()
        expected = _read_config(store)
        if expected is None and _shared(store):
            raise ValueError("共用发件邮箱由企业内部主管理员维护")
        settings = None
        if sender is not None:
            settings = _qq(*sender)
            if settings.password == current_password:
                raise ValueError("请填写 QQ 邮箱专用授权码，勿使用工作台登录密码")
            _test_sender(settings, store.realm)
        # Never hold the database write lock while sending a message. An
        # in-flight test must not overwrite a newer change or undo a removal.
        with store.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if _admin_password(store, user, c) != previous:
                raise Forbidden("账号已变更，请重新登录")
            _require_managed_here()
            if _read_config(store) != expected:
                raise ValueError("发信配置已变化，请刷新后重试")
            _save(store, settings)
    except Forbidden:
        store.audit(user["id"], action, outcome="denied")
        raise
    except Exception as exc:
        store.audit(user["id"], action, outcome="failed")
        if isinstance(exc, OSError):
            raise recovery.RecoveryUnavailable("发信配置未能保存，请检查存储权限") from None
        raise
    store.audit(user["id"], action)
    return {"ok": True}


def configure_sender(store, user, email, authorization, current_password):
    return _update(store, user, current_password, sender=(email, authorization))


def remove_sender(store, user, current_password):
    return _update(store, user, current_password)
