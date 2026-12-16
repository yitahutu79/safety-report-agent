import json, time, threading, urllib.request, urllib.error
import pytest
from safety_report.enterprise_store import EnterpriseStore, Forbidden, private_model_url
from safety_report.enterprise_server import handler
from http.server import ThreadingHTTPServer


@pytest.fixture
def realms(tmp_path):
    internal = EnterpriseStore(tmp_path / "internal", "internal", b"i" * 32)
    commercial = EnterpriseStore(tmp_path / "commercial", "commercial", b"c" * 32)
    a = internal.bootstrap()
    b = commercial.bootstrap()
    return internal, internal.auth(a["token"]), commercial, commercial.auth(b["token"])


def put(s, a, text="公司专有工艺参数 甲苯", **kw):
    d = s.ingest(
        a,
        "真实资料.txt",
        text.encode(),
        [{"text": text, "locator": "paragraph[1]"}],
        **kw,
    )
    s.approve(a, d["id"])
    return d["id"]


def test_physical_realm_key_and_external_isolation(realms):
    s, a, t, b = realms
    did = put(s, a)
    with pytest.raises(ValueError):
        EnterpriseStore(s.root, "commercial", b"i" * 32)
    with pytest.raises(ValueError):
        EnterpriseStore(s.root, "internal", b"x" * 32)
    with pytest.raises(Forbidden):
        put(t, b, classification="internal")
    assert t.catalog(b) == []
    with pytest.raises(Forbidden):
        t.revision(b, did, download=True)
    assert not list(t.blobs.iterdir())
    assert s.db != t.db and s.index != t.index


def test_acl_before_search_download_and_qa(realms):
    s, a, _, _ = realms
    did = put(s, a)
    token = s.create_user(a, name="员工", role="employee")["token"]
    u = s.auth(token)
    for mode in ["deny", "preview", "download", "qa"]:
        s.grant(a, did, u["id"], mode)
        search = s.search(u, "甲苯", semantic=False)["results"]
        qa = s.search(u, "甲苯", qa=True, semantic=False)["results"]
        assert bool(search) == (mode in {"preview", "download"})
        assert bool(qa) == (mode in {"qa", "download"})
        if mode == "preview":
            assert all("text" not in hit for hit in search)
            with pytest.raises(Forbidden):
                s.revision(u, did)
        if mode != "download":
            with pytest.raises(Forbidden):
                s.revision(u, did, download=True)
        if mode in {"deny", "qa"}:
            assert s.catalog(u) == []
            with pytest.raises(Forbidden):
                s.revision(u, did)
    s.set_account(a, u["id"], disabled=True)
    with pytest.raises(Forbidden):
        s.auth(token)


def test_encryption_version_history_and_rollback(realms):
    s, a, _, _ = realms
    did = put(s, a)
    assert "公司专有工艺参数".encode() not in s.db.read_bytes()
    assert "公司专有工艺参数".encode() not in next(s.blobs.iterdir()).read_bytes()
    s.ingest(
        a,
        "真实资料.txt",
        b"new",
        [{"text": "新修订", "locator": "paragraph[1]"}],
        did=did,
    )
    assert len(s.history(a, did)) == 2
    restored = s.rollback(a, did, 1)
    assert restored["revision"] == 3 and restored["status"] == "draft"
    assert s.revision(a, did, download=True).decode().startswith("公司专有")


def test_expiry_department_admin_and_public_approval(realms):
    s, a, t, b = realms
    d = put(s, a, department="A")
    manager = s.auth(
        s.create_user(a, name="部门B", role="department_admin", department="B")["token"]
    )
    with pytest.raises(Forbidden):
        s.grant(manager, d, manager["id"], "download")
    key = t.create_user(b, name="客户", role="customer", expires=time.time() + 100)[
        "token"
    ]
    u = t.auth(key)
    doc = t.ingest(
        b,
        "公开法规.txt",
        b"public",
        [{"text": "公开条款"}],
        classification="public_regulation",
        metadata={
            "source_url": "https://www.mem.gov.cn/test",
            "source_attestation": t.public_attestation(
                b"public", "https://www.mem.gov.cn/test"
            ),
        },
    )
    assert t.catalog(u) == []
    t.approve(b, doc["id"])
    assert len(t.catalog(u)) == 1
    t.set_account(b, u["id"], expires=time.time() - 1)
    with pytest.raises(Forbidden):
        t.auth(key)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.deepseek.com",
        "https://8.8.8.8/v1",
        "http://169.254.169.254",
        "http://127.0.0.1@evil.test",
        "file:///tmp",
        "https://example.com/v1",
    ],
)
def test_public_model_blocked(url):
    with pytest.raises(ValueError):
        private_model_url(url)


def test_inner_model_allowed():
    assert private_model_url("http://127.0.0.1:11434/v1").endswith("/v1")


def test_http_external_cannot_use_internal_ids_or_legacy_routes(realms):
    s, a, t, b = realms
    did = put(s, a)
    token = t.create_user(b, name="客户", role="customer", expires=time.time() + 100)[
        "token"
    ]
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(t))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for path, code in [
            (f"/api/download?id={did}", 403),
            ("/api/projects", 404),
            ("/api/users", 403),
            ("/api/audit", 403),
        ]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}" + path,
                headers={"Authorization": "Bearer " + token},
            )
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req)
            assert exc.value.code == code
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert any(r["outcome"] == "denied" for r in t.logs(b))


def test_commercial_source_whitelist_and_default_deny(realms):
    _, _, s, a = realms
    for source in [
        "",
        "http://www.mem.gov.cn/x",
        "https://www.mem.gov.cn.evil.test/x",
        "https://evil.test",
    ]:
        with pytest.raises(ValueError):
            s.ingest(
                a,
                "法规.txt",
                b"x",
                [{"text": "x"}],
                classification="public_regulation",
                metadata={"source_url": source},
            )
    assert s.catalog(a) == []


def test_credentials_not_shared_between_realms(realms):
    s, a, t, b = realms
    key = s.create_user(a, name="内部账号", role="employee")["token"]
    with pytest.raises(Forbidden):
        t.auth(key)


def test_revoked_download_and_department_cannot_escalate(realms):
    s, a, _, _ = realms
    did = put(s, a, department="A")
    created = s.create_user(a, name="A员工", role="employee", department="A")
    u = s.auth(created["token"])
    manager = s.auth(
        s.create_user(a, name="A主管", role="department_admin", department="A")["token"]
    )
    s.grant(manager, did, u["id"], "download")
    assert s.revision(u, did, download=True)
    s.grant(manager, did, u["id"], "deny")
    with pytest.raises(Forbidden):
        s.revision(u, did, download=True)
    with pytest.raises(Forbidden):
        s.create_user(manager, name="提权", role="superadmin")


def test_qa_only_response_has_no_debug_evidence_or_raw_sources(realms, monkeypatch):
    from safety_report import enterprise_server as module

    s, a, _, _ = realms
    did = put(s, a, text="RAW_ORIGINAL_SENTINEL 甲苯")
    key = s.create_user(a, name="问答员工", role="employee")["token"]
    u = s.auth(key)
    s.grant(a, did, u["id"], "qa")
    original = s.search
    monkeypatch.setattr(
        s, "search", lambda u, q, qa=False: original(u, q, qa=qa, semantic=False)
    )

    def completion(*args):
        return lambda system, payload, config, **kw: {
            "paragraphs": [
                {
                    "text": "资料涉及甲苯，需专业核对",
                    "evidence_ids": [payload["evidence"][0]["id"]],
                }
            ],
            "missing": [],
        }

    monkeypatch.setattr(module, "local_completion", completion)
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), handler(s, "http://127.0.0.1:11434/v1", "local")
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/ask",
            data=json.dumps({"query": "甲苯"}).encode(),
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req) as r:
            raw = r.read().decode()
            data = json.loads(raw)
        assert "sent_evidence" not in data and "RAW_ORIGINAL_SENTINEL" not in raw
        assert data["sources"] and "text" not in data["sources"][0]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
