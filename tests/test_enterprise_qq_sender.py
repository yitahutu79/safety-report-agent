"""Realm-local QQ sender tests. All SMTP traffic is intercepted."""
import os
import smtplib
import ssl
from unittest.mock import MagicMock

import pytest

from safety_report import enterprise_qq_sender as mail
from safety_report import enterprise_recovery as recovery
from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_store import EnterpriseStore

ADDRESS = "sample@qq.com"
AUTHORIZATION = "aBcD0123eFgH4567"
PASSWORD = "owner-example-password"
KEY = b"t" * 32


def account(root, realm="internal"):
    store = EnterpriseStore(root / realm, realm, KEY)
    user = store.auth(store.bootstrap()["token"])
    store.set_password(user, user["id"], "mail-owner", PASSWORD)
    return store, store.auth(store.login("mail-owner", PASSWORD)["token"])


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("ANSHE_SMTP_"):
            monkeypatch.delenv(name)
    client = MagicMock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", client)
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **k: pytest.fail("unexpected non-SSL transport"))
    session = client.return_value.__enter__.return_value
    session.send_message.return_value = {}
    return (*account(tmp_path), client, session)


def test_verified_sender_can_be_reloaded_and_removed(mailbox, tmp_path):
    store, user, client, session = mailbox
    assert mail.sender_info(store, user) == {"mode": "none", "masked": ""}
    with pytest.raises(recovery.RecoveryUnavailable):
        mail.effective_smtp(store)
    assert mail.configure_sender(store, user, ADDRESS.upper(), "aBcD 0123 eFgH 4567", PASSWORD) == {"ok": True}
    assert client.call_args.args == ("smtp.qq.com", 465)
    context = client.call_args.kwargs["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    session.login.assert_called_once_with(ADDRESS, AUTHORIZATION)
    session.send_message.assert_called_once()
    message = session.send_message.call_args.args[0]
    assert message["From"] == message["To"] == ADDRESS and "测试" in message["Subject"]
    assert not message["Cc"] and not message["Bcc"] and AUTHORIZATION not in message.get_content()
    path = store.root / mail._FILENAME
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    store = EnterpriseStore(tmp_path / "internal", "internal", KEY)
    assert mail.sender_info(store, user) == {"mode": "qq", "masked": "s***@qq.com"}
    cfg = mail.effective_smtp(store)
    assert (cfg.host, cfg.port, cfg.username, cfg.sender, cfg.password) == (
        "smtp.qq.com", 465, ADDRESS, ADDRESS, AUTHORIZATION
    )
    for secret in (ADDRESS, AUTHORIZATION, PASSWORD):
        assert secret.encode() not in store.db.read_bytes() + path.read_bytes()
    with pytest.raises(Forbidden):
        mail.remove_sender(store, user, "wrong")
    assert mail.remove_sender(store, user, PASSWORD) == {"ok": True}
    assert not path.exists() and mail.sender_info(store, user)["mode"] == "none"
    with store.connect() as c:
        logs = c.execute("SELECT action,outcome FROM audit WHERE action LIKE 'qq_sender_%' ORDER BY id")
        assert [tuple(r) for r in logs] == [
            ("qq_sender_configure", "ok"), ("qq_sender_remove", "denied"), ("qq_sender_remove", "ok")
        ]
    assert store.verify_audit(user)["valid"]


def test_admin_and_input_validation_precede_delivery(mailbox):
    store, user, client, _ = mailbox
    employee = store.auth(store.create_user(user, name="员工", role="employee")["token"])
    for invalid in (employee, dict(user, _scopes=["manage"]), dict(employee, role="superadmin")):
        with pytest.raises(Forbidden):
            mail.sender_info(store, invalid)
        with pytest.raises(Forbidden):
            mail.configure_sender(store, invalid, ADDRESS, AUTHORIZATION, PASSWORD)
        with pytest.raises(Forbidden):
            mail.remove_sender(store, invalid, PASSWORD)
    with pytest.raises(Forbidden):
        mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, "wrong")
    for address, code in [
        ("user@qq.com.example.org", AUTHORIZATION), ("a@qq.com\nBcc: test@other.org", AUTHORIZATION),
        (ADDRESS, ""), (ADDRESS, "bad-code"), (ADDRESS, AUTHORIZATION + "\n"), (ADDRESS, None)
    ]:
        with pytest.raises(ValueError):
            mail.configure_sender(store, user, address, code, PASSWORD)
    client.assert_not_called()
    assert mail.sender_info(store, user)["mode"] == "none"


def test_failed_test_or_write_keeps_previous_settings(mailbox, monkeypatch):
    store, user, _, session = mailbox
    mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    before = (store.root / mail._FILENAME).read_bytes()
    other = "other@qq.com"

    def retry():
        with pytest.raises(ValueError) as error:
            mail.configure_sender(store, user, other, AUTHORIZATION, PASSWORD)
        assert not any(value in str(error.value) for value in (other, AUTHORIZATION))
        assert (store.root / mail._FILENAME).read_bytes() == before
        assert mail.effective_smtp(store).sender == ADDRESS

    session.login.side_effect = smtplib.SMTPAuthenticationError(535, AUTHORIZATION.encode())
    retry()
    session.login.side_effect = None
    session.send_message.return_value = {other: (550, b"refused")}
    retry()
    session.send_message.return_value = {}
    monkeypatch.setattr(mail.os, "replace", MagicMock(side_effect=OSError(AUTHORIZATION)))
    retry()
    with store.connect() as c:
        assert c.execute("SELECT count(*) FROM audit WHERE action='qq_sender_configure' "
                         "AND outcome='failed'").fetchone()[0] == 3


def test_environment_overrides_file_and_cannot_be_overwritten(mailbox, tmp_path, monkeypatch):
    store, user, client, _ = mailbox
    mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    monkeypatch.setenv("ANSHE_SMTP_HOST", "smtp.example.test")
    assert mail.sender_info(store, user)["mode"] == "error"
    with pytest.raises(recovery.RecoveryUnavailable):
        mail.effective_smtp(store)
    with pytest.raises(recovery.RecoveryUnavailable):
        mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    secret = tmp_path / "smtp-pass"
    secret.write_text("test-secret", encoding="utf8")
    monkeypatch.setenv("ANSHE_SMTP_USERNAME", "deployment")
    monkeypatch.setenv("ANSHE_SMTP_FROM", "admin@example.test")
    monkeypatch.setenv("ANSHE_SMTP_PASSWORD_FILE", str(secret))
    assert mail.sender_info(store, user) == {"mode": "environment", "masked": "a***@example.test"}
    assert mail.effective_smtp(store).host == "smtp.example.test"
    with pytest.raises(ValueError):
        mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    with pytest.raises(ValueError):
        mail.remove_sender(store, user, PASSWORD)
    client.assert_called_once()


def test_file_is_realm_bound_and_unreadable_file_is_not_used(mailbox, tmp_path):
    store, user, _, _ = mailbox
    mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    other, other_user = account(tmp_path, "commercial")
    assert mail.sender_info(other, other_user)["mode"] == "none"
    target = other.root / mail._FILENAME
    target.write_bytes((store.root / mail._FILENAME).read_bytes())
    with pytest.raises(recovery.RecoveryUnavailable):
        mail.effective_smtp(other)
    assert mail.sender_info(other, other_user)["mode"] == "error"
    mail.configure_sender(other, other_user, "new@qq.com", AUTHORIZATION, PASSWORD)
    assert mail.effective_smtp(other).sender == "new@qq.com"
    assert mail.effective_smtp(store).sender == ADDRESS


def test_role_is_checked_again_after_delivery(mailbox):
    store, user, _, session = mailbox

    def demote(_):
        with store.connect() as c:
            c.execute("UPDATE users SET role='employee' WHERE id=?", (user["id"],))
        return {}

    session.send_message.side_effect = demote
    with pytest.raises(Forbidden):
        mail.configure_sender(store, user, ADDRESS, AUTHORIZATION, PASSWORD)
    assert not (store.root / mail._FILENAME).exists()
