"""Offline recovery tests. No message leaves the process."""
import re
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest

from safety_report import enterprise_recovery as recovery
from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_store import EnterpriseStore

EMAIL = "case+tag@example.test"
LOGIN = "owner"
PASSWORD = "first-pass-1"
NEW = "changed-pass-2"


def make_store(root, realm="internal"):
    store = EnterpriseStore(root / realm, realm, b"x" * 32)
    raw = store.bootstrap()
    admin = store.auth(raw["token"])
    store.set_password(admin, admin["id"], LOGIN, PASSWORD)
    return store, store.auth(store.login(LOGIN, PASSWORD)["token"])


@pytest.fixture
def account(tmp_path):
    return make_store(tmp_path)


@pytest.fixture
def smtp(monkeypatch, tmp_path):
    secret = tmp_path / "mail-secret"
    secret.write_text("not-a-real-mail-secret\n", encoding="utf-8")
    for key, value in {"HOST": "smtp.example.test", "FROM": "service@example.test",
                           "USERNAME": "example", "PASSWORD_FILE": secret}.items():
        monkeypatch.setenv("ANSHE_SMTP_" + key, str(value))
    monkeypatch.delenv("ANSHE_SMTP_SECURITY", raising=False)
    monkeypatch.delenv("ANSHE_SMTP_PORT", raising=False)
    monkeypatch.setattr(recovery.smtplib, "SMTP_SSL", MagicMock())
    monkeypatch.setattr(recovery.smtplib, "SMTP", MagicMock())


@pytest.fixture
def outbox(smtp, monkeypatch):
    sent = []
    monkeypatch.setattr(recovery, "send_recovery_email",
                        lambda cfg, recipient, realm, purpose, code: sent.append((recipient, realm, purpose, code)))
    # Execute the delivery worker synchronously for deterministic state checks.
    monkeypatch.setattr(recovery, "_MAILER", SimpleNamespace(submit=lambda f, *a: f(*a)))
    return sent


def bind(account, outbox, email=EMAIL):
    s, user = account
    assert s.bind_email_start(user, email, PASSWORD) == {"ok": True}
    code = outbox[-1][-1]
    assert re.fullmatch("[0-9]{8}", code)
    assert s.bind_email_confirm(user, email, code) == {"ok": True}
    return code


def test_unconfigured_response_is_independent_of_identity(account, monkeypatch):
    s, owner = account
    monkeypatch.delenv("ANSHE_SMTP_HOST", raising=False)
    assert s.recovery_info(owner) == {"configured": False, "has_password": True, "email_masked": ""}
    for name in (LOGIN, "missing"):
        with pytest.raises(recovery.RecoveryUnavailable, match="邮件服务未配置"):
            s.password_reset_start(name, EMAIL)
    with pytest.raises(recovery.RecoveryUnavailable):
        s.bind_email_start(owner, EMAIL, PASSWORD)


def test_verified_binding_and_reset_revoke_sessions_without_storing_secrets(account, outbox):
    s, user = account
    tokens = [s.login(LOGIN, PASSWORD)["token"] for _ in range(2)]
    with pytest.raises(Forbidden, match="当前密码"):
        s.bind_email_start(user, EMAIL, "wrong")
    with pytest.raises(Forbidden):
        s.bind_email_start(dict(user, _scopes=["manage"]), EMAIL, PASSWORD)
    assert s.password_reset_start(LOGIN, EMAIL) == {"ok": True}
    assert outbox == []
    first = bind(account, outbox, EMAIL.upper())
    assert s.recovery_info(user) == {"configured": True, "email_masked": "c***@example.test", "has_password": True}
    assert s.password_reset_start("missing", EMAIL) == {"ok": True}
    assert s.password_reset_start(LOGIN, "other@example.test") == {"ok": True}
    assert len(outbox) == 1
    assert s.password_reset_start(LOGIN, EMAIL) == s.password_reset_start(LOGIN, EMAIL.upper()) == {"ok": True}
    assert len(outbox) == 2
    recipient, realm, purpose, code = outbox[-1]
    assert (recipient, realm, purpose) == (EMAIL, "internal", "reset")
    assert re.fullmatch("[0-9]{8}", code)
    raw = s.db.read_bytes()
    for secret in (EMAIL, PASSWORD, first, code, "not-a-real-mail-secret"):
        assert secret.encode() not in raw
    for invalid in ("12345", "      ", "X"*257, LOGIN):
        with pytest.raises(ValueError):
            s.password_reset_finish(LOGIN, EMAIL, code, invalid)
    assert s.password_reset_finish(LOGIN, EMAIL, code, NEW) == {"ok": True}
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, EMAIL, code, "second-change")
    for t in tokens:
        with pytest.raises(Forbidden):
            s.auth(t)
    with pytest.raises(Forbidden):
        s.login(LOGIN, PASSWORD)
    assert s.auth(s.login(LOGIN, NEW)["token"])["id"] == user["id"]
    assert NEW.encode() not in s.db.read_bytes()
    assert s.verify_audit(user)["valid"]


@pytest.mark.parametrize("realm", ["internal", "commercial"])
def test_signed_in_email_change_http_keeps_identity_and_revokes_sessions(tmp_path, outbox, realm, monkeypatch):
    from test_enterprise_extended import endpoint

    s, owner = make_store(tmp_path, realm)
    name = "member"
    if realm == "commercial":
        monkeypatch.setenv("ANSHE_CUSTOMER_REGISTRATION", "1")
        s.register_customer({"username": name, "password": PASSWORD})
    else:
        s.create_user(owner, name=name, role="employee", username=name, password=PASSWORD)
    sessions = [s.login(name, PASSWORD)["token"] for _ in range(2)]
    user = s.auth(sessions[0])
    bind((s, user), outbox)
    before = s.recovery_info(user)
    with endpoint(s) as request:
        with pytest.raises(HTTPError) as invalid:
            request("/api/recovery/change-request", sessions[0], {"email": EMAIL, "user_id": owner["id"]})
        assert invalid.value.code == 400
        assert request("/api/recovery/change-request", sessions[0], {"email": EMAIL.upper()})["ok"]
        recipient, domain, purpose, code = outbox[-1]
        assert (recipient, domain, purpose) == (EMAIL, realm, "change")
        assert re.fullmatch("[0-9]{8}", code)
        result = request("/api/recovery/change-confirm", sessions[0],
                         {"email": EMAIL, "code": code, "password": NEW})
        assert result["ok"]
    for token in sessions:
        with pytest.raises(Forbidden):
            s.auth(token)
    with pytest.raises(Forbidden):
        s.login(name, PASSWORD)
    current = s.auth(s.login(name, NEW)["token"])
    assert current["id"] == user["id"] and current["username"] == name
    assert s.recovery_info(current) == before
    with pytest.raises(ValueError):
        s.password_change_finish(current, EMAIL, code, "another-password")


def test_email_change_requires_own_verified_address_and_interactive_session(account, outbox, monkeypatch):
    from test_enterprise_extended import endpoint

    s, user = account
    with pytest.raises((ValueError, Forbidden)):
        s.password_change_start(user, EMAIL)
    assert not outbox
    bind(account, outbox)
    with pytest.raises((ValueError, Forbidden)):
        s.password_change_start(user, "other@example.test")
    api_key = s.create_api_key(user, "service", ["manage"], time.time() + 3600)["token"]
    with endpoint(s) as request:
        with pytest.raises(HTTPError) as denied:
            request("/api/recovery/change-request", api_key, {"email": EMAIL})
        assert denied.value.code == 403
        assert len(outbox) == 1
        s.password_change_start(user, EMAIL)
        code = outbox[-1][-1]
        with pytest.raises(HTTPError) as denied:
            request("/api/recovery/change-confirm", api_key, {"email": EMAIL, "code": code, "password": NEW})
        assert denied.value.code == 403
    with pytest.raises((ValueError, Forbidden)):
        s.password_change_finish(user, "other@example.test", code, NEW)
    monkeypatch.delenv("ANSHE_SMTP_HOST")
    with pytest.raises(recovery.RecoveryUnavailable):
        s.password_change_start(user, EMAIL)
    with pytest.raises(recovery.RecoveryUnavailable):
        s.password_change_finish(user, EMAIL, code, NEW)
    assert len(outbox) == 2
    assert s.login(LOGIN, PASSWORD)["token"]


def test_email_change_codes_cannot_bind_or_reset_and_vice_versa(account, outbox, monkeypatch):
    s, user = account
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    numbers = iter(range(1, 10))
    monkeypatch.setattr(recovery.secrets, "randbelow", lambda _: next(numbers))
    bind(account, outbox)
    s.bind_email_start(user, EMAIL, PASSWORD)
    with pytest.raises(ValueError):
        s.password_change_finish(user, EMAIL, outbox[-1][-1], NEW)
    s.password_reset_start(LOGIN, EMAIL)
    assert outbox[-1][2] == "reset"
    with pytest.raises(ValueError):
        s.password_change_start(user, EMAIL)
    with pytest.raises(ValueError):
        s.password_change_finish(user, EMAIL, outbox[-1][-1], NEW)
    now[0] += recovery.RESEND_INTERVAL
    s.password_change_start(user, EMAIL)
    code = outbox[-1][-1]
    count = len(outbox)
    s.password_reset_start(LOGIN, EMAIL)
    assert len(outbox) == count
    with pytest.raises(ValueError):
        s.bind_email_confirm(user, EMAIL, code)
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, EMAIL, code, NEW)
    assert s.login(LOGIN, PASSWORD)["token"]
    assert s.password_change_finish(user, EMAIL, code, NEW)["ok"]


def test_email_change_resend_expiry_and_new_password_validation(account, outbox, monkeypatch):
    s, user = account
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    numbers = iter(range(1, 10))
    monkeypatch.setattr(recovery.secrets, "randbelow", lambda _: next(numbers))
    bind(account, outbox)
    s.password_change_start(user, EMAIL)
    original = outbox[-1][-1]
    with pytest.raises(ValueError):
        s.password_change_start(user, EMAIL)
    assert len(outbox) == 2
    now[0] += recovery.RESEND_INTERVAL
    s.password_change_start(user, EMAIL)
    with pytest.raises(ValueError):
        s.password_change_finish(user, EMAIL, original, NEW)
    now[0] += recovery.TTL
    with pytest.raises(ValueError):
        s.password_change_finish(user, EMAIL, outbox[-1][-1], NEW)
    s.password_change_start(user, EMAIL)
    for _ in range(recovery.MAX_ATTEMPTS):
        with pytest.raises(ValueError):
            s.password_change_finish(user, EMAIL, "00000000", NEW)
    with pytest.raises(ValueError):
        s.password_change_finish(user, EMAIL, outbox[-1][-1], NEW)
    now[0] += recovery.RESEND_INTERVAL
    s.password_change_start(user, EMAIL)
    code = outbox[-1][-1]
    for invalid in (LOGIN, "12345", " " * 6, "X" * 257):
        with pytest.raises(ValueError):
            s.password_change_finish(user, EMAIL, code, invalid)
    assert s.password_change_finish(user, EMAIL, code, NEW)["ok"]


def test_code_replacement_attempts_expiry_and_email_change(account, outbox, monkeypatch):
    s, user = account
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    nums = iter(range(1, 10))
    monkeypatch.setattr(recovery.secrets, "randbelow", lambda _: next(nums))
    s.bind_email_start(user, EMAIL, PASSWORD)
    assert outbox[-1][-1] == "00000001"
    with pytest.raises(ValueError, match="60"):
        s.bind_email_start(user, "changed@example.test", PASSWORD)
    clock[0] += 60
    s.bind_email_start(user, EMAIL, PASSWORD)
    with pytest.raises(ValueError):
        s.bind_email_confirm(user, EMAIL, "00000001")
    s.bind_email_confirm(user, EMAIL, "00000002")
    s.password_reset_start(LOGIN, EMAIL)
    for _ in range(5):
        with pytest.raises(ValueError):
            s.password_reset_finish(LOGIN, EMAIL, "00000000", NEW)
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, EMAIL, outbox[-1][-1], NEW)
    clock[0] += 60
    s.password_reset_start(LOGIN, EMAIL)
    clock[0] += 600
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, EMAIL, outbox[-1][-1], NEW)
    s.password_reset_start(LOGIN, EMAIL)
    previous = outbox[-1][-1]
    bind(account, outbox, "changed@example.test")
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, EMAIL, previous, NEW)
    with pytest.raises(ValueError):
        s.password_reset_finish(LOGIN, "changed@example.test", previous, NEW)


def test_email_unique_after_verification_only_in_same_realm(account, outbox, tmp_path):
    s, owner = account
    r = s.create_user(owner, name="员工", role="employee", username="employee", password=PASSWORD)
    employee = s.auth(s.login("employee", PASSWORD)["token"])
    s.bind_email_start(employee, EMAIL, PASSWORD)
    old_code = outbox[-1][-1]
    bind(account, outbox)
    with pytest.raises(ValueError, match="同类型账号"):
        s.bind_email_confirm(employee, EMAIL.upper(), old_code)
    with pytest.raises(ValueError, match="同类型账号"):
        s.bind_email_start(employee, EMAIL, PASSWORD)
    assert not s.recovery_info(employee)["email_masked"]
    commercial = make_store(tmp_path, "commercial")
    bind(commercial, outbox)
    with s.connect() as c, commercial[0].connect() as other:
        assert (c.execute("SELECT email_tag FROM recovery_emails").fetchone()[0] !=
                other.execute("SELECT email_tag FROM recovery_emails").fetchone()[0])
    assert employee["id"] == r["id"]


def test_password_change_and_employee_lifecycle_invalidate_codes(account, outbox):
    s, admin = account
    raw = s.create_user(admin, name="员工", role="employee")
    user = s.auth(raw["token"])
    assert not s.recovery_info(user)["has_password"]
    with pytest.raises(ValueError, match="先设置"):
        s.bind_email_start(user, EMAIL, PASSWORD)
    s.set_password(user, user["id"], "employee", PASSWORD)
    user = s.auth(s.login("employee", PASSWORD)["token"])
    bind((s, user), outbox)
    s.password_reset_start("employee", EMAIL)
    code = outbox[-1][-1]
    for old in (None, "wrong"):
        with pytest.raises(Forbidden, match="当前密码"):
            s.set_password(user, user["id"], "employee", NEW, current_password=old)
    s.set_password(user, user["id"], "employee", NEW, current_password=PASSWORD)
    with pytest.raises(ValueError):
        s.password_reset_finish("employee", EMAIL, code, PASSWORD)
    s.password_reset_start("employee", EMAIL)
    code = outbox[-1][-1]
    length = len(outbox)
    s.set_account(admin, user["id"], disabled=True)
    assert s.password_reset_start("employee", EMAIL) == {"ok": True}
    assert len(outbox) == length
    s.set_account(admin, user["id"], disabled=False)
    with pytest.raises(ValueError):
        s.password_reset_finish("employee", EMAIL, code, PASSWORD)
    s.set_password(admin, user["id"], "renamed", PASSWORD)
    assert not s.recovery_info(user)["email_masked"]
    bind((s, user), outbox)
    s.password_reset_start("renamed", EMAIL)
    code = outbox[-1][-1]
    s.offboard(admin, user["id"])
    s.archive_employee(admin, user["id"])
    with pytest.raises(ValueError):
        s.password_reset_finish("renamed", EMAIL, code, NEW)
    bind(account, outbox)


def test_concurrent_reset_only_consumes_code_once(account, outbox):
    s, _ = account
    bind(account, outbox)
    s.password_reset_start(LOGIN, EMAIL)
    code = outbox[-1][-1]

    def attempt(new_password):
        try:
            s.password_reset_finish(LOGIN, EMAIL, code, new_password)
            return new_password
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = list(filter(None, pool.map(attempt, [NEW, "other-valid-password"])))
    assert len(winners) == 1
    assert s.login(LOGIN, winners[0])["token"]


def test_migration_is_repeatable_and_keeps_old_password(account, tmp_path, outbox):
    s, user = account
    with s.connect() as c:
        c.executescript("DROP TRIGGER invalidate_recovery; DROP TABLE recovery_challenges; DROP TABLE recovery_emails;")
    migrated = EnterpriseStore(tmp_path / "internal", "internal", b"x" * 32)
    assert migrated.auth(migrated.login(LOGIN, PASSWORD)["token"])["id"] == user["id"]
    assert migrated.recovery_info(user)["email_masked"] == ""
    bind((migrated, user), outbox)
    migrated = EnterpriseStore(tmp_path / "internal", "internal", b"x" * 32)
    assert migrated.recovery_info(user)["email_masked"] == "c***@example.test"


@pytest.mark.parametrize("security,port", [("ssl", 465), ("starttls", 587)])
def test_smtp_transport_tls_before_login(smtp, monkeypatch, security, port):
    monkeypatch.setenv("ANSHE_SMTP_SECURITY", security)
    tls = security == "starttls"
    client = recovery.smtplib.SMTP if tls else recovery.smtplib.SMTP_SSL
    session = client.return_value.__enter__.return_value
    session.send_message.return_value = {}
    settings = recovery.smtp_settings()
    assert settings.port == port and settings.password not in repr(settings)
    recovery.send_recovery_email(settings, EMAIL, "internal", "bind", "01234567")
    calls = [call[0] for call in session.method_calls]
    assert calls == (["starttls", "login", "send_message"] if tls else ["login", "send_message"])
    ctx = (session.starttls if tls else client).call_args.kwargs["context"]
    assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
    message = session.send_message.call_args.args[0]
    assert message["To"] == EMAIL and "01234567" in message.get_content()
    monkeypatch.setenv("ANSHE_SMTP_SECURITY", "plain")
    with pytest.raises(recovery.RecoveryUnavailable):
        recovery.smtp_settings()


def test_send_failure_is_redacted_and_invalidates_code(account, outbox, monkeypatch):
    s, user = account
    bind(account, outbox)
    def fail(settings, recipient, realm, purpose, code):
        outbox.append((recipient, realm, purpose, code))
        raise OSError(f"{recipient} {settings.password} {code}")
    monkeypatch.setattr(recovery, "send_recovery_email", fail)
    assert s.password_reset_start(LOGIN, EMAIL) == {"ok": True}
    with pytest.raises(ValueError, match="验证码无效"):
        s.password_reset_finish(LOGIN, EMAIL, outbox[-1][-1], NEW)
    with pytest.raises(ValueError, match="邮件发送失败") as error:
        s.bind_email_start(user, "different@example.test", PASSWORD)
    assert "example.test" not in str(error.value)
    assert s.recovery_info(user)["email_masked"] == "c***@example.test"
    for invalid in ("", "malformed", "valid@example.test\nBcc: invalid@example.test", "a@b..c"):
        with pytest.raises(ValueError, match="有效的邮箱"):
            s.bind_email_start(user, invalid, PASSWORD)


def test_restore_preserves_email_but_not_unused_codes_or_sessions(account, outbox, tmp_path):
    from safety_report.enterprise_maintenance import backup, restore

    store, user = account
    bind(account, outbox)
    store.password_reset_start(LOGIN, EMAIL)
    code = outbox[-1][-1]
    archive, directory = tmp_path / "archive.aesgcm", tmp_path / "restored"
    backup(store, archive)
    with store.connect() as source:
        assert source.execute("SELECT count(*) FROM sessions").fetchone()[0]
        assert source.execute("SELECT count(*) FROM recovery_challenges").fetchone()[0] == 1
    restore(archive, directory, "internal", b"x" * 32)
    restored = EnterpriseStore(directory, "internal", b"x" * 32)
    with restored.connect() as dest:
        assert dest.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert dest.execute("SELECT count(*) FROM recovery_challenges").fetchone()[0] == 0
    assert restored.recovery_info(user)["email_masked"] == store.recovery_info(user)["email_masked"]
    with pytest.raises(ValueError, match="验证码"):
        restored.password_reset_finish(LOGIN, EMAIL, code, NEW)
