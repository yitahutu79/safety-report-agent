"""Monthly assignments from synthetic internal records, independent of a reader."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from safety_report.qa_followup import period_evidence
from safety_report.qa_period import period_answer

QUESTION = (
    "请按月结算，西区 RT-84 和 RT-48 这两件返修过滤器各计入哪个月？"
    "列出各自复检签收日期、时分、结论和划分依据。"
)
RULE = (
    "初检合格的过滤器均计入六月。返修件以复检签收时间为准，"
    "6月23日16时30分及此前签收合格的计入六月，此后签收合格的归入七月。"
    "未通过复检的暂不计量。"
)
ROWS = [
    ["物料编号", "位置", "品名", "签收时间", "结论"],
    ["RT-840", "西区", "过滤器", "6月23日 16:31", "合格"],
    ["RT-48", "西区", "过滤器", "6月23日 16:31", "合格"],
    ["RT-84", "西区", "过滤器", "6月23日 16:30", "合格"],
]


def _evidence(rows=ROWS, rule=RULE):
    def record(uid, source, kind, text, role):
        return {
            "id": f"{uid}:2:5",
            "document_id": uid,
            "document_revision": 2,
            "sha256": uid * 64,
            "source": source,
            "library": "internal",
            "kind": kind,
            "locator": "body[5]",
            "text": text,
            "qa_followup": role,
        }

    original = "\n".join(" | ".join(row) for row in rows)
    table = record("a", "返修复检签收明细.docx", "table", original, "event")
    table.update(table_rows=deepcopy(rows), raw_text=original)
    return [table, record("b", "入账约定.docx", "paragraph", rule, "period")]


@pytest.mark.parametrize("swap", [False, True])
def test_inclusive_minute_and_swapped_times_preserve_each_objects_sources(swap):
    rows = deepcopy(ROWS)
    if swap:
        rows[2][3], rows[3][3] = rows[3][3], rows[2][3]
    table, rule = _evidence(rows)
    evidence = [rule, table]
    original = deepcopy(evidence)
    answer = period_answer(QUESTION, evidence)
    assert answer["sources"] == [table, rule] and answer["missing"] == []
    assert evidence == original
    first, second, basis = answer["paragraphs"]
    assert first["text"].startswith("RT-84于") and second["text"].startswith("RT-48于")
    early, late = (second, first) if swap else (first, second)
    assert "16:30" in early["text"] and "计入六月" in early["text"]
    assert "16:31" in late["text"] and "计入七月" in late["text"]
    for item in (early, late):
        assert "合格" in item["text"]
        assert item["evidence_ids"] == [table["id"], rule["id"]]
    assert "16:30" in basis["text"] and "该时刻或之前归六月" in basis["text"]
    assert "之后归七月" in basis["text"] and basis["evidence_ids"] == [rule["id"]]


def test_real_project_join_and_independent_months_with_reordered_columns():
    question = "TK-38计入哪个月？请列出入库时间和结果。"
    rows = [["结果", "入库时间", "工单编号"], ["通过", "2025年2月26日 09:00", "TK-38"]]
    rule = "按入库时间，2025年2月25日12:00及以前通过的计入2月，之后通过的转入3月。"
    table, paragraph = _evidence(rows, rule)
    table["source"] = "入库记录.docx"
    header = "车间照明工程 · 项目编号 ZX-741 / 清单"
    pool = []
    for row in (table, paragraph):
        row.pop("qa_followup")
        pool.append(
            dict(
                row,
                id=row["id"] + "-title",
                locator="body[1]",
                kind="paragraph",
                text=header,
                table_rows=None,
                raw_text=header,
            )
        )
        pool.append(row)
    hits = period_evidence(question, pool, [table], 8, {})
    result = period_answer(question, hits)
    assert "2025年02月26日 09:00" in result["paragraphs"][0]["text"]
    assert "计入3月" in result["paragraphs"][0]["text"]
    pool[2]["text"] = header.replace("ZX-741", "ZX-742")
    assert (
        period_answer(question, period_evidence(question, pool, [table], 8, {})) is None
    )


@pytest.mark.parametrize(
    "query",
    [
        QUESTION + "再算一下结算金额。",
        QUESTION + "单价和数量呢？",
        QUESTION + "返修的原因是什么？",
        QUESTION.replace("返修过滤器", "返修风机"),
        QUESTION.replace("两件", "三件"),
        QUESTION.replace("西区", "东区"),
        QUESTION.replace("RT-48", "RT-84"),
        QUESTION.replace("RT-84", "RT-8"),
        QUESTION.replace("复检签收", "初检签收"),
        "仅按签收明细，" + QUESTION,
        "复检签收时间和结论是什么？",
    ],
)
def test_other_intents_and_unsupported_qualifiers_defer(query):
    assert period_answer(query, _evidence()) is None


@pytest.mark.parametrize(
    "old,new",
    [
        ("及此前", "之前"),
        ("及此前", "及此后"),
        ("归入七月", "归入五月"),
        ("归入七月", "计入六月"),
        ("6月23日", "6月31日"),
        ("16时30分", "25时00分"),
        ("16时30分", ""),
        ("复检签收", "初检签收"),
        ("暂不计量", "仍计入六月"),
        ("暂不计量", "暂不计量。另有例外"),
    ],
)
def test_no_boundary_guess_or_exceptions(old, new):
    assert period_answer(QUESTION, _evidence(rule=RULE.replace(old, new))) is None


@pytest.mark.parametrize(
    "value",
    [
        "6月23日",
        "6月23日 16:70",
        "6月23日 16:3",
        "6月31日 16:00",
        "7月1日 12:00",
        "2025年6月23日 16:30",
        "预计6月23日 16:30",
    ],
)
def test_unusable_event_time(value):
    rows = deepcopy(ROWS)
    rows[2][3] = value
    assert period_answer(QUESTION, _evidence(rows)) is None


@pytest.mark.parametrize(
    "status", ["暂未通过", "不合格", "待复检", "撤销", "", "合格但暂缓"]
)
def test_unapproved_event_never_assigned(status):
    rows = deepcopy(ROWS)
    rows[2][4] = status
    assert period_answer(QUESTION, _evidence(rows)) is None


@pytest.mark.parametrize("role", [0, 1])
@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"source": "其他记录.pdf"},
        {"locator": "page[1]"},
        {"document_revision": None},
        {"sha256": ""},
        {"offset": 15},
        {"table_overflow": True},
        {"qa_followup": None},
        {"article_label": "第一条"},
        {"raw_text": "不同的原始记录"},
    ],
)
def test_untrusted_or_partial_inputs_do_not_compute(role, change):
    evidence = _evidence()
    evidence[role].update(change)
    assert period_answer(QUESTION, evidence) is None


def test_duplicate_events_alternative_rules_and_mixed_revisions_defer():
    assert period_answer(QUESTION, _evidence([*ROWS, ROWS[-1]])) is None
    table, rule = _evidence()
    for conflict in (
        dict(rule, id="other", text=RULE.replace("16时", "17时")),
        dict(rule, id="other", qa_followup=None, document_revision=3, text="另一版。"),
        dict(table, id="other", qa_followup=None),
    ):
        assert period_answer(QUESTION, [table, rule, conflict]) is None


@pytest.mark.parametrize(
    "index,cell,value",
    [
        (0, 3, "预计签收时间"),
        (0, 0, "日期"),
        (3, 2, "水泵"),
        (3, 1, "南区"),
        (2, 0, "RT-4 8"),
        (3, 0, "RT-84、RT-85"),
    ],
)
def test_fields_must_bind_to_one_matching_record(index, cell, value):
    rows = deepcopy(ROWS)
    rows[index][cell] = value
    assert period_answer(QUESTION, _evidence(rows)) is None


def test_enterprise_rechecks_access_to_both_files_and_returns_only_metadata(
    monkeypatch,
):
    from safety_report.enterprise_qa import answer_question
    from safety_report.enterprise_security import Forbidden

    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    store = Mock()
    store.source_available.return_value = True
    store.can_read_text.return_value = False
    evidence = _evidence()

    def ask():
        return answer_question(
            QUESTION,
            evidence,
            {},
            store=store,
            user={"id": "user"},
            complete=lambda *args, **kwargs: pytest.fail("unexpected model call"),
        )

    result = ask()
    assert len(result["paragraphs"]) == 3
    assert {s["id"] for s in result["sources"]} == {row["id"] for row in evidence}
    assert all("text" not in s and "table_rows" not in s for s in result["sources"])
    store.source_available.side_effect = [True, False]
    with pytest.raises(Forbidden):
        ask()
