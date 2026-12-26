"""Functional smoke test using a real government PDF and disposable, separate databases.

Run with the enterprise environment. Never opens the site's account databases or payment system.
Only public regulation material is used. Network reads are restricted to the official PDF.
"""
import os
import sys
import json
import time
import secrets
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from safety_report.enterprise_store import EnterpriseStore
from safety_report.enterprise_regulations import SHANDONG_PDF, fetch_official, extract_document
from safety_report.enterprise_media import capabilities, preview, watermark


def check(value, label):
    if not value:
        raise RuntimeError("验证未通过 " + label)


def verify(tmp):
    report = {"adapters": capabilities()}
    snapshot = fetch_official(SHANDONG_PDF)
    text, chunks = extract_document(snapshot)
    original = tmp / "sample.pdf"
    original.write_bytes(snapshot["raw"])
    frame, count = preview(original, 2)
    check(watermark(frame, "验收 · 账号与时间") and count >= 2, "PDF 预览")
    report.update(pdf_pages=count, blocks=len(chunks))
    store = EnterpriseStore(tmp / "staff", "internal", secrets.token_bytes(32))
    admin = store.auth(store.bootstrap()["token"])
    manager = store.auth(store.create_user(admin, name="验收部门", role="department_admin", department="验收")["token"])
    staff = store.auth(store.create_user(manager, name="验收员工", role="employee", department="验收")["token"])
    root = store.save_category(admin, "验收")["id"]
    cat = store.save_category(admin, "应急管理", root)["id"]
    did = store.ingest(manager, original.name, original.read_bytes(), chunks, "验收")["id"]
    # Two differently sized extracts of real text exercise file history without inventing regulations.
    part = store.ingest(manager, "节选.txt", chunks[0]["text"].encode(), chunks[:1], "验收")["id"]
    store.ingest(manager, "节选.txt", text.encode(), chunks, "验收", did=part)
    check(any(row["kind"] != "equal" for row in store.compare(manager, part, 1, 2)["changes"]), "版本差异")
    store.rollback(manager, part, 1)
    history = store.history(manager, part)
    check(len(history) == 3 and history[0]["sha256"] == history[2]["sha256"], "版本恢复")
    report["revision_history"] = len(history)
    ids = [did, part]
    store.change_documents(manager, ids, "category", cat)
    store.change_documents(manager, ids, "approve")
    for mode in ("preview", "qa", "deny", "download"):
        store.batch_grants(manager, ids, [staff["id"]], mode)
        check(all(store.mode(staff, store.document(i)) == mode for i in ids), "文件授权")
    hits = store.search(staff, "生产安全事故", semantic=False,
                        filters={"match": "phrase", "extension": "pdf", "category_id": root})
    check(hits["results"] and all(o["document_id"] == did for o in hits["results"]), "分类及格式检索")
    report.update(roles=3, permission_modes=4, filtered_hits=len(hits["results"]))
    store.notice(admin, "验证通知", "仅限临时库", "employee")
    check(store.notices(staff), "公告")
    mid = store.message(staff, "验收反馈")["id"]
    store.reply_message(admin, mid, "已收到")
    check(store.messages(staff)[0]["reply"] == "已收到", "反馈")
    store.change_documents(manager, ids, "retire")
    store.offboard(admin, staff["id"])
    report["audit_bytes"] = len(store.audit_export(admin, csv_format=True, all_rows=True))
    check(store.verify_audit(admin)["valid"], "审计记录")
    stats = store.statistics(admin)
    check(stats["documents"] == 2 and stats["accounts"] == 3, "管理统计")
    report["management"] = "ok"
    # An independent test instance. Never create a subscription, transfer or order in the live site.
    sales = EnterpriseStore(tmp / "sales", "commercial", secrets.token_bytes(32))
    owner = sales.auth(sales.bootstrap()["token"])
    buyer = sales.auth(sales.create_user(owner, name="验收订阅", role="customer", expires=time.time()+3600)["token"])
    check(len(sales.plans(owner)) == 3, "套餐管理")
    feed = sales.save_feed(owner, "山东省生产安全事故应急办法", SHANDONG_PDF)["id"]
    doc = sales.poll_feed(owner, feed)["new"][0]
    sales.approve(owner, doc)
    guide = sales.reading_guide(buyer, doc)
    check(guide["source_url"] == SHANDONG_PDF and guide["mandatory_clauses"], "法规解读")
    report["guide_clauses"] = len(guide["mandatory_clauses"])
    for period in ("monthly", "yearly"):
        order = sales.order(buyer, "basic", period)
        sales.cancel_order(buyer, order["id"])
        check(sales.get_order(buyer, order["id"])["status"] == "voided", "取消订单")
    report["commercial"] = "ok"
    return report


if __name__ == "__main__":
    os.environ.pop("ANSHE_OFFICIAL_DAILY", None)
    with tempfile.TemporaryDirectory(prefix="anshe-check-") as temp:
        print(json.dumps(verify(Path(temp)), ensure_ascii=False))
