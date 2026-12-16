import json
import threading
import time
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest

from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_server import handler
from safety_report.enterprise_store import EnterpriseStore


def test_commercial_metrics_count_paid_orders_renewals_and_expiration(tmp_path):
    library = EnterpriseStore(tmp_path, "commercial", b"c" * 32)
    admin = library.auth(library.bootstrap()["token"])
    customer = library.create_user(
        admin, name="订阅主账号", role="customer", expires=time.time() + 3600
    )
    user = library.auth(customer["token"])
    library.create_user(
        admin, name="人工开通账号", role="customer", expires=time.time() + 3600
    )
    pending = library.order(user, "basic", "yearly")
    assert library.statistics(admin)["paid_customers"] == 0

    # Metrics are exercised using local notifications. The RSA2 callback has its own tests.
    gateway = SimpleNamespace(verify=lambda _: True)

    def pay(order, trade_no):
        return library.paid_notification(
            gateway,
            {
                "out_trade_no": order["id"],
                "trade_no": trade_no,
                "total_amount": "50.00",
                "trade_status": "TRADE_SUCCESS",
            },
        )

    first = library.order(user, "basic", "monthly")
    assert pay(first, "local-first")["paid"]
    assert pay(first, "local-first")["duplicate"]
    assert library.statistics(admin)["renewal_orders"] == 0
    library.set_account(admin, user["id"], expires=time.time() - 10)
    assert library.statistics(admin)["expired_customers"] == 1
    with pytest.raises(Forbidden):
        library.auth(customer["token"])

    expired_customer = library.auth(customer["token"], allow_expired=True)
    renewal = library.order(expired_customer, "basic", "monthly")
    assert pay(renewal, "local-renewal")["paid"]
    assert library.auth(customer["token"])["id"] == user["id"]
    metrics = library.statistics(admin)
    assert metrics["accounts"] == 3
    assert metrics["customer_accounts"] == 2
    assert metrics["paid_customers"] == 1
    assert metrics["active_customers"] == 1
    assert metrics["expired_customers"] == 0
    assert metrics["paid_orders"] == 2
    assert metrics["renewal_orders"] == 1
    assert metrics["paid_amount_cents"] == 10000

    library.set_account(admin, user["id"], disabled=True)
    assert library.statistics(admin)["active_customers"] == 0
    assert library.statistics(admin)["expired_customers"] == 0
    with library.connect() as connection:
        connection.execute(
            "UPDATE orders SET expires=? WHERE id=?", (time.time() - 10, pending["id"])
        )
    pending_row = next(order for order in library.orders(admin) if order["id"] == pending["id"])
    assert pending_row["payment_deadline_passed"] is True
    assert library.statistics(admin)["paid_orders"] == 2


def test_paid_plan_templates_require_configuration(tmp_path):
    library = EnterpriseStore(tmp_path, "commercial", b"c" * 32)
    admin = library.auth(library.bootstrap()["token"])
    customer_token = library.create_user(
        admin, name="客户", role="customer", expires=time.time() + 3600
    )["token"]
    customer = library.auth(customer_token)
    plans = {row["id"]: row for row in library.plans(admin)}
    assert plans["basic"]["price_cents"] == 5000
    assert plans["professional"]["active"] == 0
    assert plans["enterprise"]["active"] == 0
    assert [row["id"] for row in library.plans(customer)] == ["basic"]
    with pytest.raises(ValueError, match="套餐不存在"):
        library.order(customer, "professional", "monthly")
    org = library.organization(admin, "企业", 3)
    with library.connect() as connection:
        connection.execute(
            "UPDATE users SET parent_id=?,org_id=? WHERE id=?",
            (admin["id"], org["id"], customer["id"]),
        )
    member = library.auth(customer_token)
    with pytest.raises(Forbidden, match="主账号"):
        library.order(member, "basic", "monthly")


def test_audit_usage_counts_key_calls_and_keeps_domains_separate(tmp_path):
    commercial = EnterpriseStore(tmp_path / "commercial", "commercial", b"c" * 32)
    internal = EnterpriseStore(tmp_path / "internal", "internal", b"i" * 32)
    login = commercial.bootstrap()
    admin = commercial.auth(login["token"])
    internal_admin = internal.auth(internal.bootstrap()["token"])
    key = commercial.create_api_key(admin, "运行统计测试", ["search"], time.time() + 3600)
    commercial.audit(admin["id"], "request", "/api/search")
    commercial.audit(admin["id"], "qa_retrieve")
    commercial.audit(admin["id"], "download")

    with ThreadingHTTPServer(("127.0.0.1", 0), handler(commercial)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            for path, token in [('/api/me', key["token"]), ('/api/statistics', login["token"])]:
                request = Request(base + path, headers={"Authorization": f"Bearer {token}"})
                with urlopen(request, timeout=5) as response:
                    payload = json.load(response)
        finally:
            server.shutdown()
            thread.join(timeout=5)

    assert payload["requests"] == 3
    assert payload["api_requests"] == 1
    assert payload["questions"] == 1
    assert payload["downloads"] == 1
    assert any(row["action"] == "api_request" and row["target"] == "/api/me"
               for row in commercial.audit_export(admin)["rows"])
    internal_metrics = internal.statistics(internal_admin)
    assert internal_metrics["requests"] == 0
    assert internal_metrics["api_requests"] == 0
    assert internal_metrics["questions"] == 0
    assert internal_metrics["downloads"] == 0


def test_free_customer_can_search_public_approved_materials_and_keep_work_after_lapse(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSHE_CUSTOMER_REGISTRATION", "1")
    store = EnterpriseStore(tmp_path / "commercial", "commercial", b"c" * 32)
    admin = store.auth(store.bootstrap()["token"])
    credentials = dict(username="演示客户", password="TestAccountOnly_2026")
    store.register_customer(credentials)
    token = store.login(**credentials)["token"]
    user = store.auth(token)
    assert store.free_customer(user) and store.workspace_access(user)
    raw = b"test document"
    url = "https://www.mem.gov.cn/test"
    did = store.ingest(
        admin, "法规.txt", raw, [{"text": "测试检索材料", "locator": "page[1]"}],
        classification="public_regulation",
        metadata={"source_url": url, "source_attestation": store.public_attestation(raw, url),
                  "validity_status": "current"},
    )["id"]
    assert not store.catalog(user)
    store.approve(admin, did)
    doc = store.catalog(user)[0]
    assert doc["id"] == did and doc["permission"] == "preview"
    assert doc["download_requires_subscription"]
    result = store.search(user, "测试检索", semantic=False)["results"]
    assert result and "text" not in result[0]
    assert store.search(user, "测试检索", semantic=False, reusable=True, report=True)["results"][0]["text"]
    assert not store.search(user, "测试检索", semantic=False, reusable=True)["results"]
    with pytest.raises(Forbidden):
        store.revision(user, did, download=True)
    with pytest.raises(Forbidden):
        store.search(user, "测试检索", qa=True, semantic=False)
    store.grant(admin, did, user["id"], "deny")
    assert not store.catalog(user)
    with pytest.raises(Forbidden):
        store.search(user, "内部", filters={"classification": "internal"})
    order = store.order(user, "basic", "monthly")
    store.paid_notification(SimpleNamespace(verify=lambda _: True), {
        "out_trade_no": order["id"], "trade_no": "test-only", "total_amount": "50.00",
        "trade_status": "TRADE_SUCCESS",
    })
    assert not store.free_customer(store.auth(token))
    expired = time.time() - 60
    with store.connect() as c:
        c.execute("UPDATE users SET expires=? WHERE id=?", (expired, user["id"]))
        c.execute("UPDATE subscriptions SET expires=? WHERE user_id=?", (expired, user["id"]))
    assert store.free_customer(store.auth(token))
    assert not store.entitlement(store.auth(token), operation="ask")
    store.set_account(admin, user["id"], disabled=True)
    with pytest.raises(Forbidden):
        store.auth(token, allow_expired=True)
