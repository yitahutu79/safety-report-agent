"""Technical fixtures; these are not claimed as real business acceptance samples."""

import base64, hashlib, json, secrets, threading, time, urllib.request, urllib.error
from contextlib import contextmanager
from pathlib import Path
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from safety_report.enterprise_store import EnterpriseStore, Forbidden
from safety_report.enterprise_server import handler
from safety_report.enterprise_billing import AlipayGateway
from safety_report.enterprise_regulations import interpretation, official_url
from http.server import ThreadingHTTPServer


@pytest.fixture
def store(tmp_path):
    s = EnterpriseStore(tmp_path / "realm", "internal", b"i" * 32)
    r = s.bootstrap()
    a = s.auth(r["token"])
    return s, a, r["token"]


def put(s, a, text="需执行通风检查", **kwargs):
    d = s.ingest(
        a,
        "技术测试.txt",
        text.encode(),
        [{"text": text, "locator": "paragraph[1]"}],
        **kwargs,
    )
    s.approve(a, d["id"])
    return d["id"]


@contextmanager
def endpoint(s, **kwargs):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(s, **kwargs))
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    def request(path, token="", data=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}" + path,
            data=json.dumps(data).encode() if data is not None else None,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return (
                json.loads(raw)
                if r.headers["Content-Type"].startswith("application/json")
                else raw
            )

    try:
        yield request
    finally:
        server.shutdown()
        server.server_close()
        t.join()


def test_regulation_search_http_defaults_to_local_and_handles_partial_results(store, monkeypatch):
    from safety_report import enterprise_regulation_search

    s, admin, token = store
    query = "工贸企业重大事故隐患判定标准"
    called = []

    def online(term):
        called.append(term)
        return [], [], ["搜索服务暂不可用"]

    monkeypatch.setattr(enterprise_regulation_search, "_online", online)
    with endpoint(s) as request:
        path = "/api/regulation-search"
        result = request(path, token, {"query": query})
        assert not called and not result["online"] and result["results"]
        assert not s.feeds(admin)
        result = request(path, token, {"query": query, "online": True})
        assert called == [query] and result["online"] and result["search_links"]
        assert result["warnings"] == ["搜索服务暂不可用"] and result["results"]
        assert not s.feeds(admin)


def test_password_login_reset_logout_and_disabled(store):
    s, a, key = store
    s.set_password(a, a["id"], "manager", "SecurePassword_123")
    assert b"SecurePassword" not in s.db.read_bytes()
    with pytest.raises(Forbidden):
        s.login("manager", "bad")
    result = s.login("manager", "SecurePassword_123")
    assert s.auth(result["token"])["id"] == a["id"]
    s.logout(a, result["token"])
    with pytest.raises(Forbidden):
        s.auth(result["token"])
    result = s.login("manager", "SecurePassword_123")
    s.set_password(a, a["id"], "manager", "AnotherPassword_123", current_password="SecurePassword_123")
    with pytest.raises(Forbidden):
        s.auth(result["token"])


def test_api_scope_limits_and_revocation(store):
    s, a, key = store
    did = put(s, a)
    r = s.create_api_key(a, "technical test", ["documents"], time.time() + 100)
    with endpoint(s) as request:
        assert request("/api/documents", r["token"])
        for path in [
            "/api/download?id=" + did,
            "/api/users",
            "/api/audit",
            "/api/preview?id=" + did,
        ]:
            with pytest.raises(urllib.error.HTTPError) as exc:
                request(path, r["token"])
            assert exc.value.code == 403
    s.revoke_api_key(a, r["id"])
    with pytest.raises(Forbidden):
        s.auth(r["token"])


def test_batch_atomic_acl_and_retire_delete_restore(store):
    s, a, _ = store
    d1 = put(s, a, department="A")
    d2 = put(s, a, department="B")
    manager = s.auth(
        s.create_user(a, name="主管", role="department_admin", department="A")["token"]
    )
    user = s.auth(
        s.create_user(a, name="员工", role="employee", department="A")["token"]
    )
    with pytest.raises(Forbidden):
        s.batch_grants(manager, [d1, d2], [user["id"]], "download")
    assert not s.catalog(user)
    s.batch_grants(manager, [d1], [user["id"]], "preview")
    assert len(s.catalog(user)) == 1
    s.change_documents(a, [d1], "delete")
    assert not s.search(user, "检查", semantic=False)["results"]
    assert not s.catalog(user)
    assert s.trash(a)
    s.change_documents(a, [d1], "restore")
    assert s.document(d1)["status"] == "draft"
    assert not s.search(user, "检查", semantic=False)["results"]
    s.approve(a, d1)
    assert s.search(user, "检查", semantic=False)["results"]


def test_department_user_controls_no_escalation(store):
    s, a, _ = store
    m = s.auth(
        s.create_user(a, name="主管", role="department_admin", department="A")["token"]
    )
    r = s.create_user(m, name="员工", role="employee", department="A")
    s.set_password(m, r["id"], "employee-a", "PasswordForTest12")
    with pytest.raises(Forbidden):
        s.create_user(m, name="攻击角色", role="superadmin", department="A")
    with pytest.raises(Forbidden):
        s.set_password(m, a["id"], "admin", "PasswordForTest12")
    s.set_account(m, r["id"], disabled=True)
    with pytest.raises(Forbidden):
        s.auth(r["token"])


def test_category_cycle_filter_and_compare(store):
    s, a, _ = store
    d = put(s, a)
    p = s.save_category(a, "法规")
    child = s.save_category(a, "工贸", p["id"])
    with pytest.raises(ValueError):
        s.save_category(a, "法规", child["id"], p["id"])
    s.change_documents(a, [d], "category", child["id"])
    assert s.filtered_catalog(a, {"category_id": child["id"]})
    s.ingest(a, "技术测试.txt", b"new", [{"text": "新内容"}], did=d)
    diff = s.compare(a, d, 1, 2)
    assert any(x["kind"] != "equal" for x in diff["changes"])


def test_audit_formula_safe_and_messages_private(store):
    s, a, _ = store
    s.audit(a["id"], "=cmd", "+test")
    data = s.audit_export(a, csv_format=True).decode("utf-8-sig")
    assert "'=cmd" in data
    u = s.auth(s.create_user(a, name="员工", role="employee")["token"])
    v = s.auth(s.create_user(a, name="另一员工", role="employee")["token"])
    mid = s.message(u, "仅本人和管理员可见")["id"]
    assert not s.messages(v)
    s.reply_message(a, mid, "已收到")
    assert s.messages(u)[0]["reply"] == "已收到"
    with pytest.raises(Forbidden):
        s.audit_export(u)


def gateway(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = tmp_path / "private.pem"
    pub = tmp_path / "public.pem"
    priv.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    pub.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return AlipayGateway(
        "test-app", priv, pub, "test-seller", "https://test.invalid/api/payment/notify"
    ), key


def signed(key, order, **changes):
    params = {
        "app_id": "test-app",
        "seller_id": "test-seller",
        "sign_type": "RSA2",
        "out_trade_no": order["id"],
        "trade_no": "test-trade-1",
        "total_amount": f"{order['amount_cents'] / 100:.2f}",
        "trade_status": "TRADE_SUCCESS",
        **changes,
    }
    content = "&".join(
        f"{k}={v}" for k, v in sorted(params.items()) if k != "sign_type" and v != ""
    )
    params["sign"] = base64.b64encode(
        key.sign(content.encode(), padding.PKCS1v15(), hashes.SHA256())
    ).decode()
    return params


def commercial(tmp_path):
    s = EnterpriseStore(tmp_path / "commercial", "commercial", b"c" * 32)
    r = s.bootstrap()
    a = s.auth(r["token"])
    customer = s.create_user(
        a, name="客户", role="customer", expires=time.time() + 100, plan="pending"
    )
    return s, a, customer


def test_signed_payment_amount_idempotency_renewal_and_checkout(tmp_path):
    s, a, r = commercial(tmp_path)
    u = s.auth(r["token"])
    order = s.order(u, "basic", "monthly")
    g, key = gateway(tmp_path)
    assert not s.entitlement(u, operation="ask")
    with pytest.raises(Forbidden):
        s.paid_notification(g, signed(key, order, total_amount="0.01"))
    params = signed(key, order)
    tampered = dict(params, total_amount="999")
    with pytest.raises(Forbidden):
        s.paid_notification(g, tampered)
    s.paid_notification(g, params)
    expiry = s.subscription(u)["expires"]
    s.paid_notification(g, params)
    assert s.subscription(u)["expires"] == expiry
    assert s.entitlement(s.auth(r["token"]), operation="ask")
    assert "openapi.alipaydev.com" in g.checkout(order)
    s.set_account(a, u["id"], disabled=True)
    s.paid_notification(g, params)
    with pytest.raises(Forbidden):
        s.auth(r["token"])


def test_expired_customer_can_login_and_renew_but_not_read(tmp_path):
    s, a, r = commercial(tmp_path)
    u = s.auth(r["token"])
    s.set_password(a, u["id"], "customer", "CustomerPassword12")
    s.set_account(a, u["id"], expires=time.time() - 10)
    result = s.login("customer", "CustomerPassword12")
    with pytest.raises(Forbidden):
        s.auth(result["token"])
    with endpoint(s) as request:
        assert request("/api/plans", result["token"])
        assert request("/api/status", result["token"])
        assert request(
            "/api/orders", result["token"], {"plan_id": "basic", "period": "monthly"}
        )
        with pytest.raises(urllib.error.HTTPError):
            request("/api/documents", result["token"])


def test_enterprise_child_seat_and_parent_revoke(tmp_path):
    s, a, r = commercial(tmp_path)
    u = s.auth(r["token"])
    g, key = gateway(tmp_path)
    s.save_plan(
        a,
        {
            "id": "enterprise",
            "name": "企业",
            "price_cents": 20000,
            "entitlements": {"seats": 2, "daily_questions": 50, "daily_downloads": 20},
        },
    )
    o = s.order(u, "enterprise", "yearly")
    s.paid_notification(g, signed(key, o))
    u = s.auth(r["token"])
    org = s.organization(u, "企业", 999)
    child = s.add_org_member(u, org["id"], "子账号", time.time() + 86400)
    assert s.subscription(s.auth(child["token"]))["plan_id"] == "enterprise"
    s.add_org_member(u, org["id"], "另一个", time.time() + 86400)
    with pytest.raises(ValueError):
        s.add_org_member(u, org["id"], "超额", time.time() + 86400)
    s.set_account(a, u["id"], disabled=True)
    with pytest.raises(Forbidden):
        s.auth(child["token"])


@pytest.fixture
def subscription_clock(tmp_path, monkeypatch):
    start = time.time()
    clock = [start]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    s, admin, customer = commercial(tmp_path)
    provider, key = gateway(tmp_path)
    s.save_plan(admin, dict(
        id="enterprise", name="企业", price_cents=20000,
        entitlements=dict(seats=2, daily_questions=50, daily_downloads=20),
    ))

    def pay(order):
        return s.paid_notification(provider, signed(key, order, trade_no="local-" + order["id"]))

    def day(n):
        return start + n * 86400

    return s, admin, customer["token"], pay, day, clock


def test_member_deadline_is_capped_dynamically_and_expired_seats_are_reusable(subscription_clock):
    s, admin, token, pay, day, clock = subscription_clock
    pay(s.order(s.auth(token), "enterprise", "monthly"))
    owner = s.auth(token)
    oid = s.organization(owner, "测试", 2)["id"]
    long = s.add_org_member(owner, oid, "长期", day(90))
    short = s.add_org_member(owner, oid, "短期", day(10))
    assert s.auth(long["token"])["expires"] == day(30)
    clock[0] = day(5)
    renew = s.order(owner, "enterprise", "monthly")
    assert pay(renew)["paid"] and pay(renew)["duplicate"]
    assert s.auth(long["token"])["expires"] == day(60)
    assert s.auth(short["token"])["expires"] == day(10)
    clock[0] = day(31)
    assert s.entitlement(s.auth(long["token"]), operation="ask")
    with pytest.raises(Forbidden):
        s.auth(short["token"])
    replacement = s.add_org_member(s.auth(token), oid, "新成员", day(50))
    with pytest.raises(ValueError, match="席位已满"):
        s.set_account(admin, short["id"], expires=day(40))
    s.set_account(admin, replacement["id"], disabled=True)
    s.set_account(admin, short["id"], expires=day(40))
    with pytest.raises(ValueError, match="席位已满"):
        s.set_account(admin, replacement["id"], disabled=False)
    # Renewal does not change the explicit cap, including historical stored dates.
    pay(s.order(s.auth(token), "enterprise", "yearly"))
    assert s.auth(long["token"])["expires"] == day(90)
    clock[0] = day(90)
    with pytest.raises(Forbidden):
        s.auth(long["token"])


def test_member_expiry_at_old_subscription_end_is_not_extended(subscription_clock):
    s, admin, token, pay, day, clock = subscription_clock
    pay(s.order(s.auth(token), "enterprise", "monthly"))
    owner = s.auth(token)
    oid = s.organization(owner, "测试", 2)["id"]
    legacy = s.add_org_member(owner, oid, "原成员", day(30))
    member = s.add_org_member(admin, oid, "管理员添加", day(60))
    assert s.auth(member["token"])["parent_id"] == owner["id"]
    clock[0] = day(30)
    with pytest.raises(Forbidden):
        s.auth(member["token"])
    pay(s.order(s.auth(token), "enterprise", "monthly"))
    with pytest.raises(Forbidden):
        s.auth(legacy["token"])
    assert s.auth(member["token"])["expires"] == day(60)


def test_plan_switch_blocked_during_subscription_and_rechecked_at_payment(subscription_clock):
    s, _, token, pay, day, clock = subscription_clock
    owner = s.auth(token)
    stale = s.order(owner, "basic", "monthly")
    initial = s.order(owner, "enterprise", "monthly")
    assert pay(initial)["paid"]
    owner = s.auth(token)
    with pytest.raises(ValueError, match="续订原套餐"):
        s.order(owner, "basic", "yearly")
    with pytest.raises(ValueError, match="续订原套餐"):
        s.bind_checkout(owner, stale["id"], "manual_wechat")
    assert s.get_order(owner, stale["id"])["channel"] == ""
    with pytest.raises(ValueError, match="续订原套餐"):
        pay(stale)
    assert s.get_order(owner, stale["id"])["status"] == "pending"
    assert s.subscription(owner)["expires"] == day(30)
    clock[0] = day(31)
    assert pay(s.order(s.auth(token), "basic", "monthly"))["paid"]
    assert pay(initial)["duplicate"]
    assert s.subscription(owner)["plan_id"] == "basic"
    assert s.subscription(owner)["expires"] == day(61)


def test_smaller_plan_requires_enough_seats_for_existing_members(subscription_clock):
    s, admin, token, pay, day, clock = subscription_clock
    pay(s.order(s.auth(token), "enterprise", "monthly"))
    owner = s.auth(token)
    oid = s.organization(owner, "测试", 2)["id"]
    first = s.add_org_member(owner, oid, "成员甲", day(60))
    second = s.add_org_member(owner, oid, "成员乙", day(60))
    clock[0] = day(30)
    with pytest.raises(ValueError, match="席位"):
        s.order(s.auth(token), "basic", "monthly")
    s.set_account(admin, second["id"], disabled=True)
    assert pay(s.order(s.auth(token), "basic", "monthly"))["paid"]
    assert s.auth(first["token"])["plan"] == "basic"
    with pytest.raises(ValueError, match="席位已满"):
        s.set_account(admin, second["id"], disabled=False)


def test_conservative_status_and_mandatory_extract():
    a = interpretation(
        "本规定替代已废止的旧文件。\n企业应当建立通风制度。\n禁止擅自进入有限空间。"
    )
    assert (
        a["validity_status"] == "unknown"
        and len(a["mandatory_clauses"]) == 2
        and a["emergency_matches"]
    )
    assert interpretation("效力状态：已废止")["validity_status"] == "repealed"
    for url in [
        "http://www.mem.gov.cn",
        "https://mem.gov.cn.evil.test",
        "https://user@www.mem.gov.cn",
        "https://www.mem.gov.cn:8443",
    ]:
        with pytest.raises(ValueError):
            official_url(url)


def test_official_snapshots_versions_no_duplicate_and_no_silent_approval(store):
    s, a, _ = store
    f = s.save_feed(a, "测试条文", "https://www.mem.gov.cn/technical-test")
    version = [1]

    def fetcher(url):
        raw = (
            "<html><body><article><h1>技术测试条文</h1><p>效力状态：现行有效</p><p>企业必须执行安全检查，检查要求按规定落实，编号 "
            + str(version[0])
            + "。</p></article></body></html>"
        ).encode()
        return {
            "url": url,
            "raw": raw,
            "at": time.time(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content_type": "text/html",
        }

    r = s.poll_feed(a, f["id"], fetcher)
    assert len(r["new"]) == 1
    did = r["new"][0]
    assert s.document(did)["status"] == "draft"
    r = s.poll_feed(a, f["id"], fetcher)
    assert not r["updated"]
    assert len(s.history(a, did)) == 1
    version[0] = 2
    r = s.poll_feed(a, f["id"], fetcher)
    assert r["updated"] == [did]
    assert len(s.history(a, did)) == 2
    snapshots = s.snapshots(a, f["id"])
    assert len(snapshots) == 3
    assert s.snapshot(a, snapshots[0]["id"])["interpretation"]["mandatory_clauses"]


def test_repealed_regulation_not_retrieved(store):
    s, a, _ = store
    put(
        s,
        a,
        "废止技术标准",
        classification="public_regulation",
        metadata={"validity_status": "repealed"},
    )
    assert not s.search(a, "技术", semantic=False)["results"]


def test_preview_only_never_receives_original_download(store):
    s, a, key = store
    from PIL import Image
    import io

    im = Image.new("RGB", (800, 600), "white")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    raw = buf.getvalue()
    d = s.ingest(a, "技术测试.png", raw, [{"text": "截图测试"}])
    s.approve(a, d["id"])
    r = s.create_user(a, name="预览员工", role="employee")
    u = s.auth(r["token"])
    s.grant(a, d["id"], u["id"], "preview")
    with endpoint(s) as request:
        result = request("/api/page?id=" + d["id"], r["token"])
        assert result.startswith(b"\xff\xd8") and result != raw
        with pytest.raises(urllib.error.HTTPError):
            request("/api/download?id=" + d["id"], r["token"])
        s.grant(a, d["id"], u["id"], "qa")
        with pytest.raises(urllib.error.HTTPError):
            request("/api/page?id=" + d["id"], r["token"])


def test_office_layout_reused_but_access_and_watermark_are_per_request(store, monkeypatch):
    import io
    from PIL import Image
    from safety_report import enterprise_media as media

    s, admin, token = store
    conversions = []
    labels = []
    stamp = media.watermark

    def convert(source, folder):
        conversions.append(source.read_bytes())
        target = folder / "result.pdf"
        paper = Image.new("RGB", (420, 600), "white")
        paper.save(target, "PDF", save_all=True, append_images=[paper])
        return target

    def record(image, label):
        labels.append(label)
        return stamp(image, label)

    monkeypatch.setattr(media, "convert_office", convert)
    monkeypatch.setattr(media, "watermark", record)
    doc = s.ingest(admin, "技术测试.docx", b"v1", [{"text": "v1"}])
    did = doc["id"]
    s.approve(admin, did)
    user = s.create_user(admin, name="预览员工", role="employee")
    s.grant(admin, did, user["id"], "preview")
    url = "/api/page?id=" + did
    with endpoint(s) as request:
        first = request(url, token)
        request(url + "&page=2", token)
        other = request(url, user["token"])
        assert conversions == [b"v1"]
        assert labels[0] != labels[-1] and user["id"][:8] in labels[-1]
        assert other != first and Image.open(io.BytesIO(other)).format == "JPEG"
        cache, = (s.root / "preview-cache").glob("*.aesgcm")
        assert b"%PDF" not in cache.read_bytes()
        s.grant(admin, did, user["id"], "deny")
        with pytest.raises(urllib.error.HTTPError) as error:
            request(url, user["token"])
        assert error.value.code == 403
        cache.write_bytes(b"bad cache")
        request(url, token)
        s.ingest(admin, "技术测试.docx", b"v2", [{"text": "v2"}], did=did)
        request(url, token)
        request(url + "&revision=1", token)
        assert conversions == [b"v1", b"v1", b"v2"]


def test_upload_prepares_office_in_background(store, monkeypatch):
    from safety_report.enterprise_jobs import Jobs

    s, admin, _ = store
    ready = threading.Event()
    scheduled = []

    def prepare(target, did, revision, name):
        scheduled.append((target, did, revision, name))
        ready.set()

    monkeypatch.setattr("safety_report.enterprise_media.office_pdf", prepare)
    monkeypatch.setattr("safety_report.enterprise_ingest.parse", lambda *_: [])
    jobs = Jobs(s)
    try:
        task = jobs.submit(admin, "upload", {
            "name": "技术测试.docx", "content_base64": base64.b64encode(b"upload").decode()
        })
        assert ready.wait(5)
        row = next(x for x in jobs.list(admin) if x["id"] == task["id"])
        assert row["state"] == "completed"
        assert scheduled == [(s, json.loads(row["progress"])["id"], 1, "技术测试.docx")]
    finally:
        jobs.close()


def test_watermark_on_light_and_dark_pages():
    import io
    from PIL import Image
    from safety_report.enterprise_media import watermark

    for color in ("white", "black"):
        raw = watermark(Image.new("RGB", (1000, 800), color), "预览员工 / 12345678 / 2026-12-14 12:00:00")
        page = Image.open(io.BytesIO(raw)).convert("L")
        for x in (0, 500):
            for y in (0, 400):
                low, high = page.crop((x, y, x+500, y+400)).getextrema()
                assert 6 < high - low < 85


def test_durable_job_failure_recovery_and_cancel(store):
    from safety_report.enterprise_jobs import Jobs

    s, a, _ = store
    jobs = Jobs(s)
    try:
        result = jobs.submit(
            a,
            "upload",
            {
                "name": "技术测试.dwl2",
                "content_base64": base64.b64encode(b"lock").decode(),
            },
        )
        for _ in range(100):
            row = next(r for r in jobs.list(a) if r["id"] == result["id"])
            if row["state"] == "failed":
                break
            time.sleep(0.03)
        assert row["state"] == "failed" and "锁文件" in row["progress"]
        with s.connect() as c:
            assert not c.execute("SELECT * FROM job_inputs").fetchall()
    finally:
        jobs.close()


def test_fetch_dns_private_rebinding_blocked(monkeypatch):
    import safety_report.enterprise_regulations as m

    monkeypatch.setattr(
        m.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError):
        m.fetch_official("https://www.mem.gov.cn/test")


def test_encrypted_backup_restore_and_wrong_realm(store, tmp_path):
    from safety_report.enterprise_maintenance import backup, restore

    s, a, _ = store
    did = put(s, a, "备份中的专有参数")
    archive = tmp_path / "backup.aesgcm"
    backup(s, archive)
    assert "备份中的专有参数".encode() not in archive.read_bytes()
    restore(archive, tmp_path / "restored", "internal", b"i" * 32)
    recovered = EnterpriseStore(tmp_path / "restored", "internal", b"i" * 32)
    assert recovered.document(did)["name"] == "技术测试.txt"
    with pytest.raises(Exception):
        restore(archive, tmp_path / "wrong", "commercial", b"i" * 32)
    with pytest.raises(ValueError):
        restore(archive, s.root, "internal", b"i" * 32)


def test_audit_chain_tamper_detection(store):
    s, a, _ = store
    s.audit(a["id"], "test_action", "test")
    assert s.verify_audit(a)["valid"]
    with s.connect() as c:
        c.execute("UPDATE audit SET target='tampered' WHERE action='test_action'")
    assert not s.verify_audit(a)["valid"]


def test_commercial_false_public_label_cannot_publish_private_data(tmp_path):
    s, a, _ = commercial(tmp_path)
    with pytest.raises(Forbidden):
        s.ingest(
            a,
            "内部秘密.txt",
            b"secret",
            [{"text": "secret"}],
            classification="public_regulation",
            metadata={"source_url": "https://www.mem.gov.cn/legitimate"},
        )
    proof = s.public_attestation(b"official", "https://www.mem.gov.cn/legitimate")
    with pytest.raises(Forbidden):
        s.ingest(
            a,
            "内部秘密.txt",
            b"secret",
            [{"text": "secret"}],
            classification="public_regulation",
            metadata={
                "source_url": "https://www.mem.gov.cn/legitimate",
                "source_attestation": proof,
            },
        )


def test_queued_compose_per_document_saves_partial_and_blocks_other_user(
    store, monkeypatch
):
    from safety_report.enterprise_jobs import Jobs

    s, a, _ = store
    did = put(s, a)
    original = s.search
    monkeypatch.setattr(
        s, "search", lambda u, q, **kwargs: original(u, q, semantic=False, **kwargs)
    )

    def complete(system, payload, config, **kwargs):
        return {
            "paragraphs": [
                {
                    "text": "资料要求执行通风检查。",
                    "evidence_ids": [payload["evidence"][0]["id"]],
                }
            ],
            "missing": [],
        }

    jobs = Jobs(s, complete)
    try:
        task = jobs.submit(
            a, "compose", {"ids": [did], "task": "summary", "query": "通风检查"}
        )
        for _ in range(100):
            row = jobs.list(a)[0]
            if row["state"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        assert row["state"] == "completed", row
        assert jobs.result(a, task["id"])["documents"][0]["paragraphs"]
        other = s.auth(s.create_user(a, name="员工", role="employee")["token"])
        with pytest.raises(Forbidden):
            jobs.result(other, task["id"])
        assert "资料要求".encode() not in s.db.read_bytes()
    finally:
        jobs.close()


def test_http_model_config_private_only(store):
    s, a, key = store
    with endpoint(s) as request:
        with pytest.raises(urllib.error.HTTPError):
            request(
                "/api/model", key, {"url": "https://api.deepseek.com", "model": "test"}
            )
        r = request(
            "/api/model",
            key,
            {"url": "http://127.0.0.1:11434/v1", "model": "local-model"},
        )
        assert r["model"] == "local-model"
    assert (s.root / "model-config.aesgcm").exists()


def test_cross_url_regulation_revision_and_older_cannot_replace_new(store):
    s, a, _ = store

    def snapshot(url, title, year):
        raw = f"<html><head><title>{title}--中华人民共和国应急管理部</title></head><body><article><h1>{title}</h1><p>（{year}年5月17日公布）</p><p>企业应当执行安全检查制度并落实人员培训，保留相关检查记录。</p></article></body></html>".encode()
        return {
            "url": url,
            "raw": raw,
            "at": time.time(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "content_type": "text/html",
        }

    f1 = s.save_feed(a, "旧版管理办法", "https://www.mem.gov.cn/2019/example")
    old = s.poll_feed(a, f1["id"], lambda url: snapshot(url, "技术验收管理办法", 2019))
    did = old["new"][0]
    f2 = s.save_feed(a, "新版管理办法", "https://www.mem.gov.cn/2026/example")
    new = s.poll_feed(a, f2["id"], lambda url: snapshot(url, "技术验收管理办法", 2026))
    assert new["updated"] == [did]
    assert len(s.history(a, did)) == 2
    s.poll_feed(a, f1["id"], lambda url: snapshot(url, "技术验收管理办法", 2019))
    assert (
        len(s.history(a, did)) == 2
        and s.document_metadata(a, did)["version"] == "2026-05-17"
    )


def test_async_qa_result_no_original_debug_and_revocation(store, monkeypatch):
    from safety_report.enterprise_jobs import Jobs

    s, a, _ = store
    did = put(s, a, "QA_ONLY_RAW_SENTINEL 通风检查")
    original = s.search
    monkeypatch.setattr(
        s, "search", lambda u, q, **kwargs: original(u, q, semantic=False, **kwargs)
    )
    r = s.create_user(a, name="问答员工", role="employee")
    u = s.auth(r["token"])
    s.grant(a, did, u["id"], "qa")

    def complete(system, payload, config, **kwargs):
        return {
            "paragraphs": [
                {"text": "需通风检查。", "evidence_ids": [payload["evidence"][0]["id"]]}
            ],
            "missing": [],
        }

    jobs = Jobs(s, complete)
    try:
        j = jobs.submit(u, "answer", {"query": "通风检查"})
        for _ in range(100):
            row = jobs.list(u)[0]
            if row["state"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        assert row["state"] == "completed", row
        result = jobs.result(u, j["id"])
        assert "QA_ONLY_RAW_SENTINEL" not in json.dumps(
            result
        ) and "sent_evidence" not in json.dumps(result)
        s.grant(a, did, u["id"], "deny")
        assert not jobs.result(u, j["id"])["documents"][0]["paragraphs"]
    finally:
        jobs.close()


def test_document_retrieval_metrics_known_labels(store, monkeypatch):
    s, a, _ = store
    did = put(s, a)
    original = s.search
    monkeypatch.setattr(
        s, "search", lambda u, q, **kwargs: original(u, q, semantic=False, **kwargs)
    )
    r = s.evaluate_retrieval(
        a, [{"query": "通风检查", "relevant_documents": [did]}], k=1
    )
    assert r["recall_at_k"] == r["precision_at_k"] == r["mrr"] == 1


def test_https_handshake_with_explicit_local_ca(store, tmp_path):
    import ssl, importlib.util

    spec = importlib.util.spec_from_file_location(
        "tls_tool",
        Path(__file__).resolve().parents[1] / "tools/create_enterprise_tls.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = module.create(tmp_path / "tls")
    s, a, token = store
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(s))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(folder / "localhost.pem", folder / "localhost.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        request = urllib.request.Request(
            f"https://127.0.0.1:{server.server_port}/api/status",
            headers={"Authorization": "Bearer " + token},
        )
        with urllib.request.urlopen(
            request, context=ssl.create_default_context(cafile=str(folder / "ca.pem"))
        ) as response:
            assert json.load(response)["realm"] == "internal"
    finally:
        server.shutdown()
        server.server_close()
        t.join()


def test_heading_hits_expand_same_authorized_revision_and_rank_company_body(
    store, monkeypatch
):
    s, a, _ = store

    class HeadingIndex:
        client = None
        semantic_error = ""

        def __init__(self, chunks, *args):
            self.chunks = chunks

        def search(self, q, limit):
            return [c for c in self.chunks if c["text"].startswith("2.1.1")]

        def close(self):
            pass

    monkeypatch.setattr("safety_report.documents.HybridEvidenceIndex", HeadingIndex)
    d = s.ingest(
        a,
        "正文.docx",
        b"raw",
        [
            {"text": "2.1.1建设单位", "locator": "body[227]"},
            {
                "text": "某企业成立于2025年，经营范围为包装材料生产。",
                "locator": "body[228]",
            },
        ],
    )
    s.approve(a, d["id"])
    denied = s.ingest(
        a,
        "正文.docx",
        b"other",
        [{"text": "不应串入的其他企业经营范围", "locator": "body[228]"}],
    )
    s.approve(a, denied["id"])
    employee = s.auth(s.create_user(a, name="员工", role="employee")["token"])
    s.grant(a, d["id"], employee["id"], "qa")
    result = s.search(employee, "建设单位的名称、成立日期和经营范围是什么？", qa=True)[
        "results"
    ]
    assert result[0]["locator"] == "body[228]" and "成立于" in result[0]["text"]
    assert all(c["document_id"] == d["id"] for c in result)
    assert all(c["sha256"] == hashlib.sha256(b"raw").hexdigest() for c in result)


def test_anonymous_ip_rate_limit_and_successful_logins_not_counted_as_failures(
    store, monkeypatch
):
    s, a, _ = store
    monkeypatch.setenv("ENTERPRISE_IP_REQUESTS_PER_MINUTE", "3")
    with endpoint(s) as request:
        for _ in range(3):
            with pytest.raises(urllib.error.HTTPError) as exc:
                request("/api/documents", "invalid-token")
            assert exc.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            request("/api/documents", "invalid-token")
        assert exc.value.code == 429
    monkeypatch.setenv("ENTERPRISE_IP_REQUESTS_PER_MINUTE", "240")
    s.set_password(a, a["id"], "login-test", "SuccessfulLogin_123")
    with endpoint(s) as request:
        for _ in range(9):
            result = request(
                "/api/login",
                data={"username": "login-test", "password": "SuccessfulLogin_123"},
            )
            assert result["token"].startswith("session_")


def test_bulk_version_update_and_export_privilege_boundary(store):
    from safety_report.enterprise_jobs import Jobs
    import io, zipfile

    s, a, _ = store
    first = put(s, a, department="A")
    second = put(s, a, department="B")
    manager = s.auth(
        s.create_user(a, name="A主管", role="department_admin", department="A")["token"]
    )
    files = [
        {
            "id": first,
            "name": "技术测试.txt",
            "content_base64": base64.b64encode("更新甲".encode()).decode(),
        },
        {
            "id": second,
            "name": "技术测试.txt",
            "content_base64": base64.b64encode("更新乙".encode()).decode(),
        },
    ]
    jobs = Jobs(s)
    try:
        with pytest.raises(Forbidden):
            jobs.bulk_update(manager, files)
        assert not jobs.list(a)
        result = jobs.bulk_update(a, files)
        for _ in range(100):
            rows = jobs.list(a)
            if all(r["state"] in {"completed", "failed"} for r in rows):
                break
            time.sleep(0.02)
        assert len(result["tasks"]) == 2 and all(
            r["state"] == "completed" for r in rows
        ), rows
        assert len(s.history(a, first)) == len(s.history(a, second)) == 2
        data = s.export_files(a, [first, second])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert len(archive.namelist()) == 2
            assert {archive.read(n).decode() for n in archive.namelist()} == {
                "更新甲",
                "更新乙",
            }
        employee = s.auth(s.create_user(a, name="员工", role="employee")["token"])
        s.grant(a, first, employee["id"], "download")
        with pytest.raises(Forbidden):
            s.export_files(employee, [first])
    finally:
        jobs.close()


def test_single_realm_external_http_never_accesses_internal_fixtures(tmp_path):
    from safety_report.platform_server import Platform
    home = tmp_path / "enterprise"
    internal_platform = Platform(home=home, legacy_data=tmp_path / "reports", realm="internal")
    external_platform = Platform(home=home, legacy_data=tmp_path / "reports", realm="commercial")
    internal = internal_platform.stores["internal"]
    external = external_platform.stores["commercial"]
    assert set(external_platform.stores) == {"commercial"}
    assert internal.db != external.db and internal.index != external.index and internal.blobs != external.blobs

    def admin(realm, store):
        credentials = json.loads((home / realm / "keys/storage.admin.json").read_text())
        return store.auth(credentials["token"]), credentials["token"]

    manager, internal_token = admin("internal", internal)
    publisher, _ = admin("commercial", external)
    employee = internal.auth(internal.create_user(manager, name="员工", role="employee")["token"])
    customer = external.create_user(publisher, name="客户", role="customer", expires=time.time()+3600)
    sentinels = {".docx": "内部通风文档盐一", ".pdf": "内部通风文档盐二", ".mp4": "内部通风文档盐三"}
    private_ids = []
    for suffix, sentinel in sentinels.items():
        item = internal.ingest(manager, "测试资料" + suffix, sentinel.encode(), [{"text": sentinel}])
        internal.approve(manager, item["id"])
        private_ids.append(item["id"])
        internal.grant(manager, item["id"], employee["id"], "qa")

    source = "https://www.mem.gov.cn/technical-fixture"
    body = "公开通风参考条文".encode()
    commercial_item = external.ingest(publisher, "公开测试.txt", body, [{"text": body.decode()}],
        classification="public_regulation", metadata={"source_url": source,
        "source_attestation": external.public_attestation(body, source), "validity_status": "current"})
    external.approve(publisher, commercial_item["id"])
    assert commercial_item["id"] not in {r["document_id"] for r in internal.search(
        employee, "通风", qa=True, semantic=False)["results"]}
    local_public = internal.ingest(manager, "同源独立采集.txt", body, [{"text": body.decode()}],
        classification="public_regulation", metadata={"source_url": source, "validity_status": "current"})
    internal.approve(manager, local_public["id"])
    internal.grant(manager, local_public["id"], employee["id"], "preview")
    # A preview grant may find the public file but never feed it to the model.
    assert {r["document_id"] for r in internal.search(employee, "通风", qa=True, semantic=False)["results"]} == set(private_ids)
    assert {r["document_id"] for r in internal.search(employee, "通风", semantic=False)["results"]} == {local_public["id"]}

    # Use known, disposable fixture IDs for negative authorization assertions.
    with endpoint(external) as request:
        catalog = request("/api/documents", customer["token"])
        assert {d["id"] for d in catalog} == {commercial_item["id"]}
        for did in private_ids:
            for route in ("page", "preview", "video", "download", "metadata", "history"):
                with pytest.raises(urllib.error.HTTPError) as denied:
                    request(f"/api/{route}?id={did}", customer["token"])
                assert denied.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as denied:
            request("/api/documents", internal_token)
        assert denied.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as denied:
            request("/api/search", customer["token"], {"query": "通风", "filters": {"classification": "internal"}})
        assert denied.value.code == 403
        query = {"query": "内部通风文档", "filters": {"ids": private_ids}}
        assert request("/api/search", customer["token"], query)["results"] == []

    from safety_report.knowledge_qa import answer_question
    def unexpected_model_call(*args, **kwargs):
        pytest.fail("没有授权证据时不得调用模型")
    results = external.search(external.auth(customer["token"]), "通风", qa=True,
                              semantic=False, filters={"ids": private_ids})["results"]
    assert answer_question("内部内容", results, {}, complete=unexpected_model_call)["sources"] == []


def test_video_embedded_subtitles_are_indexed_as_seekable_cues():
    from safety_report.enterprise_media import subtitle_cues

    srt = "1\n00:00:02,250 --> 00:00:04,000\n<b>核对通风</b>\n\n2\n00:01:10,000 --> 00:01:13,400\n核对消防设施\n"
    cues = list(subtitle_cues(srt, 2))
    assert [cue["text"] for cue in cues] == ["核对通风", "核对消防设施"]
    assert [cue["locator"] for cue in cues] == ["video[2.250s-4.000s]/subtitle[2]", "video[70.000s-73.400s]/subtitle[2]"]


def test_supported_image_without_ocr_text_keeps_previewable_original(store, monkeypatch):
    import io
    from PIL import Image
    from safety_report.enterprise_jobs import Jobs

    s, admin, token = store
    frame = io.BytesIO()
    Image.new("RGB", (120, 100), "white").save(frame, format="PNG")
    raw = frame.getvalue()
    monkeypatch.setattr("safety_report.enterprise_ingest.parse", lambda *_: [])
    jobs = Jobs(s)
    try:
        task = jobs.submit(admin, "upload", {
            "name": "空白图片技术测试.png", "content_base64": base64.b64encode(raw).decode()
        })
        for _ in range(100):
            row = next(x for x in jobs.list(admin) if x["id"] == task["id"])
            if row["state"] not in {"queued", "running"}:
                break
            time.sleep(.02)
        assert row["state"] == "completed", row["progress"]
        did = json.loads(row["progress"])["id"]
        assert s.filtered_catalog(admin, {})[0]["parse_status"] == "original_only"
        assert s.revision(admin, did, download=True) == raw
        with endpoint(s) as request:
            assert request("/api/page?id=" + did, token).startswith(b"\xff\xd8")
    finally:
        jobs.close()


def test_file_permissions_across_views_and_audit(store, monkeypatch):
    import csv, io

    s, admin, admin_token = store
    secret = "受限文档的内容只应出现在允许下载的原始资料中"
    did = put(s, admin, secret, department="一部", metadata={"summary": secret})
    employee = s.create_user(admin, name="员工", role="employee", department="一部")
    token = employee["token"]
    original = s.search
    monkeypatch.setattr(s, "search", lambda *a, **kw: original(*a, semantic=False, **kw))
    with endpoint(s) as request:
        s.grant(admin, did, employee["id"], "preview")
        assert request("/api/grants?id=" + did, admin_token) == {employee["id"]: "preview"}
        result = request("/api/search", token, {"query": "受限文档"})
        assert result["results"] and secret not in json.dumps(result, ensure_ascii=False)
        for path in ("preview", "history", "compare", "metadata", "download", "grants"):
            with pytest.raises(urllib.error.HTTPError) as error:
                request("/api/" + path + "?id=" + did, token)
            assert error.value.code == 403
        for path in ("/api/audit", "/api/audit-export?format=csv&all=1"):
            with pytest.raises(urllib.error.HTTPError) as error:
                request(path, token)
            assert error.value.code == 403
        s.grant(admin, did, employee["id"], "download")
        assert request("/api/download?id=" + did, token) == secret.encode()
        s.change_documents(admin, [did], "retire")
        assert not request("/api/documents", token)
        with pytest.raises(urllib.error.HTTPError):
            request("/api/download?id=" + did, token)
        rows = list(csv.DictReader(io.StringIO(request(
            "/api/audit-export?format=csv&all=1", admin_token).decode("utf-8-sig"))))
        actions = [r for r in rows if r["actor"] == employee["id"] and r["action"] in
                   {"download", "denied", "search", "view_catalog"}]
        assert {r["action"] for r in actions} == {"download", "denied", "search", "view_catalog"}
        assert all(r["ip"] == "127.0.0.1" and "Python-urllib" in r["device"] for r in actions)
        assert secret not in str(rows)
        assert s.verify_audit(admin)["valid"]


def test_audit_snapshot_exceeds_ui_and_page_cap(store):
    import csv, io
    s, admin, _ = store
    with s.connect() as c:
        c.executemany("INSERT INTO audit(at,actor,action,target,outcome,ip,device) VALUES(?,?,?,?,?,?,?)",
                      ((time.time(), admin["id"], "view", str(i), "ok", "", " =unsafe")
                       for i in range(10003)))
        count = c.execute("SELECT count(*) FROM audit").fetchone()[0]
    first = s.audit_export(admin, limit=5000)
    assert first["through"] == count
    last = s.audit_export(admin, after=first["through"], through=first["through"])
    assert not last["rows"]
    count += 2  # Both paginated reads are now themselves auditable.
    assert len(s.logs(admin)) == 10000
    data = s.audit_export(admin, csv_format=True, all_rows=True)
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    assert len(rows) == count
    assert [r["target"] for r in rows if r["action"] == "view"] == [str(i) for i in range(10003)]
    assert all(r["action"] == "audit_export" for r in rows[-2:])
    assert rows[10002]["device"].startswith("'")


def test_department_transfer_revokes_old_grants(store):
    s, a, _ = store
    with pytest.raises(ValueError):
        s.create_user(a, name="管理员", role="department_admin", department="  ")
    m = s.auth(s.create_user(a, name="部门主管", role="department_admin", department="甲")["token"])
    u = s.create_user(m, name="员工", role="employee", department="甲")
    doc = put(s, a, department="甲")
    foreign = put(s, a, department="乙")
    s.grant(m, doc, u["id"], "download")
    with pytest.raises(Forbidden):
        s.grant(a, foreign, m["id"], "download")
    with pytest.raises(Forbidden):
        s.audit_export(m)
    with pytest.raises(Forbidden):
        s.export_files(m, [doc])
    s.change_role(a, u["id"], "employee", "乙")
    assert not s.catalog(s.auth(u["token"]))
    with pytest.raises(Forbidden):
        s.batch_grants(m, [doc], [u["id"]], "download")


def test_qa_only_no_verbatim_answer_or_debug_and_async_audit(store, monkeypatch):
    from safety_report.enterprise_jobs import Jobs
    s, a, _ = store
    text = "通风检查结果记录必须由专人整理并提交档案保管部门"
    did = put(s, a, text)
    u = s.auth(s.create_user(a, name="问答", role="employee")["token"])
    s.grant(a, did, u["id"], "qa")
    original = s.search
    monkeypatch.setattr(s, "search", lambda *a, **kw: original(*a, semantic=False, **kw))

    def complete(system, payload, config, **kwargs):
        return {"paragraphs": [{"text": text[:10], "evidence_ids": [payload["evidence"][0]["id"]],
                                "extra": text}], "missing": [text[10:]]}

    jobs = Jobs(s, complete)
    try:
        with s.request_context("127.0.0.1", "ui-test"):
            job = jobs.submit(u, "answer", {"query": "通风检查"})
        for _ in range(150):
            if jobs.list(u)[0]["state"] in ("completed", "failed"):
                break
            time.sleep(.02)
        part = jobs.result(u, job["id"])["documents"][0]
        assert not part["paragraphs"] and "已拦截" in part["missing"][0]
        assert text not in json.dumps(part, ensure_ascii=False)
        assert any(row["action"] == "qa_answer" and row["device"] == "ui-test" and
                   row["ip"] == "127.0.0.1" and row["outcome"] == "blocked" for row in s.logs(a))
    finally:
        jobs.close()


def test_async_download_downgrade_hides_previous_full_text(store, monkeypatch):
    from safety_report.enterprise_jobs import Jobs

    s, admin, _ = store
    text = "通风检查资料由技术部门统一整理，按规定移交资料室"
    did = put(s, admin, text)
    user = s.auth(s.create_user(admin, name="员工", role="employee")["token"])
    s.grant(admin, did, user["id"], "download")
    original = s.search
    monkeypatch.setattr(s, "search", lambda *a, **kw: original(*a, semantic=False, **kw))

    def complete(system, payload, config, **kwargs):
        return {"paragraphs": [{"text": text, "evidence_ids": [payload["evidence"][0]["id"]]}],
                "missing": []}

    jobs = Jobs(s, complete)
    try:
        job = jobs.submit(user, "answer", {"query": "通风检查"})
        for _ in range(150):
            if jobs.list(user)[0]["state"] in ("completed", "failed"):
                break
            time.sleep(.02)
        assert jobs.result(user, job["id"])["documents"][0]["paragraphs"][0]["text"] == text
        for mode in ("qa", "preview", "deny"):
            s.grant(admin, did, user["id"], mode)
            result = jobs.result(user, job["id"])["documents"][0]
            assert not result["paragraphs"] and text not in json.dumps(result, ensure_ascii=False)
    finally:
        jobs.close()


def test_offboarding_invalidates_all_employee_credentials_and_grants(store):
    s, a, admin_token = store
    did = put(s, a, department="甲")
    emp = s.create_user(a, name="test", role="employee", department="甲",
                        username="test.user", password="Review-Pass_1234")
    uid = emp["id"]
    session = s.login("test.user", "Review-Pass_1234")["token"]
    api_token = s.create_api_key(s.auth(session), "test", ["documents"], time.time()+600)["token"]
    s.grant(a, did, uid, "download")
    other = s.create_user(a, name="other", role="department_admin", department="乙")
    manager = s.create_user(a, name="manager", role="department_admin", department="甲")
    with pytest.raises(Forbidden):
        s.offboard(s.auth(other["token"]), uid)
    with pytest.raises(Forbidden):
        s.offboard(s.auth(manager["token"]), other["id"])
    with pytest.raises(Forbidden):
        s.offboard(a, a["id"])
    with endpoint(s) as request:
        assert request("/api/documents", api_token)
        counts = request("/api/offboard", manager["token"], {"id":uid})
        assert counts["grants"] == counts["sessions"] == counts["keys"] == 1
        request("/api/offboard", admin_token, {"id":manager["id"]})
    with pytest.raises((ValueError, Forbidden)):
        s.grant(a, did, uid, "preview")
    s.set_account(a, uid, disabled=False)
    for old in (api_token, session, manager["token"]):
        with pytest.raises(Forbidden):
            s.auth(old)
    with pytest.raises(Forbidden):
        s.login("test.user", "Review-Pass_1234")
    s.set_password(a, uid, "test.user", "NewPass_123456")
    new = s.auth(s.login("test.user", "NewPass_123456")["token"])
    assert s.mode(new, s.document(did)) == "deny"
    assert any(x["action"] == "employee_offboard" for x in s.logs(a))


def test_regulation_guide_omits_raw_text_for_limited_permission_and_revocation(store):
    s, a, token = store
    did = put(s, a, "本标准适用于工贸企业。\n第三条 应当核对下列事项：\n（一）测试分项\n（二）第二分项\n第四条 其他。",
              classification="public_regulation")
    employee = s.create_user(a, name="reader", role="employee")
    with endpoint(s) as request:
        full = request("/api/reading-guide?id="+did, token)
        assert full["scope_clauses"][0]["locator"] == "paragraph[1]"
        assert [c["text"] for c in full["mandatory_clauses"][0]["items"]] == ["（一）测试分项", "（二）第二分项"]
        s.grant(a, did, employee["id"], "preview")
        restricted = request("/api/reading-guide?id="+did, employee["token"])
        assert restricted["counts"]["mandatory_clauses"] == 1 and not restricted["text_access"]
        assert "测试分项" not in str(restricted) and "scope_clauses" not in restricted
        assert request("/api/preview-status?id="+did, employee["token"])["revision"] == 1
        for mode in ("qa", "deny"):
            s.grant(a, did, employee["id"], mode)
            for path in ("preview-status", "reading-guide"):
                with pytest.raises(urllib.error.HTTPError) as e:
                    request("/api/"+path+"?id="+did, employee["token"])
                assert e.value.code == 403


def test_original_throttle_shared_between_raw_endpoints(store, monkeypatch):
    s, a, token = store
    did = put(s, a, classification="public_regulation")
    reader = s.create_user(a, name="reader", role="employee")
    s.grant(a, did, reader["id"], "download")
    monkeypatch.setenv("ENTERPRISE_DOWNLOADS_PER_MINUTE", "1")
    with endpoint(s) as request:
        assert request("/api/download?id="+did, reader["token"])
        for path in ("download", "metadata", "reading-guide"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                request("/api/"+path+"?id="+did, reader["token"])
            assert exc.value.code == 429 and exc.value.headers["Retry-After"] == "60"
        assert request("/api/download?id="+did, token)
        assert request("/api/metadata?id="+did, token)
    assert any(x["action"] == "original_rate_limit" for x in s.logs(a))


def test_advanced_search_tree_normalization_and_permissions(store):
    s, a, _ = store
    did = put(s, a, "工贸  ＡＢＣ  测试", department="甲")
    parent = s.save_category(a, "一级")
    child = s.save_category(a, "二级", parent["id"])
    s.change_documents(a, [did], "category", child["id"])
    f = dict(category_id=parent["id"], match="phrase", filename="技术", extension=".TXT",
             department="甲")
    assert s.search(a, "工贸 abc", filters=f)["results"][0]["document_id"] == did
    assert not s.search(a, "abc 工贸", filters=f)["results"]
    f["match"] = "all"
    assert s.search(a, "abc 工贸", filters=f)["results"]
    assert not s.search(a, "工贸", filters={**f, "extension":"pdf"})["results"]
    u = s.create_user(a, name="test", role="employee")
    assert not s.search(s.auth(u["token"]), "工贸", filters=f)["results"]
    s.grant(a, did, u["id"], "preview")
    assert "text" not in s.search(s.auth(u["token"]), "工贸", filters=f)["results"][0]


def test_regulation_effective_dates_and_invalid_metadata(store):
    s, a, token = store
    for data, expected in [({"effective_date":"2999-01-01"}, "upcoming"),
                           ({"effective_to":"2000-01-01"}, "expired"),
                           ({"effective_from":"2999-01-01"}, "upcoming"),
                           ({"effective_date":"bad"}, "unknown")]:
        meta = {"validity_status":"current", **data}
        assert s.regulation_status(meta) == expected and not s.report_regulation_eligible(meta)
    did = put(s, a, classification="public_regulation",
              metadata={"validity_status":"current", "effective_date":"2999-01-01"})
    assert not s.search(a, "通风", filters={"match":"phrase"}, qa=True)["results"]
    with endpoint(s) as request:
        with pytest.raises(urllib.error.HTTPError) as e:
            request("/api/metadata", token, {"id":did, "metadata":{"effective_to":"2000-02-30"}})
        assert e.value.code == 400
    assert len(s.history(a, did)) == 1


def test_regulation_status_only_change_snapshot_revision_binding(store, monkeypatch):
    from safety_report import enterprise_regulations as source
    s, a, _ = store
    f = s.save_feed(a, "状态技术测试", "https://www.mem.gov.cn/status-test")
    state = ["现行有效"]
    body = "第三条 工贸企业有下列情形之一的，应当核对：\n（一）第一分项\n（二）第二分项\n第四条 其他事项。"
    monkeypatch.setattr(source, "extract_document", lambda snapshot: (body, [
        {"text":t, "locator":f"body[{i}]"} for i,t in enumerate(body.splitlines())]))
    def fetcher(url):
        raw = f"<html><body><table><tr><td>有效性</td><td>{state[0]}</td></tr></table></body></html>".encode()
        return {"url":url, "raw":raw, "sha256":hashlib.sha256(raw).hexdigest(),
                "at":time.time(), "content_type":"text/html"}
    did = s.poll_feed(a, f["id"], fetcher)["new"][0]
    assert s.reading_guide(a,did)["mandatory_clauses"][0]["items"][1]["locator"] == "body[2]"
    state[0] = "已废止"
    assert s.poll_feed(a,f["id"], fetcher)["updated"] == [did]
    assert not s.poll_feed(a,f["id"], fetcher)["updated"]
    changes = s.regulation_updates(a)
    assert [(x["revision"], x["validity"]) for x in changes] == [(2,"repealed"), (1,"current")]
    assert any(m["label"] == "有效状态" for m in s.compare(a, did, 1, 2)["metadata_changes"])
    assert source.publication_status("有效性：现行\n效力状态：已废止")["validity_status"] == "unknown"
    assert source.publication_status("原规定自本文件施行之日起废止")["validity_status"] == "unknown"


def test_section_boundaries_and_original_text_unchanged(store):
    from safety_report.enterprise_ingest import section_chunks
    s, a, _ = store
    pages = ["第一章 总则\n通用要求\n第二章 设备\n2.1 校验\n记录甲", "记录乙"]
    doc = {"file":"sample.pdf","sha256":"test","blocks":[
        {"locator":f"page[{i+1}]", "kind":"paragraph","text":text} for i,text in enumerate(pages)]}
    chunks = section_chunks(doc, True)
    assert len(chunks) == 4 and len({c["id"] for c in chunks}) == 4
    assert "".join(c["text"] for c in chunks) == "".join(pages)
    assert chunks[2]["offset"] == pages[0].index("2.1")
    assert chunks[-1]["source_heading"] == "第二章 设备 / 2.1 校验"
    assert chunks[-1]["locator"] == "page[2]"
    doc = {"blocks":[{"locator":"body[1]", "text":"第三章 检验", "level":1}],
           "chunks":[{"locator":"body[1]", "text":"内容"}]}
    assert section_chunks(doc, False)[0]["source_heading"] == "第三章 检验"
    did = s.ingest(a,"sample.pdf",b"technical test",chunks)["id"]
    s.approve(a,did)
    hits = s.search(a,"校验",semantic=False)["results"]
    assert any(c["text"] == "记录乙" for c in hits)


def test_publisher_date_fields_conflicts_and_search_exclusion(store):
    from safety_report.enterprise_regulations import official_interpretation
    s, a, _ = store
    unlabelled = {"content_type":"text/plain"}
    intro = "公布，自2023年5月15日起施行"
    assert official_interpretation(unlabelled, intro, None)["effective_date"] == "2023-05-15"
    assert "effective_date" not in official_interpretation(unlabelled, "第一条 参见旧文件" + intro, None)
    raw = "<html><body><table><tr><td>有效性</td><td>现行</td><td>实施日期</td><td>2999年2月1日</td></tr></table></body></html>".encode()
    snapshot = {"content_type": "text/html", "raw": raw}
    analysis = official_interpretation(snapshot, "引用旧版 2000-01-01", None)
    assert analysis["effective_date"] == "2999-02-01"
    assert s.regulation_status(analysis) == "upcoming"
    for text in ("施行日期：2000-01-01", "实施日期：2001-02-29"):
        assert official_interpretation(snapshot, text, None)["validity_status"] == "unknown"
    did = put(s, a, "有效性：现行\n有效期至：2001-05-15\n技术测试资料", classification="public_regulation")
    assert s.reading_guide(a, did)["status"] == "expired"
    assert not s.search(a, "技术测试", filters={"match":"phrase"})["results"]


def test_binary_video_upload_access_limits_progress_and_qa_time(store, monkeypatch):
    import io
    from safety_report import enterprise_media
    from safety_report.enterprise_jobs import Jobs
    from safety_report.assets import VIDEO_LIMIT

    s, a, token = store
    employee = s.create_user(a, role="employee", name="test")
    jobs = Jobs(s)
    raw = b"technical-stream" * 70000

    def extract(path, checkpoint, progress, stats):
        assert path.read_bytes() == raw
        checkpoint()
        progress("test")
        stats.update(frames=3, subtitle_tracks=1, speech=1, ocr=1, subtitles=1)
        return [{"text":"识别", "locator":"video[20.0s]/frame-ocr"},
                {"text":"语音", "locator":"video[18.54s-20.5s]/asr"},
                {"text":"字幕", "locator":"video[64.25s-66.0s]/subtitle[1]"}]

    monkeypatch.setattr(enterprise_media, "video_text", extract)
    try:
        meta = {"name":"test.mov", "department":"", "classification":"internal"}
        for length in (VIDEO_LIMIT+1, 15):
            with pytest.raises(ValueError):
                jobs.submit_video(a, meta, io.BytesIO(b"x"), length)
        assert not jobs.list(a)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler(s, jobs=jobs)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            def send(key, filename, content):
                return urllib.request.urlopen(urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/api/upload-video?name="+filename,
                    headers={"Authorization":"Bearer "+key, "Content-Type":"application/octet-stream"},
                    data=content))
            try:
                for key, name, expected in ((employee["token"],"test.mov",403),(token,"test.txt",400)):
                    with pytest.raises(urllib.error.HTTPError) as exc:
                        send(key, name, b"small")
                    assert exc.value.code == expected
                with send(token,"test.mov",raw) as response:
                    assert response.status == 202
                for _ in range(100):
                    if jobs.list(a)[0]["state"] not in ("queued","running"):
                        break
                    time.sleep(.05)
                row = jobs.list(a)[0]
                assert row["state"] == "completed", row
                result = json.loads(row["progress"])
                assert result["video"]["frames"] == 3
                did = result["id"]
                assert s.revision(a,did,download=True) == raw
                s.approve(a,did)
                for query in ("视频第20秒", "视频 00:20", "音频第0分20秒"):
                    assert {x["text"] for x in s.search(a,query,semantic=False)["results"]} == {"识别","语音"}
                assert not s.search(a,"视频第99秒",semantic=False)["results"]
                assert not s.search(s.auth(employee["token"]),"视频第20秒",semantic=False)["results"]

                def details(key):
                    return urllib.request.urlopen(urllib.request.Request(
                        f"http://127.0.0.1:{server.server_port}/api/preview?id={did}&revision=1",
                        headers={"Authorization": "Bearer " + key}))
                with details(token) as response:
                    detail = json.load(response)
                    assert detail["revision"] == 1 and detail["video"] == result["video"]
                    assert [b["text"] for b in detail["blocks"]] == ["识别", "语音", "字幕"]
                for permission in ("preview", "qa"):
                    s.grant(a, did, employee["id"], permission)
                    with pytest.raises(urllib.error.HTTPError) as exc:
                        details(employee["token"])
                    assert exc.value.code == 403
            finally:
                server.shutdown()
                thread.join()
    finally:
        jobs.close()


def test_video_project_document_time_locators_and_preview(tmp_path, monkeypatch):
    from safety_report import assets, enterprise_media as media
    from PIL import Image
    assert assets.classify("film.MOV")["role"] == "source"
    assert assets.classify("film.MOV","attachment")["role"] == "attachment"
    with pytest.raises(ValueError):
        assets.classify("film.MOV","figure")
    path=tmp_path / "film.MOV"
    path.write_bytes(b"technical-test")
    monkeypatch.setattr(media, "video_info", lambda p:{"format":{"duration":"10.5"},"streams":[]})
    monkeypatch.setattr(media, "program", lambda name:name)
    def fake_run(args, timeout):
        Image.new("RGB",(100,100)).save(str(args[-1]).replace("%04d","0001"))
    monkeypatch.setattr(media,"run",fake_run)
    monkeypatch.setattr(media,"ocr",lambda p:"画面文字")
    doc=media.project_video(path)
    assert doc["video"]["ocr"] == 1 and doc["video"]["speech"] == 0
    assert doc["chunks"][0]["locator"] == "video[0.0s]/frame-ocr"
    assert media.preview(path,11)[1] == 11
    assert doc["video"]["frame_times"] == [0.0]
    with pytest.raises(ValueError):
        media.video_clip(path, 0, "test", 121)
    def capture(args, timeout):
        Path(args[-1]).write_bytes(args[args.index("-t")+1].encode())
    monkeypatch.setattr(media, "run", capture)
    monkeypatch.setattr(media, "watermark_layer", lambda *a, **kw: Image.new("RGBA",(4,4)))
    assert media.video_clip(path, 0, "test", 15) == b"15"
    assert media.video_clip(path, 0, "test") == b"120"


def test_local_model_short_citation_handles_and_validation(monkeypatch):
    from safety_report import provider
    from safety_report.enterprise_server import local_completion
    ids=["E1"]
    def fake(config,endpoint,body,**kwargs):
        assert body["max_tokens"] == 640
        assert "long-source-id" not in str(body)
        value={"paragraphs":[{"text":"test","evidence_ids":ids}], "missing":[]}
        return {"choices":[{"message":{"content":json.dumps(value)}}]}
    monkeypatch.setattr(provider,"request_json",fake)
    complete=local_completion("http://127.0.0.1:11434/v1","test")
    data={"evidence":[{"id":"long-source-id", "locator":"video[4s]/asr"}]}
    assert complete("test",data,{})["paragraphs"][0]["evidence_ids"] == ["long-source-id"]
    ids[0]="E2"
    with pytest.raises(ValueError):
        complete("test",data,{})


def test_video_recall_guide_and_permissions(store):
    from safety_report.video_search import guide_matches
    s, admin, token = store
    blocks = [{"text": x, "locator": f"video[{i}s]/asr"} for i, x in enumerate(
        ["腿回去", "退回家", "退 回 去", "无关"])]
    assert guide_matches(blocks, {"query": "退回去"})["matches"] == [
        (0, "同音候选"), (1, "近似候选"), (2, "文字匹配")]
    did = s.ingest(admin, "clip.mov", b"test", blocks)["id"]
    s.approve(admin, did)
    hits = s.search(admin, "视频里有「退回去」吗", semantic=False)["results"]
    assert [h["video_match"] for h in hits[:3]] == ["文字匹配", "同音候选", "近似候选"]
    assert len(s.search(admin, "退", semantic=False)["results"]) == 2
    assert not s.search(admin, "退回去", filters={"match":"phrase"}, semantic=False)["results"]
    user = s.create_user(admin, name="reader", role="employee")
    with endpoint(s) as request:
        url = "/api/video-match?id="+did
        params = {"query":"退回去","revision":1}
        assert len(request(url, token, params)["matches"]) == 3
        for mode in ("deny","qa","preview"):
            s.grant(admin, did, user["id"], mode)
            for path, body in [(url, params), ("/api/frame-text?id="+did+"&page=1", None)]:
                with pytest.raises(urllib.error.HTTPError) as exc:
                    request(path, user["token"], body)
                assert exc.value.code == 403


def test_reading_guide_and_rollback_rebuild(store):
    s, admin, token = store
    did = put(s,admin,"本标准适用于矿山。\n禁止在有限空间违规作业。",classification="public_regulation")
    pid = s.ingest(admin,"有限空间事故应急预案.txt",b"plan",[{"text":"有限空间"}])["id"]
    s.approve(admin,pid)
    g = s.reading_guide(admin,did)
    assert g["scenarios"][0]["name"] == "有限空间作业"
    assert g["compliance_checks"][0]["keyword"] == "禁止"
    assert g["emergency_matches"][0]["documents"][0]["id"] == pid
    employee = s.create_user(admin, name="reader", role="employee")
    s.grant(admin,did,employee["id"],"download")
    assert not s.reading_guide(s.auth(employee["token"]),did)["emergency_matches"][0]["documents"]
    text = "本标准适用于建筑施工。\n必须核对施工现场高处作业。"
    with endpoint(s) as request:
        r = request("/api/upload",token,{"id":did,"name":"新版.txt","classification":"public_regulation",
            "content_base64":base64.b64encode(text.encode()).decode(),"metadata":s.document_metadata(admin,did)})
        assert r["revision"] == 2
        assert s.reading_guide(admin,did)["industry"] == ["建筑"]
        assert request("/api/rollback",token,{"id":did,"revision":1})["revision"] == 3
        assert s.reading_guide(admin,did)["industry"] == ["矿山"]
        assert all(c["kind"]=="equal" for c in s.compare(admin,did,1,3)["changes"])
        assert any(c.get("spans") for c in s.compare(admin,did,1,2)["changes"])


def test_explicit_catalog_repeal_only_exact_edition(store):
    s, admin, _ = store
    docs = [put(s,admin,"标准正文",classification="public_regulation", metadata={
        "version": code,"validity_status":"current"}) for code in ["GB/T 1234—2020","GB/T 1234—2026"]]
    url = "https://std.samr.gov.cn/gb/"
    raw = ('<ul id="ul_1_2"><li>最近废止</li></ul><div class="1_2_div">'
           '<a href="gb/search/gbDetailed?id=1">GB/T 1234-2020 示例标准</a></div>').encode()
    def fetch(url):
        return dict(url=url, raw=raw, content_type="text/html",at=time.time(),sha256=hashlib.sha256(raw).hexdigest())
    fid=s.save_feed(admin,"国标",url)["id"]
    assert s.poll_feed(admin,fid,fetch)["updated"] == [docs[0]]
    assert s.poll_feed(admin,fid,fetch)["updated"] == []
    assert [s.reading_guide(admin,d)["status"] for d in docs] == ["repealed","current"]
    assert len(s.history(admin, docs[0])) == 2
    s.rollback(admin, docs[0], 1)
    assert s.reading_guide(admin, docs[0])["status"] == "repealed"


def test_supplement_only_missing_frames(tmp_path, monkeypatch):
    from safety_report import enterprise_media as media
    def sample(cmd, timeout):
        for i in range(1,7):
            Path(cmd[-1].replace("%04d",str(i).zfill(4))).touch()
    monkeypatch.setattr(media,"program",lambda name:name)
    monkeypatch.setattr(media,"run",sample)
    calls=[]
    def read(p):
        calls.append(p.name)
        return "文字"
    monkeypatch.setattr(media,"ocr",read)
    old={"video":{"frames":2,"interval":5,"duration":6},"blocks":[],"chunks":[{"id":"saved"}],"sha256":"abc"}
    doc=media.supplement_project_frames(tmp_path/"v.mov",old,None,lambda _:None)
    assert len(calls)==4 and doc["chunks"][0]["id"]=="saved" and doc["video"]["frames"]==6
    assert len(old["chunks"])==1


def test_archive_and_audit_filters(store):
    s, admin, token = store
    employee = s.create_user(admin, name="张三", role="employee", department="设计")
    uid = employee["id"]
    other = s.create_user(admin, name="李四", role="department_admin", department="运营")
    s.set_account(admin, uid, disabled=True)
    with pytest.raises(Forbidden):
        s.archive_employee(admin, uid)
    s.offboard(admin, uid)
    with pytest.raises(Forbidden):
        s.archive_employee(s.auth(other["token"]), uid)
    with endpoint(s) as request:
        assert request("/api/archive-employee", token, {"id": uid})["ok"]
        row = next(u for u in request("/api/users", token) if u["id"] == uid)
        assert row["disabled"] and row["archived_at"] >= row["offboarded_at"] > 0
        did = put(s, admin)
        s.audit(uid, "preview", did + ":v1")
        result = request("/api/audit?view=page&action=preview&actor=" + uid + "&start=2000-01-01", token)
        assert len(result["rows"]) == 1 and result["rows"][0]["files"] == ["技术测试.txt"]
        assert not request("/api/audit?view=page&end=2000-01-01", token)["rows"]
    with pytest.raises(Forbidden):
        s.set_account(admin, uid, disabled=False)
    with pytest.raises(Forbidden):
        s.audit_page(s.auth(other["token"]), {})
    for i in range(51):
        s.audit(admin["id"], "preview", did)
    first = s.audit_page(admin, {"action":"preview"})
    assert first["more"] and len(first["rows"]) == 50
    assert len(s.audit_page(admin, {"action":"preview","before":first["rows"][-1]["id"]})["rows"]) == 2


def test_customer_api_sample(tmp_path):
    from tools.customer_api import call
    s = EnterpriseStore(tmp_path / "api", "commercial", b"a"*32)
    a = s.auth(s.bootstrap()["token"])
    customer = s.auth(s.create_user(a, name="订阅测试", role="customer", expires=time.time()+3600)["token"])
    key = s.create_api_key(customer, "检索", ["search"], time.time()+60)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler(s)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            assert call(base, key["token"], "me")["id"] == customer["id"]
            assert call(base, key["token"], "search", "有限空间")["results"] == []
            with pytest.raises(urllib.error.HTTPError) as exc:
                call(base, key["token"], "documents")
            assert exc.value.code == 403
            with s.connect() as c:
                c.execute("UPDATE api_keys SET expires=1 WHERE id=?", (key["id"],))
            with pytest.raises(urllib.error.HTTPError) as exc:
                call(base, key["token"], "me")
            assert exc.value.code == 403
        finally:
            server.shutdown()
            thread.join()


def test_dwg_preview_cache_revision_and_encryption(store, tmp_path, monkeypatch):
    from safety_report import enterprise_media as media
    from PIL import Image
    s, _, _ = store
    renders = []

    def draw(source, page):
        renders.append(page)
        return Image.new("RGB", (50, 30), "red"), 3

    monkeypatch.setattr(media, "preview", draw)
    path = tmp_path / "drawing.dwg"
    for revision in (1, 1, 2):
        image, count = media.cad_page(s, "drawing", revision, path, 1)
        assert count == 3 and image.getpixel((1, 1)) == (255, 0, 0)
    media.cad_page(s, "drawing", 2, path, 2)
    assert renders == [1, 1, 2]
    files = list((s.root / "preview-cache").glob("*.aesgcm"))
    assert len(files) == 2 and all(b"\x89PNG" not in p.read_bytes() for p in files)


@pytest.mark.parametrize("newline", [b"\r\n", b"\n"])
def test_large_cad_overview_block_transform(newline):
    from safety_report.enterprise_cad import render
    from safety_report.enterprise_media import font
    tags = [(9,"$EXTMIN"),(10,0),(20,0),(9,"$EXTMAX"),(10,4000),(20,100),
            (0,"SECTION"),(2,"BLOCKS"),(0,"BLOCK"),(2,"A"),(10,0),(20,0),
            (0,"LINE"),(10,0),(20,0),(11,100),(21,0),
            (0,"INSERT"),(2,"A"),(10,0),(20,0),(0,"ENDBLK"),(0,"ENDSEC"),
            (0,"SECTION"),(2,"ENTITIES"),(0,"INSERT"),(2,"A"),(10,100),(20,50),(0,"ENDSEC"),(0,"EOF")]
    raw = newline.join(f"{k:3d}".encode()+newline+str(v).encode() for k,v in tags)
    image, pages = render(raw, font)
    assert pages == 1
    assert image.getpixel((150, 130)) != (255, 255, 255)
    assert image.getpixel((50, 130)) == (255, 255, 255)


def test_manual_checkout_and_admin_review(tmp_path, monkeypatch):
    from PIL import Image
    qr = tmp_path / "test.png"
    Image.new("RGB", (20, 20)).save(qr)
    monkeypatch.setenv("MANUAL_WECHAT_QR_FILE", str(qr))
    s, admin, customer = commercial(tmp_path)
    t = customer["token"]
    u = s.auth(t)
    order = s.order(u, "basic", "monthly")
    oid = order["id"]
    with endpoint(s) as request:
        assert request("/api/status", t)["payment_channels"] == ["manual_wechat"]
        assert request("/api/checkout", t, {"channel":"manual_wechat", "id":oid}).startswith(b"\x89PNG")
        request("/api/payment/report", t, {"id":oid})
        assert request("/api/payment/status?id=" + oid, t)["status"] == "review"
        values = dict(id=oid, decision="approve", trade_no="TX00001234", amount_cents=5000)
        with pytest.raises(urllib.error.HTTPError):
            request("/api/payment/review", t, values)
        with pytest.raises(Forbidden):
            s.review_transfer(admin, dict(values, amount_cents=1))
        assert not s.subscription(u)
        s.review_transfer(admin, values)
        assert s.review_transfer(admin, values)["duplicate"]
        assert request("/api/payment/status?id=" + oid, t)["status"] == "paid"
        expiry = s.subscription(u)["expires"]
        second = s.order(u, "basic", "monthly")["id"]
        s.bind_checkout(u, second, "manual_wechat")
        s.report_transfer(u, second, "流水1234")
        with pytest.raises(ValueError):
            s.review_transfer(admin, dict(values, id=second))
        s.review_transfer(admin, dict(id=second, decision="reject", reason="重复流水"))
        assert s.subscription(u)["expires"] == expiry


def test_native_payment(tmp_path):
    from safety_report.enterprise_payments import NativePay
    from unittest.mock import Mock
    s, admin, customer = commercial(tmp_path)
    u = s.auth(customer["token"])
    order = s.order(u, "basic", "monthly")
    g = NativePay.__new__(NativePay)
    g.client = Mock()
    g.app, g.merchant, g.key_id = "app", "merchant", "key"
    g.client.pay.return_value = 200, '{"code_url":"weixin://wxpay/bizpayurl?pr=test"}'
    with endpoint(s, wechat=g) as request:
        assert request("/api/checkout", customer["token"], {"id":order["id"], "channel":"wechat"}).startswith(b"\x89PNG")
    headers = {"Wechatpay-Serial":"key", "Wechatpay-Timestamp":str(int(time.time()))}
    g.client.callback.return_value = None
    with pytest.raises(Forbidden):
        g.notify(s, headers, b"bad")
    detail = dict(trade_state="SUCCESS", trade_type="NATIVE", appid="app", mchid="merchant",
                  amount=dict(total=1, currency="CNY"), out_trade_no=order["id"], transaction_id="12345678")
    g.client.callback.return_value = {"event_type":"TRANSACTION.SUCCESS", "resource":detail}
    with pytest.raises(Forbidden):
        g.notify(s, headers, b"test")
    assert not s.subscription(u)
    detail["amount"]["total"] = 5000
    assert g.notify(s, headers, b"test")["paid"]
    assert g.notify(s, headers, b"test")["duplicate"]


def test_wechat_signed_http_callback(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from safety_report.enterprise_payments import NativePay

    s, _, customer = commercial(tmp_path)
    u = s.auth(customer["token"])
    order = s.order(u, "basic", "monthly")
    s.bind_checkout(u, order["id"], "wechat")
    _, key = gateway(tmp_path)
    secret = secrets.token_bytes(16).hex().encode()
    (tmp_path / "v3").write_bytes(secret)
    for k, v in dict(APP_ID="wx-test", MCH_ID="1000", PUBLIC_KEY_ID="PUB_KEY_ID_TEST",
                     PRIVATE_KEY_FILE=tmp_path / "private.pem", CERT_SERIAL="1234",
                     PUBLIC_KEY_FILE=tmp_path / "public.pem", API_V3_KEY_FILE=tmp_path / "v3",
                     NOTIFY_URL="https://test.invalid/api/payment/wechat/notify").items():
        monkeypatch.setenv("WX_" + k, str(v))
    g = NativePay()
    detail = dict(trade_state="SUCCESS", trade_type="NATIVE", appid="wx-test", mchid="1000",
                  amount=dict(total=5000, currency="CNY"), out_trade_no=order["id"], transaction_id="12345678")
    nonce = secrets.token_hex(6)
    encrypted = AESGCM(secret).encrypt(nonce.encode(), json.dumps(detail).encode(), b"transaction")
    event = dict(event_type="TRANSACTION.SUCCESS", resource_type="encrypt-resource",
                 resource=dict(algorithm="AEAD_AES_256_GCM", nonce=nonce, associated_data="transaction",
                               ciphertext=base64.b64encode(encrypted).decode()))
    body = json.dumps(event)
    now = str(int(time.time()))
    sig = key.sign(f"{now}\n{nonce}\n{body}\n".encode(), padding.PKCS1v15(), hashes.SHA256())
    headers = {"Wechatpay-Signature":base64.b64encode(sig).decode(), "Wechatpay-Nonce":nonce,
               "Wechatpay-Timestamp":now, "Wechatpay-Serial":"PUB_KEY_ID_TEST",
               "Wechatpay-Signature-Type":"WECHATPAY2-SHA256-RSA2048", "Content-Type":"application/json"}
    with ThreadingHTTPServer(("127.0.0.1", 0), handler(s, wechat=g)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/payment/wechat/notify"
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(urllib.request.Request(url, (body+" ").encode(), headers))
            assert not s.subscription(u)
            with urllib.request.urlopen(urllib.request.Request(url, body.encode(), headers)) as response:
                assert json.load(response)["code"] == "SUCCESS"
            assert s.subscription(u)
        finally:
            server.shutdown()
            thread.join()


def test_cancel_and_expire_only_unpaid_orders(tmp_path, monkeypatch):
    s, admin, customer = commercial(tmp_path)
    u = s.auth(customer["token"])
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    manual, unpaid, submitted = [s.order(u,"basic","monthly")["id"] for _ in range(3)]
    for oid in (manual, unpaid, submitted):
        s.bind_checkout(u, oid, "manual_wechat")
    s.report_transfer(u, submitted, "12:20 尾号1111")
    with pytest.raises(ValueError):
        s.cancel_order(dict(u,id="not-owner"), manual)
    s.cancel_order(u, manual)
    with pytest.raises(ValueError):
        s.report_transfer(u, manual, "12:20 尾号1111")
    with pytest.raises(ValueError):
        s.cancel_order(u, submitted)
    now += 1799
    assert s.get_order(u, unpaid)["status"] == "pending"
    now += 1
    s.expire_orders()
    assert s.get_order(u, manual)["status"] == "voided"
    assert s.get_order(u, unpaid)["status"] == "timed_out"
    assert s.get_order(u, submitted)["status"] == "review"
    with pytest.raises(ValueError):
        s.bind_checkout(u, unpaid, "manual_wechat")
    s.review_transfer(admin,dict(id=submitted, decision="approve", trade_no="ABCD1234", amount_cents=5000))
    assert s.get_order(u, submitted)["status"] == "paid"


def test_manual_checkout_without_customer_form(tmp_path):
    store, admin, customer = commercial(tmp_path)
    user = store.auth(customer["token"])
    oid = store.order(user, "basic", "monthly")["id"]
    store.bind_checkout(user, oid, "manual_alipay")
    assert not store.subscription(user)
    approval = dict(id=oid, decision="approve", trade_no="ALIPAY001", amount_cents=5000)
    with pytest.raises(Forbidden):
        store.review_transfer(user, approval)
    assert store.review_transfer(admin, approval)["paid"]
    assert store.review_transfer(admin, approval)["duplicate"]
    assert store.subscription(user)
