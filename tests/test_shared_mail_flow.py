"""Shared delivery in the joint workbench, using temporary stores and a fake SMTP server."""

import json
import os
import re
import smtplib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from safety_report import enterprise_qq_sender as mail
from safety_report import enterprise_recovery as recovery
from safety_report.enterprise_security import Forbidden
from safety_report.platform_server import Platform

SENDER = "sample@qq.com"
AUTHORIZATION = "testcodefakehere"
RECIPIENT = "user@example.test"
NAME = "same-name"
PASSWORD = "first-password"
NEW_PASSWORD = "replacement-password"


@pytest.fixture
def joint(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("ANSHE_SMTP_", "ANSHE_MAIL_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("ANSHE_CUSTOMER_REGISTRATION", "1")
    client = MagicMock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", client)
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: pytest.fail("unexpected SMTP transport"))
    messages = []
    client.return_value.__enter__.return_value.send_message.side_effect = lambda msg: messages.append(msg) or {}
    # Make reset delivery synchronous and ensure distinct codes for cross-realm checks.
    monkeypatch.setattr(recovery, "_MAILER", SimpleNamespace(submit=lambda f, *a: f(*a)))
    numbers = iter(range(1, 100))
    monkeypatch.setattr(recovery.secrets, "randbelow", lambda _: next(numbers))

    platform = Platform(home=tmp_path / "kb", legacy_data=tmp_path / "docs")
    try:
        admins = {}
        for realm, store in platform.stores.items():
            credential = (platform.home / realm / "keys" / "storage.admin.json").read_text()
            owner = store.auth(json.loads(credential)["token"])
            login = NAME if realm == "internal" else "subscription-admin"
            store.set_password(owner, owner["id"], login, PASSWORD)
            admins[realm] = store.auth(store.login(login, PASSWORD)["token"])
        internal, commercial = platform.stores["internal"], platform.stores["commercial"]
        commercial.register_customer({"username": NAME, "password": PASSWORD})
        yield internal, commercial, admins["internal"], admins["commercial"], messages
    finally:
        platform.close()


def _code(message, purpose, account="订阅账号", sender=SENDER):
    assert message["From"] == sender and message["To"] == RECIPIENT
    assert account + purpose + "验证码" in message["Subject"]
    assert account + purpose in message.get_content()
    assert AUTHORIZATION not in message.as_string()
    return re.search(r"验证码为 ([0-9]{8})", message.get_content())[1]


def test_shared_sender_live_configuration_and_removal(joint):
    internal, commercial, owner, admin, messages = joint
    user = commercial.auth(commercial.login(NAME, PASSWORD)["token"])
    assert mail.sender_info(commercial, admin)["mode"] == "shared_unavailable"
    assert not commercial.recovery_info(user)["configured"]
    with pytest.raises(recovery.RecoveryUnavailable):
        commercial.bind_email_start(user, RECIPIENT, PASSWORD)
    assert not messages

    mail.configure_sender(internal, owner, SENDER, AUTHORIZATION, PASSWORD)
    assert mail.sender_info(internal, owner)["publishes_shared"]
    info = mail.sender_info(commercial, admin)
    assert info["mode"] == "shared" and not info.get("masked")
    assert "qq.com" not in str(info) and AUTHORIZATION not in str(info)
    assert commercial.recovery_info(user)["configured"]
    with pytest.raises(ValueError):
        mail.configure_sender(commercial, admin, "unexpected@qq.com", AUTHORIZATION, PASSWORD)
    assert not (commercial.root / mail._FILENAME).exists()
    assert len(messages) == 1 and messages[0]["To"] == SENDER

    commercial.bind_email_start(user, RECIPIENT, PASSWORD)
    commercial.bind_email_confirm(user, RECIPIENT, _code(messages[-1], "绑定邮箱"))
    mail.remove_sender(internal, owner, PASSWORD)
    assert mail.sender_info(commercial, admin)["mode"] == "shared_unavailable"
    status = commercial.recovery_info(user)
    assert not status["configured"] and status["email_masked"]
    with pytest.raises(recovery.RecoveryUnavailable):
        commercial.password_change_start(user, RECIPIENT)
    assert len(messages) == 2

    replacement = "another@qq.com"
    mail.configure_sender(internal, owner, replacement, AUTHORIZATION, PASSWORD)
    commercial.password_reset_start(NAME, RECIPIENT)
    code = _code(messages[-1], "找回密码", sender=replacement)
    commercial.password_reset_finish(NAME, RECIPIENT, code, NEW_PASSWORD)
    assert commercial.auth(commercial.login(NAME, NEW_PASSWORD)["token"])["id"] == user["id"]


def test_shared_mail_keeps_same_name_bindings_codes_and_sessions_separate(joint):
    internal, commercial, owner, _admin, messages = joint
    mail.configure_sender(internal, owner, SENDER, AUTHORIZATION, PASSWORD)
    staff_token = internal.login(NAME, PASSWORD)["token"]
    customer_token = commercial.login(NAME, PASSWORD)["token"]
    user = commercial.auth(customer_token)
    with pytest.raises(Forbidden):
        mail.sender_info(commercial, user)

    internal.bind_email_start(owner, RECIPIENT, PASSWORD)
    internal_code = _code(messages[-1], "绑定邮箱", "企业内部账号")
    commercial.bind_email_start(user, RECIPIENT, PASSWORD)
    customer_code = _code(messages[-1], "绑定邮箱")
    with pytest.raises(ValueError):
        commercial.bind_email_confirm(user, RECIPIENT, internal_code)
    assert commercial.bind_email_confirm(user, RECIPIENT, customer_code)["ok"]
    assert not internal.recovery_info(owner)["email_masked"]
    assert internal.bind_email_confirm(owner, RECIPIENT, internal_code)["ok"]

    internal.password_change_start(owner, RECIPIENT)
    internal_code = _code(messages[-1], "修改登录密码", "企业内部账号")
    commercial.password_change_start(user, RECIPIENT)
    customer_code = _code(messages[-1], "修改登录密码")
    with pytest.raises(ValueError):
        internal.password_change_finish(owner, RECIPIENT, customer_code, NEW_PASSWORD)
    assert commercial.password_change_finish(user, RECIPIENT, customer_code, NEW_PASSWORD)["ok"]
    with pytest.raises(Forbidden):
        commercial.auth(customer_token)
    with pytest.raises(Forbidden):
        commercial.login(NAME, PASSWORD)
    customer = commercial.auth(commercial.login(NAME, NEW_PASSWORD)["token"])
    assert customer["id"] == user["id"] and commercial.recovery_info(customer)["email_masked"]
    assert internal.auth(staff_token)["id"] == owner["id"]
    assert internal.login(NAME, PASSWORD)["token"]
    assert internal.password_change_finish(owner, RECIPIENT, internal_code, "staff-only-password")["ok"]
    assert commercial.login(NAME, NEW_PASSWORD)["token"]
    assert len(messages) == 5


def test_independent_commercial_sender_takes_precedence_then_falls_back(joint, monkeypatch):
    internal, commercial, owner, admin, messages = joint
    private = "subscription@qq.com"
    # Simulate a subscription sender that existed before the joint deployment.
    with monkeypatch.context() as previous:
        previous.delattr(commercial, "shared_sender")
        mail.configure_sender(commercial, admin, private, AUTHORIZATION, PASSWORD)
    mail.configure_sender(internal, owner, SENDER, AUTHORIZATION, PASSWORD)
    info = mail.sender_info(commercial, admin)
    assert info["mode"] == "qq" and info["fallback_shared"]
    user = commercial.auth(commercial.login(NAME, PASSWORD)["token"])
    commercial.bind_email_start(user, RECIPIENT, PASSWORD)
    code = _code(messages[-1], "绑定邮箱", sender=private)
    commercial.bind_email_confirm(user, RECIPIENT, code)
    mail.remove_sender(commercial, admin, PASSWORD)
    assert mail.sender_info(commercial, admin)["mode"] == "shared"
    commercial.password_change_start(user, RECIPIENT)
    _code(messages[-1], "修改登录密码")
