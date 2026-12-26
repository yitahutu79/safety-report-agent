"""Technical fixtures for per-account, per-revision emergency plan links."""
import pytest
from safety_report.enterprise_store import EnterpriseStore


@pytest.fixture
def library(tmp_path):
    store = EnterpriseStore(tmp_path / "store", "internal", b"s" * 32)
    admin = store.auth(store.bootstrap()["token"])

    def add(name, text, approved=True, **options):
        did = store.ingest(admin, name, text.encode(), [{"text": text, "locator": "page[3]"}], **options)["id"]
        if approved:
            store.approve(admin, did)
        return did

    law = add("测试规定.txt", "有限空间、触电。", classification="public_regulation")
    return store, admin, law, add


def test_multiple_scenarios_prioritize_current_body_over_title(library):
    store, admin, law, add = library
    titles = [add(f"有限空间预案{n}.pdf", "通用") for n in range(6)]
    plan = add("综合应急预案.pdf", "受限空间\n有限空间处置\n触电处置")
    add("现场记录.pdf", "有限空间")
    add("历史应急预案.pdf", "有限空间", approved=False)
    space, electric = store.reading_guide(admin, law)["emergency_matches"]
    assert len(space["documents"]) == 5
    assert space["documents"][0] == {
        "id": plan, "revision": 1, "name": "综合应急预案.pdf", "match_type": "body",
        "locator": "page[3]", "keyword": "有限空间", "excerpt": "有限空间处置",
    }
    assert all(d["id"] in titles and d["match_type"] == "title" for d in space["documents"][1:])
    assert [d["excerpt"] for d in electric["documents"]] == ["触电处置"]
    assert "documents" not in store.document_metadata(admin, law)["emergency_matches"][0]

    add("综合应急预案.pdf", "带电作业处置", did=plan, approved=False)
    assert not store.reading_guide(admin, law)["emergency_matches"][1]["documents"]
    store.approve(admin, plan)
    item, = store.reading_guide(admin, law)["emergency_matches"][1]["documents"]
    assert item["revision"] == 2 and item["keyword"] == "带电作业"


def test_preview_can_only_match_title_and_qa_is_never_linked(library):
    store, admin, law, add = library
    user = store.auth(store.create_user(admin, name="测试员工", role="employee")["token"])
    store.grant(admin, law, user["id"], "download")
    pid = add("有限空间事故现场处置方案.pdf", "有限空间处置\n触电处置")
    for permission in ("download", "preview", "qa", "deny"):
        store.grant(admin, pid, user["id"], permission)
        space, electric = store.reading_guide(user, law)["emergency_matches"]
        if permission == "download":
            assert electric["documents"][0]["excerpt"] == "触电处置"
        else:
            assert not electric["documents"]
            if permission == "preview":
                item, = space["documents"]
                assert item["match_type"] == "title" and item["locator"] == "文件名" and not item["excerpt"]
            else:
                assert not space["documents"]


def test_revocation_during_match_suppresses_snippet(library, monkeypatch):
    store, admin, law, add = library
    user = store.auth(store.create_user(admin, name="员工", role="employee")["token"])
    plan = add("综合应急预案.pdf", "受限空间")
    for did in [law, plan]:
        store.grant(admin, did, user["id"], "download")
    original = store.revision

    def revoke(user, did, *args):
        chunks = original(user, did, *args)
        store.grant(admin, plan, user["id"], "preview")
        return chunks

    monkeypatch.setattr(store, "revision", revoke)
    assert not store.reading_guide(user, law)["emergency_matches"][0]["documents"]


def test_approved_scan_in_plan_subcategory_is_matched_only_by_its_own_words(library):
    store, admin, law, add = library
    parent = store.save_category(admin, "应急预案")["id"]
    child = store.save_category(admin, "有限空间", parent)["id"]
    scan = add("扫描件.pdf", "带电作业处置")
    store.change_documents(admin, [scan], "category", child)
    space, electric = store.reading_guide(admin, law)["emergency_matches"]
    assert not space["documents"]
    item, = electric["documents"]
    assert item["id"] == scan and item["match_type"] == "body" and item["keyword"] == "带电作业"
