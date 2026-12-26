"""Category lifecycle and realm-local audit counters, using isolated SQLite stores."""
import time

import pytest

from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_store import EnterpriseStore


def make_store(path, realm="internal"):
    store = EnterpriseStore(path, realm, b"c" * 32)
    return store, store.auth(store.bootstrap()["token"])


def test_category_tree_moves_preserve_membership_and_reject_invalid_changes(tmp_path):
    store, admin = make_store(tmp_path)
    a = store.save_category(admin, "工贸")["id"]
    b = store.save_category(admin, "设备", a)["id"]
    c = store.save_category(admin, "检查", b)["id"]
    with pytest.raises(ValueError, match="循环"):
        store.save_category(admin, "工贸", c, a)
    with pytest.raises(ValueError, match="上级分类不存在"):
        store.save_category(admin, "法规", "missing")
    with pytest.raises(ValueError, match="同名"):
        store.save_category(admin, " 设备 ", a)
    with pytest.raises(ValueError, match="子分类"):
        store.delete_category(admin, a)
    assert store.save_category(admin, "设备管理", category_id=b)["id"] == b
    assert {"name": "设备管理", "id": b, "parent_id": a} in store.categories(admin)
    store.save_category(admin, "设备管理", "", b)
    assert store.delete_category(admin, a) == {"id": a, "ok": True}
    with pytest.raises(ValueError, match="不存在"):
        store.save_category(admin, "工贸", "", a)
    doc = store.ingest(admin, "测试.txt", b"doc", [{"text": "doc"}])["id"]
    store.change_documents(admin, [doc], "category", c)
    store.save_category(admin, "检查台账", "", c)
    with pytest.raises(ValueError, match="文件"):
        store.delete_category(admin, c)
    store.change_documents(admin, [doc], "delete")
    with pytest.raises(ValueError, match="回收站"):
        store.delete_category(admin, c)
    store.change_documents(admin, [doc], "restore")
    store.change_documents(admin, [doc], "category", b)
    assert store.delete_category(admin, c)["ok"]
    assert any(row["target"] == c and row["action"] == "category_delete"
               for row in store.audit_export(admin)["rows"])


def test_category_restricts_plan_order_and_subscription_references(tmp_path):
    store, admin = make_store(tmp_path, "commercial")
    uid = store.create_user(admin, name="订阅用户", role="customer", expires=time.time() + 3600)
    customer = store.auth(uid["token"])
    cid = store.save_category(admin, "标准")["id"]
    plan = dict(id="safety", name="标准版", price_cents=5000)
    store.save_plan(admin, {**plan, "entitlements": {"categories": [cid]}})
    with pytest.raises(ValueError, match="套餐"):
        store.delete_category(admin, cid)
    order = store.order(customer, "safety", "monthly")
    store.save_plan(admin, plan)
    with pytest.raises(ValueError, match="订单"):
        store.delete_category(admin, cid)
    store.settle(order["id"], "local-trade", 5000, "alipay")
    with pytest.raises(ValueError, match="有效订阅"):
        store.delete_category(admin, cid)
    with store.connect() as c:
        c.execute("UPDATE subscriptions SET expires=1")
    assert store.delete_category(admin, cid)["ok"]
    with pytest.raises(ValueError, match="不存在的分类"):
        store.save_plan(admin, {**plan, "entitlements": {"categories": [cid]}})


def test_statistics_split_requests_retrievals_and_answer_events(tmp_path, monkeypatch):
    store, admin = make_store(tmp_path)
    staff = store.auth(store.create_user(admin, name="测试员工", role="employee")["token"])
    cid = store.save_category(admin, "档案")["id"]
    with pytest.raises(Forbidden):
        store.save_category(staff, "新名称", category_id=cid)
    with pytest.raises(Forbidden):
        store.delete_category(staff, cid)
    with pytest.raises(Forbidden):
        store.statistics(staff)
    day = int(time.time() // 86400) * 86400 + 16 * 3600  # midnight in Beijing
    monkeypatch.setattr(time, "time", lambda: day - 1)
    store.audit(admin["id"], "request", "/api/search")
    store.audit(admin["id"], "qa_answer", "legacy")
    monkeypatch.setattr(time, "time", lambda: day)
    store.audit(staff["id"], "api_request", "/api/ask")
    store.audit(staff["id"], "request", "/api/compose")
    store.audit("anonymous", "rate_limit", "/api/ask", "denied")
    for _ in range(3):
        store.audit(staff["id"], "qa_retrieve")
    for action in ("answer_text", "answer_missing"):
        store.audit(staff["id"], "qa_answer")
        store.audit(staff["id"], action)
    store.audit(staff["id"], "qa_answer", outcome="blocked")
    metrics = store.statistics(admin)
    expected = dict(requests=3, api_requests=1, questions=3, search_requests=1,
                    ask_requests=1, compose_requests=1, active_accounts=2, active_today=1,
                    answers=3, text_answers=1, missing_answers=1, blocked_answers=1, denied=1)
    assert expected.items() <= metrics.items()
