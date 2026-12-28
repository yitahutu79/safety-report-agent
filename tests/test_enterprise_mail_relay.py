"""Exercise the transport with synthetic messages only."""
import os
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from safety_report import enterprise_mail_relay as relay
from safety_report import enterprise_recovery as recovery


@pytest.fixture
def delivery(monkeypatch):
    sent = []
    monkeypatch.setattr(recovery, "send_recovery_email", lambda *args: sent.append(args))
    return relay.SubscriptionDelivery(lambda: "mock-transport"), sent


def test_local_library_process_settings(delivery, monkeypatch):
    provider, sent = delivery
    owner = SimpleNamespace(realm="internal")
    customer = SimpleNamespace(realm="commercial", shared_sender=relay.SharedSender(provider))
    platform = SimpleNamespace(stores={"commercial": customer}, mail_relay=None, runtime_mode="local")
    env = {"ANSHE_MAIL_SOCKET": "must-not-use"}
    relay.library_environment(platform, "internal", env)
    assert env == {"ANSHE_MAIL_PUBLISH": "1"}
    monkeypatch.setenv("ANSHE_MAIL_PUBLISH", "1")
    relay.configure_library(owner)
    assert owner.publishes_shared
    relay.library_environment(platform, "commercial", env)
    try:
        assert set(env) == {"ANSHE_MAIL_TOKEN", "ANSHE_MAIL_PORT"}
        monkeypatch.delenv("ANSHE_MAIL_SOCKET", raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        child = SimpleNamespace(realm="commercial")
        relay.configure_library(child)
        sender = child.shared_sender.check()
        assert not sent
        sender.deliver("member@example.org", "change", "12345678")
        assert sent == [("mock-transport", "member@example.org", "commercial", "change", "12345678")]
        for purpose, code in (("other", "12345678"), ("change", "x")):
            with pytest.raises(recovery.RecoveryUnavailable):
                sender.deliver("member@example.org", purpose, code)
        assert len(sent) == 1
    finally:
        platform.mail_relay.close()
    with pytest.raises(recovery.RecoveryUnavailable):
        sender.check()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or os.name == "nt", reason="Unix only")
def test_unix_delivery_channel(delivery, monkeypatch):
    provider, sent = delivery
    if not sys.platform.startswith("linux"):
        monkeypatch.setattr(relay, "_peer_uid", lambda conn: os.getuid())
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "notify.sock"
        server = relay.Relay(provider, path, os.getuid())
        try:
            monkeypatch.setenv("ANSHE_MAIL_SOCKET", str(path))
            customer = SimpleNamespace(realm="commercial")
            relay.configure_library(customer)
            sender = customer.shared_sender.check()
            assert not sent
            assert path.stat().st_mode & 0o777 == 0o660
            sender.deliver("member@example.org", "reset", "00000001")
            assert sent == [("mock-transport", "member@example.org", "commercial", "reset", "00000001")]
            server.server.allowed_uid = -1
            with pytest.raises(recovery.RecoveryUnavailable):
                sender.check()
        finally:
            server.close()
        assert not path.exists()
        with pytest.raises(recovery.RecoveryUnavailable):
            sender.check()


def test_only_predefined_subscription_messages_allowed(delivery):
    submit, sent = delivery
    message = {"operation": "send", "purpose": "bind", "recipient": "new@example.org", "code": "00000001"}
    for key in ("realm", "from", "subject", "body", "bcc"):
        with pytest.raises(ValueError):
            submit({**message, key: "not accepted"})
    assert not sent
    for _ in range(30):
        submit(message)
    with pytest.raises(recovery.RecoveryUnavailable):
        submit(message)
    assert len(sent) == 30
    assert submit({"operation": "status"}) is None
