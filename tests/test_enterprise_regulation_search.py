"""Contract and scope of the unified search. No live services are used."""
import hashlib
import json
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest

import safety_report.enterprise_regulation_search as discovery
from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_store import EnterpriseStore


@pytest.fixture
def library(tmp_path):
    store = EnterpriseStore(tmp_path, "internal", b"g" * 32)
    return store, store.auth(store.bootstrap()["token"])


def add(store, user, name, body, url="", classification="public_regulation", approved=True):
    item = store.ingest(user, name, body.encode(), [{"text": body}],
                        classification=classification, metadata={"source_url": url})
    if approved:
        store.approve(user, item["id"])
    return item["id"]


def test_local_search_only_uses_visible_approved_public_material(library, monkeypatch):
    store, admin = library
    monkeypatch.setattr(discovery, "_online", lambda _: pytest.fail("不应联网"))
    url = "https://www.mem.gov.cn/test.html"
    cid = add(store, admin, "台账.docx", "福建省隐患定期检查内容", url)
    add(store, admin, "内网专用福建省隐患.txt", "福建省隐患", classification="internal")
    add(store, admin, "待审核福建省隐患.txt", "福建省隐患", approved=False)
    trashed = add(store, admin, "回收站福建省隐患.txt", "福建省隐患")
    store.change_documents(admin, [trashed], "delete")
    store.save_feed(admin, "福建省隐患定期检查", url)
    result = discovery.search_regulations(store, admin, "福建省 隐患")
    assert not result["online"] and not result["search_links"]
    assert len(result["results"]) == 1
    item = result["results"][0]
    assert item["origin"] == "library" and item["document_id"] == cid
    assert item["url"] == url and item["subscribed"]
    assert "定期检查" in item["summary"]
    assert discovery.search_regulations(store, admin, "台账")["results"][0]["document_id"] == cid
    staff = store.auth(store.create_user(admin, name="职员", role="employee")["token"])
    with pytest.raises(Forbidden):
        discovery.search_regulations(store, staff, "台账", online=True)
    for flag in ("false", "true", 1, None, {}):
        with pytest.raises(ValueError):
            discovery.search_regulations(store, admin, "台账", online=flag)
    for query in (None, [], "  ", "公开\n资料", "？", "甲" * 161):
        with pytest.raises(ValueError):
            discovery.search_regulations(store, admin, query, online=True)


def test_cached_standard_catalog_hits_are_local_and_carry_status(library):
    store, admin = library
    url = "https://std.samr.gov.cn/gb/"
    fid = store.save_feed(admin, "标准线索", url, kind="standard_catalog")["id"]
    data = ('<ul id="ul_1_2"><li>最近废止</li></ul><div class="1_2_div">'
            '<a href="gb/search/gbDetailed?id=abc">GB 12345-2020 检测仪器</a></div>').encode()
    store.save_standard_catalog_snapshot(fid, dict(url=url, at=1, raw=data,
                                                 sha256=hashlib.sha256(data).hexdigest()))
    result = discovery.search_regulations(store, admin, "GB 12345—2020")
    assert len(result["results"]) == 1
    assert result["results"][0]["kind"] == "standard_catalog"
    assert result["results"][0]["validity_status"] == "repealed"


def test_online_has_only_user_terms_and_verified_links(library, monkeypatch):
    store, admin = library
    add(store, admin, "私人记录.txt", "不准发送内部段落", classification="internal")
    term = "山东省 安全生产条例"
    requests = []
    url = "https://www.gov.cn/zhengce/abc.htm"
    other = "https://yjglj.gz.gov.cn/zwgk/zcwj/flfg/"
    rows = [
        {"title": "<em>山东省</em>安全生产条例", "url": url, "summary": "公开<em>摘要</em>"},
        {"title": "山东省安全生产条例", "url": url + "#article"},
        {"title": "山东省安全生产条例", "url": url + "?duplicate"},
        {"title": "其他地方安全生产条例", "url": other},
        {"title": "山东省安全生产条例", "url": "https://www.gov.cn.invalid/"},
    ]

    def fetch(target, **options):
        requests.append((target, options))
        payload = {"code": 200, "searchVO": {"catMap": {"gongwen": {"listVO": rows}}}}
        return {"raw": json.dumps(payload).encode()}

    def web(q, **options):
        assert q == term
        assert set(options["backends"]) == {"duckduckgo", "yahoo"}
        return [dict(title="山东省安全生产条例配套文件", href=link) for link in [
            "http://www.shandong.gov.cn/test.pdf", "https://test.invalid/",
            "https://user@www.shandong.gov.cn/", "javascript:alert(1)",
            "https://www.gov.cn:444/file", "https://www.gov.cn\\@test.gov.cn/a"]]

    monkeypatch.setattr(discovery, "fetch_official", fetch)
    monkeypatch.setattr(discovery.public_research, "search", web)
    result = discovery.search_regulations(store, admin, term, online=True)
    assert not result["warnings"]
    assert [r["url"] for r in result["results"]] == [url, "https://www.shandong.gov.cn/test.pdf"]
    assert result["results"][0]["summary"] == "公开摘要"
    assert parse_qs(urlsplit(result["search_links"][0]["url"]).query)["q"] == [term]
    assert len(requests) == 1 and requests[0][1]["json_response"]
    parsed = urlsplit(requests[0][0])
    assert parsed.hostname == "sousuo.www.gov.cn"
    assert parse_qs(parsed.query) == {"q": [term], "t": ["zhengcelibrary"], "p": ["0"], "n": ["10"]}
    assert all(term not in r["target"] for r in store.audit_export(admin)["rows"])


def test_timeout_and_uninstalled_optional_provider_do_not_hide_local_results(library, monkeypatch):
    store, admin = library
    gate = Event()
    monkeypatch.setattr(discovery, "SEARCH_TIMEOUT", 0.2)
    monkeypatch.setattr(discovery, "_government", lambda _: gate.wait(2))

    def unavailable(_):
        raise ModuleNotFoundError("ddgs")

    monkeypatch.setattr(discovery, "_web", unavailable)
    try:
        result = discovery.search_regulations(store, admin, "工贸企业重大事故隐患判定标准", online=True)
    finally:
        gate.set()
    assert result["results"][0]["origin"] == "directory"
    assert any("超时" in s for s in result["warnings"])
    assert any("未安装" in s for s in result["warnings"])
    assert result["search_links"]


def test_optional_ddgs_never_falls_back_to_unspecified_engines(monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    client = Mock()
    client.return_value.text.return_value = []
    engines = {"text": {"unlisted": object()}}
    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=client))
    monkeypatch.setitem(sys.modules, "ddgs.engines", SimpleNamespace(ENGINES=engines))
    with pytest.raises(ImportError):
        discovery._web("地方性法规")
    client.assert_not_called()
    engines["text"]["yahoo"] = object()
    assert discovery._web("地方性法规") == []
    client.return_value.text.assert_called_once_with("地方性法规 site:gov.cn", max_results=6, backend="yahoo")
