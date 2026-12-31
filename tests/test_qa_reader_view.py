import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from safety_report.enterprise_qa import answer_question
from safety_report.qa_adaptive import select_project
from safety_report.qa_reader_view import reader_view, reading_task
from tools.qa_online_reader import _payload

QUESTION = "只看交付量，甲乙组各有多少件？合计多少？"


def row(**extra):
    return dict(
        {
            "source": "出货记录.docx",
            "locator": "body[1]",
            "id": "opaque",
            "kind": "table",
            "table_simple": True,
            "table_rows": [["组别", "件数"], ["甲", "3"], ["乙", "5"]],
            "table_start_row": 2,
            "text": "组别 | 件数\n甲 | 3\n乙 | 5",
            "library": "internal",
            "corpus": "project",
            "document_id": "d",
            "document_revision": 1,
            "sha256": "digest",
        },
        **extra,
    )


@pytest.fixture
def adaptive(monkeypatch):
    for option in ("STRUCTURED_REVIEW", "PLANNER", "ADAPTIVE"):
        monkeypatch.setenv("ANSHE_QA_" + option, "1")
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    for key in ("TABLE_VIEW", "REWRITE"):
        monkeypatch.delenv("ANSHE_QA_" + key, raising=False)


def test_question_is_lossless_and_subqueries_distinct():
    q = "根据《合同（甲，乙）》和“备用，A”单，不含退款，若超过1,200元，分别有几笔？合计多少？为什么？"
    task = reading_task(q)
    assert "".join(s["原句"] for s in task) == q
    assert len(task) == 6
    assert "限定" in task[1]["核对"]
    assert "假设" in task[2]["核对"]
    assert "对照" in task[3]["核对"]
    assert "合计" in task[4]["核对"]
    assert "依据" in task[5]["核对"]


@pytest.mark.parametrize(
    "question", ["", "甲" * 501, "《甲，乙", "甲，”", "数额。" * 13]
)
def test_unsafe_split_keeps_only_the_original_question(question):
    assert reading_task(question) is None


@pytest.mark.parametrize(
    "q,source,ok",
    [
        ("只看申请量，不管库存够不够，合计多少件？", "物品登记.docx", True),
        ("仅看销售金额，多少元？", "账单.docx", True),
        ("只看申请量，总数多少？", "申请量汇总.docx", False),
        ("只看本表产量，多少？", "出货记录.docx", False),
        ("只看申请量，只用收据。", "出货记录.docx", False),
        ("只看申请量单，多少？", "出货记录.docx", False),
        ("只看《申请量》，多少？", "出货记录.docx", False),
    ],
)
def test_source_filter_survives_metric_interpretation(adaptive, q, source, ok):
    pool = [row(source=source)]
    assert (select_project(q, pool, pool, ["d"], {}) is not None) == ok


@pytest.mark.parametrize(
    "tables,rewrite", [(False, False), (False, True), (True, False), (True, True)]
)
def test_project_reader_only_and_grounding_uses_originals(
    adaptive, monkeypatch, tables, rewrite
):
    monkeypatch.setenv("ANSHE_QA_TABLE_VIEW", str(int(tables)))
    monkeypatch.setenv("ANSHE_QA_REWRITE", str(int(rewrite)))
    pool = [row()]
    before = deepcopy(pool)
    project = select_project(QUESTION, pool, pool, ["d"], {})
    captured = []

    def complete(system, payload, config, **kwargs):
        captured.append(payload)
        assert QUESTION not in system
        assert ("reading_task" in system) is rewrite
        return {
            "paragraphs": [{"text": "合计为3+5=8件。", "evidence_ids": ["opaque"]}],
            "missing": [],
        }

    result = answer_question(
        QUESTION, project, {}, store=Mock(), user={"id": "u"}, complete=complete
    )
    assert captured
    for msg in captured:
        assert msg["question"] == QUESTION
        assert ("reading_task" in msg) is rewrite
        assert ("组别=甲" in msg["evidence"][0]["text"]) is tables
    assert pool == before and project.window[0]["text"] == before[0]["text"]
    assert result["paragraphs"][0]["evidence_ids"] == ["opaque"]
    assert result["sources"][0]["locator"] == before[0]["locator"]
    assert "text" not in result["sources"][0]


def test_budget_preserves_all_original_blocks(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_TABLE_VIEW", "1")
    monkeypatch.setenv("ANSHE_QA_REWRITE", "1")
    r = row()
    r["table_rows"] = [["名称", "交付部门"]] + [["甲", "乙"]] * 300
    r["text"] = "\n".join(" | ".join(line) for line in r["table_rows"])
    rows = [r] + [
        row(id=str(i), kind="paragraph", text="相同", source="字" * 60 + ".docx")
        for i in range(36)
    ]
    p = {"question": QUESTION, "evidence": rows}
    before = deepcopy(p)
    sys, msg = reader_view("sys", p, {v["id"]: v for v in rows})
    assert sys == "sys" and msg == before and p == before


def test_only_local_tasks_of_pinned_question_can_be_forwarded():
    p = {
        "question": QUESTION,
        "reading_task": reading_task(QUESTION),
        "evidence": [row()],
    }
    args = ({QUESTION}, {row()["source"]})
    wire, aliases = _payload(p, *args, full_context=True)
    assert json.loads(wire)["reading_task"] == reading_task(QUESTION)
    assert aliases == {"E1": "opaque"}
    with pytest.raises(ValueError):
        _payload(p, *args)
    p["reading_task"][0]["原句"] = "额外数据"
    with pytest.raises(ValueError):
        _payload(p, *args, full_context=True)


def table(i, columns, *data):
    values = [columns, *data]
    return row(
        id=f"d:1:{i}",
        locator=f"body[{i}]",
        table_rows=values,
        text="\n".join(" | ".join(r) for r in values),
    )


def test_reading_links_are_bound_to_exact_rows_and_wire(adaptive, monkeypatch):
    q = "只看青玉，实际到货多少件？"
    group = table(
        0, ["批号", "品类"], ["P11", "青玉"], ["P12", "白瓷"], ["P13", "青玉"]
    )
    ledger = table(1, ["批号", "件数"], ["P11", "5"], ["P12", "4"], ["P13", "8"])
    pool = [group, ledger]
    assert select_project(q, pool, pool, ["d"], {}).window.full
    monkeypatch.setenv("ANSHE_QA_TABLE_VIEW", "1")
    monkeypatch.setenv("ANSHE_QA_REWRITE", "1")
    _, msg = reader_view(
        "system", {"question": q, "evidence": pool}, {r["id"]: r for r in pool}
    )
    links = [
        {
            "表": "E1",
            "匹配": "品类=青玉",
            "列": "批号",
            "值": ["P11", "P13"],
            "同名列所在表": ["E2"],
        }
    ]
    assert msg["reading_links"] == links
    assert "P12" in msg["evidence"][1]["text"]
    settings = ({q}, {ledger["source"]})
    text, _ = _payload(msg, *settings, full_context=True)
    assert json.loads(text)["reading_links"] == links
    msg["reading_links"][0]["值"].append("P12")
    with pytest.raises(ValueError):
        _payload(msg, *settings, full_context=True)
    assert select_project("只看青玉，且只按记录表。", pool, pool, ["d"], {}) is None
    assert select_project("只看未见，实际到货多少件？", pool, pool, ["d"], {}) is None
    assert (
        select_project(
            "只看青玉，实际到货多少件？",
            [dict(group, source="青玉清单.docx")],
            [group],
            ["d"],
            {},
        )
        is None
    )


def test_no_links_from_unverified_text_or_repeated_identifiers():
    from safety_report.qa_reader_view import reading_links

    other = {"text": "批号=P11 | 数量=3"}
    for bad in [
        "批号=P11 | 品类=青玉\n批号=P11 | 品类=红玉",
        "批号=P11 | 品类=青玉\n批号=P12 | 备注=白玉",
        "批号=P11 | 品类=青玉=白玉",
        "批号=P11 | 品类=青玉 | 品类=黑玉",
    ]:
        assert not reading_links("青玉", [{"text": bad}, other])
    assert not reading_links("A23", [{"text": "批号=P11 | 型号=A2"}, other])
    assert "限定" in reading_task("只看申请量，总数多少？")[0]["核对"]


def test_identity_reference_does_not_waive_actual_counts():
    from safety_report.knowledge_qa import _supported_facts

    sources = [{"text": "两组使用设备的机身号分别为Q32和Q35。"}]
    assert _supported_facts("两组使用的不是同一台设备。", sources)
    for bad in (
        "两组使用的不是同一台设备，另有一台设备。",
        "共一台设备。",
        "与合同一台设备相符。",
    ):
        assert not _supported_facts(bad, sources)


@pytest.mark.parametrize(
    "multiple,rewrite,full,answered",
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
    ],
)
def test_missing_fact_in_one_projection_does_not_end_multi_question(
    adaptive, monkeypatch, multiple, rewrite, full, answered
):
    from safety_report.qa_plan_rows import PlanRows, Record, Step

    monkeypatch.setenv("ANSHE_QA_REWRITE", str(int(rewrite)))
    q = ("RF-9 有几件？" if multiple else "RF-9 ") + "几点发货？"
    x = table(1, ["批号", "件数"], ["RF-9", "8"])
    y = row(
        id="d:1:2", locator="body[2]", text="发货时刻登记在出库回执。", kind="paragraph"
    )
    r = Record(x["id"], 1, (("批号", "RF-9"), ("件数", "8")), ("project", "test"))
    hits = PlanRows([x], q, [Step(r, "RF-9", None, 0)], {x["id"]: x}, {})
    project = select_project(q, [x, y], hits, ["d"], {})
    project.window.full = full

    def reader(system, payload, config, **kw):
        if config.get("qa_plan_cells"):
            return {"action": "defer", "fields": [], "steps": []}
        assert answered and len(payload["evidence"]) == 2
        return {
            "paragraphs": [{"text": "RF-9共8件。", "evidence_ids": [x["id"]]}],
            "missing": ["需查出库回执才能确认发货时间。"],
        }

    reader.qa_planning = True
    out = answer_question(
        q, project, {}, store=Mock(), user={"id": "u"}, complete=reader
    )
    assert bool(project.trace.get("partial_plan")) == answered
    assert bool(out["paragraphs"]) == answered and out["missing"]


def test_duration_columns_use_units_without_turning_rates_or_ids_into_durations():
    from safety_report.qa_table_units import _header_unit

    assert _header_unit("累计分钟") == "分钟"
    assert _header_unit("登记小时") == "小时"
    for key in (
        "工作费每分钟",
        "每小时",
        "时刻分钟",
        "最高单价小时",
        "间隔分钟（元）",
        "编号分钟",
        "分钟数（元）",
    ):
        assert _header_unit(key) not in ("分钟", "小时")
