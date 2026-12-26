"""Integration regression with temporary encrypted stores and a controlled local completion."""

import json
import threading
from collections import defaultdict
from types import SimpleNamespace

import pytest

from safety_report.documents import tokens
from safety_report.enterprise_jobs import Jobs
from safety_report.enterprise_store import EnterpriseStore, Forbidden
from safety_report.enterprise_synthesis import PLAN, SUMMARY, section_evidence


@pytest.fixture
def draft(tmp_path, monkeypatch):
    store = EnterpriseStore(tmp_path / "realm", "internal", b"t" * 32)
    admin = store.auth(store.bootstrap()["token"])
    user = store.auth(
        store.create_user(admin, name="测试编写人员", role="employee")["token"]
    )
    data = SimpleNamespace(
        store=store,
        admin=admin,
        user=user,
        searches=[],
        calls=[],
        fail_at=set(),
        pause_at=None,
        paused=threading.Event(),
        resume=threading.Event(),
    )

    def add(name, text, **kwargs):
        did = store.ingest(
            admin, name, text.encode(), [{"text": text, "locator": "body[1]"}], **kwargs
        )["id"]
        store.approve(admin, did)
        store.grant(admin, did, user["id"], "download")
        return did

    data.add = add
    data.ids = [
        add(
            group + "组.txt",
            f"总则和适用范围由{group}组整理。风险辨识记录由{group}组汇总。",
        )
        for group in ("甲", "乙")
    ]
    original = store.search

    def local_search(*args, **kwargs):
        data.searches.append(kwargs)
        return original(*args, **{**kwargs, "semantic": False})

    monkeypatch.setattr(store, "search", local_search)

    def complete(system, payload, config, **kwargs):
        data.calls.append((system, payload))
        number = len(data.calls)
        if number == data.pause_at:
            data.paused.set()
            if not data.resume.wait(15):
                raise AssertionError("未能在章节暂存后恢复测试")
        ids = [e["id"] for e in payload["evidence"]]
        return {
            "paragraphs": [
                {
                    "text": "两组分别汇总风险辨识记录。",
                    "evidence_ids": ["unknown"] if number in data.fail_at else ids,
                }
            ],
            "missing": [],
        }

    jobs = data.jobs = Jobs(store, complete)

    def submit(task="summary_joint", **options):
        return jobs.submit(
            user,
            "compose",
            {"task": task, "ids": data.ids, "query": "风险辨识", **options},
        )["id"]

    def finish(jid, state="completed"):
        # The queue is single-worker. A sentinel waits for execution and cleanup without sleeps.
        jobs.pool.submit(lambda: None).result(timeout=15)
        operation = next(r for r in jobs.list(user) if r["id"] == jid)
        assert operation["state"] == state, operation
        return jobs.result(user, jid)

    data.submit = submit
    data.finish = finish
    try:
        yield data
    finally:
        data.resume.set()
        jobs.close()


def test_summary_checkpoint_cites_both_files_and_rechecks_old_results(draft):
    d = draft
    d.pause_at = 2
    jid = d.submit()
    assert d.paused.wait(10)
    partial = d.jobs.result(d.user, jid)
    assert partial["selected_count"] == 2 and partial["sections_total"] == len(SUMMARY)
    (first,) = partial["documents"]
    assert first["heading"] == SUMMARY[0][0] and first["paragraphs"]
    assert "source_access" not in first
    stranger = d.store.auth(
        d.store.create_user(d.admin, name="其他账号", role="employee")["token"]
    )
    with pytest.raises(Forbidden):
        d.jobs.result(stranger, jid)
    d.resume.set()
    result = d.finish(jid)
    assert result["task"] == "summary_joint"
    assert [p["heading"] for p in result["documents"]] == [
        title for title, _ in SUMMARY
    ]
    assert [s["filters"]["ids"] for s in d.searches] == [[did] for did in d.ids]
    assert len(d.calls) == len(SUMMARY)
    for part in result["documents"]:
        assert {s["source"] for s in part["sources"]} == {"甲组.txt", "乙组.txt"}
        assert {s["id"] for s in part["sources"]} == set(
            part["paragraphs"][0]["evidence_ids"]
        )
        assert all(
            s["locator"] == "body[1]" and "text" not in s for s in part["sources"]
        )
    for mode in ("qa", "preview", "deny"):
        d.store.grant(d.admin, d.ids[0], d.user["id"], mode)
        hidden = d.jobs.result(d.user, jid)
        assert all(
            p["missing"] and not p["sources"] and not p["paragraphs"]
            for p in hidden["documents"]
        )
        assert "甲组" not in json.dumps(hidden, ensure_ascii=False)


def test_joint_plan_uses_profile_and_skips_unsupported_sections(draft):
    d = draft
    jid = d.submit("plan_joint")
    result = d.finish(jid)
    assert result["task"] == "plan_joint"
    sections = result["documents"]
    assert [s["heading"] for s in sections] == [
        heading for heading, _ in PLAN["chapters"]
    ]
    assert len(d.searches) == 2 and all(
        s["report"] and s["reusable"] for s in d.searches
    )
    assert all(PLAN["guidance"] in system for system, _ in d.calls)
    assert {s["source"] for s in sections[1]["sources"]} == {"甲组.txt", "乙组.txt"}
    assert (
        sections[3]["missing"]
        and not sections[3]["paragraphs"]
        and not sections[3]["sources"]
    )
    assert not any(sections[3]["heading"] in p["question"] for _, p in d.calls)
    d.add("乙组.txt", "新版风险辨识记录。", did=d.ids[1])
    old = d.jobs.result(d.user, jid)["documents"][1]
    assert not old["sources"] and not old["paragraphs"] and old["missing"]


def test_revocation_during_composition_stops_further_work(draft):
    d = draft
    d.pause_at = 2
    jid = d.submit()
    assert d.paused.wait(10)
    d.store.grant(d.admin, d.ids[0], d.user["id"], "deny")
    d.resume.set()
    result = d.finish(jid, state="failed")
    assert len(d.calls) == 2
    assert all(
        not p["paragraphs"] and not p["sources"] and p["missing"]
        for p in result["documents"]
    )


@pytest.mark.parametrize("all_bad", [False, True])
def test_unknown_evidence_is_never_published(draft, all_bad):
    d = draft
    d.fail_at = set(range(1, len(SUMMARY) + 1)) if all_bad else {2}
    result = d.finish(d.submit(), "failed" if all_bad else "completed")
    assert len(result["documents"]) == len(SUMMARY)
    for index, part in enumerate(result["documents"], 1):
        if index in d.fail_at:
            assert not part["paragraphs"] and not part["sources"] and part["missing"]
        else:
            assert part["paragraphs"] and len(part["sources"]) == 2


def test_invalid_joint_selection_rejected_before_queueing(draft):
    for options in (
        {"ids": []},
        {"ids": ["a"]},
        {"ids": ["a", "a"]},
        {"ids": ["a", "  "]},
        {"ids": ["a", {}]},
        {"ids": [str(x) for x in range(21)]},
        {"ids": "bad"},
        {"query": "  "},
        {"query": "长" * 1001},
        {"filters": []},
    ):
        with pytest.raises(ValueError):
            draft.submit(**options)
    assert not draft.jobs.list(draft.user) and not draft.searches and not draft.calls


def test_evidence_budget_and_rotation_for_large_selection():
    candidates = [
        ({"document_id": did, "id": f"{did}:{n}"}, tokens("风险辨识"))
        for did in range(12)
        for n in range(3)
    ]
    coverage = defaultdict(int)
    for _ in range(2):
        chosen = section_evidence(candidates, "风险辨识", coverage, plan=True)
        assert len(chosen) == len({r["document_id"] for r in chosen}) == 8
        for row in chosen:
            coverage[row["document_id"]] += 1
    assert all(coverage[did] for did in range(12))


def test_plan_ignores_numbers_that_only_match_outline(draft):
    d = draft
    for group, did in zip(("甲", "乙"), d.ids):
        d.add(group + "组.txt", f"{group}组持有设备 1 台，库存 2 件，批次 4。", did=did)
    result = d.finish(d.submit("plan_joint", query="设备库存"))
    assert result["matched_count"] == 2
    assert all(
        p["missing"] and not p["paragraphs"] and not p["sources"]
        for p in result["documents"]
    )
    assert not d.calls


def test_plan_rejects_unverified_rules_and_qa_only_sources_while_counting_matches(
    draft,
):
    d = draft
    did = d.add(
        "未核验规则.txt",
        "风险辨识记录。",
        classification="public_regulation",
        metadata={"validity_status": "unknown"},
    )
    d.store.grant(d.admin, d.ids[1], d.user["id"], "qa")
    result = d.finish(d.submit("plan_joint", ids=[*d.ids, did]))
    assert result["matched_count"] == 1 and result["selected_count"] == 3
    assert d.calls
    for _, request in d.calls:
        assert {s["source"] for s in request["evidence"]} == {"甲组.txt"}


def test_cancellation_preserves_only_finished_sections(draft):
    d = draft
    d.pause_at = 2
    jid = d.submit()
    assert d.paused.wait(10)
    saved = d.jobs.result(d.user, jid)
    d.jobs.cancel(d.user, jid)
    d.resume.set()
    result = d.finish(jid, "cancelled")
    assert result == saved and len(result["documents"]) == 1
    assert len(d.calls) == 2


def test_table_caption_rank_is_local_to_file_and_revision():
    def candidate(did, rev, pos, text):
        return (
            {
                "document_id": did,
                "document_revision": rev,
                "locator": f"body[{pos}]",
                "text": text,
            },
            tokens(text),
        )

    caption = candidate("a", 2, 5, "表 2 主要原辅材料一览")
    rows = [
        caption,
        candidate("a", 2, 6, "序号 | 名称 | 单位\n1 | 橡胶 | t/a"),
        candidate("a", 1, 6, "序号 | 姓名 | 职务"),
        candidate("b", 2, 6, "序号 | 设备 | 型号"),
    ]
    evidence = section_evidence(rows, "原辅材料", defaultdict(int), False)
    assert evidence == [rows[1][0], caption[0]]


def test_model_aliases_stay_out_of_joint_prose():
    from safety_report.enterprise_synthesis import _document_references

    rows = [{"id": "a", "text": "设备 E4"}, {"id": "b", "text": "材料"}]
    assert _document_references("E1中的设备 E4", rows, ["a"]) == "所引资料中的设备 E4"
    with pytest.raises(ValueError):
        _document_references("E2的设备", rows, ["a"])
    assert _document_references("E2中缺失", rows) == "相关资料中缺失"


def test_name_cross_check_uses_original_labels_and_no_model(draft):
    d = draft
    a = d.add("联络资料.txt", "设备检查单：空气压缩机、通风机、冷却机")
    b = d.add(
        "设备清单.txt",
        "序号 | 设备名称 | 单位\n1 | 空气压缩机 | 台\n2 | 通风机 | 台\n3 | 冷却机组 | 套",
    )
    result = d.finish(
        d.submit(ids=[a, b], query="核对设备检查单和设备清单中列出的名称")
    )
    assert result["method"] == "exact_names" and not d.calls
    last = result["documents"][-1]
    assert {s["id"].split(":")[0] for s in last["sources"]} == {a, b}
    assert "空气压缩机、通风机" in last["paragraphs"][0]["text"]
    assert (
        "冷却机" in last["missing"][0] and "冷却机" not in last["paragraphs"][0]["text"]
    )


def test_name_check_defers_open_or_ambiguous_requests():
    from safety_report.enterprise_checklist import compare_names

    ref = {
        "id": "a:1:1",
        "document_id": "a",
        "text": "借用器材：摄影机、摄像机",
        "library": "internal",
    }
    tab = {
        "id": "b:1:1",
        "document_id": "b",
        "text": "名称 | 单位\n摄影机 | 台\n摄像机 | 台",
        "library": "internal",
    }
    assert compare_names("核对借用器材清单", [ref, tab])
    assert not compare_names("核对借用器材清单数量", [ref, tab])
    assert not compare_names("核对借用器材清单", [ref, tab, ref])
    assert not compare_names("核对借用器材清单", [ref, {**tab, "library": "public"}])
    assert not compare_names("核对借用器材清单", [ref, {**tab, "document_id": "a"}])
