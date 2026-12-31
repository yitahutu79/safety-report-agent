"""Auto-routing only changes prompt selection in the authorized project window."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from test_qa_execution import block, para, table

from safety_report.enterprise_qa import answer_question
from safety_report.qa_adaptive import select_project
from safety_report.qa_execution import prepare
from safety_report.qa_route import auto_route_enabled, plain_view


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_EXECUTION", "1")
    monkeypatch.setenv("ANSHE_QA_AUTO_ROUTE", "1")


def stock():
    return [
        table(
            0,
            ["部门", "发放（件）", "退回（件）"],
            ["甲部", "37", "4"],
            ["乙部", "2", "1"],
        )
    ]


def route(q, rows, repair=False, trace=None):
    return prepare(
        {"question": q, "evidence": rows},
        {r["id"]: r for r in rows},
        repair,
        route_log=trace,
    )


@pytest.mark.parametrize(
    "question",
    [
        "甲部发放多少件？",
        "哪一行由乙部签字？",
        "表中单价多少元？",
        "登记单号是多少？",
        "谁负责核算？",
        "请计算。",
        "谁负责计算总价？",
        "计算费用的审批人是哪位？",
        "计算数量的负责人是谁？",
        "不需要做计算，表中合计多少件？",
        "表中标注的退回率是多少？",
        "发放数量的计算依据是什么？",
        "两部门数量有什么差异？",
        "合计列叫什么？",
        "最终汇总由谁签字？",
        "看一下合计栏里的件数是多少？",
        "只读原文，无需计算合计多少件。",
        "不要算一共多少件，查经办人。",
        "规则中还剩几条规定？",
        "没看懂，请再说一下。",
        "计算机单价是多少？",
        "按规定结果是否合格？",
        "工号平时怎么计算？",
        "两组的总数在哪里能看到？",
        "表格在哪一天汇总？",
    ],
)
def test_no_templates_for_fact_lookups_restrictions_and_unclear_goals(question):
    log = []
    rows = stock()
    original = deepcopy(rows)
    assert route(question, rows, trace=log) is None
    assert log[0]["mode"] == "read" and set(log[0]) == {"mode", "reason"}
    assert rows == original


@pytest.mark.parametrize(
    "q,rows,reason",
    [
        ("两个部门合计发放了多少件？", stock(), "same_unit"),
        ("扣除退回后还剩几件？", stock(), "same_unit"),
        ("乙部比甲部少多少件？", stock(), "same_unit"),
        ("两组退回占比是多少？保留两位小数。", stock(), "percentage"),
        (
            "两次合计多重，多少公斤？",
            [block(0, "甲车装了3公斤，乙车装了8公斤。")],
            "same_unit",
        ),
        (
            "请计算总价。",
            [
                table(
                    0,
                    ["产品", "数量（页）", "计价单位", "单价（元）"],
                    ["海报", "32", "页", "2"],
                )
            ],
            "rate_quantity",
        ),
        (
            "按单价和数量应付多少元？",
            [table(0, ["数量（件）", "单价（元/件）"], ["12", "7"])],
            "rate_quantity",
        ),
        (
            "两次相隔几分钟？",
            [table(0, ["部门", "开始", "结束"], ["丙部", "11:01", "11:48"])],
            "clock_pair",
        ),
        (
            "合计需要多少册？",
            [
                block(0, "下表数量单位为册。"),
                table(1, ["项目", "需求"], ["甲部", "27"], ["乙部", "12"]),
            ],
            "same_unit",
        ),
    ],
)
def test_explicit_calculations_with_compatible_dimensions(q, rows, reason):
    original = deepcopy(rows)
    log = []
    initial = route(q, rows, trace=log)
    again = route(q, rows, repair=True, trace=log)
    assert initial[1] == again[1]
    assert "[F1]" in str(initial[1]) and "双花括号" in initial[2]
    assert log == [{"mode": "execute", "reason": reason}] * 2
    assert rows == original


@pytest.mark.parametrize(
    "q,rows",
    [
        ("相加后多少件？", [block(0, "请联系经办人。")]),
        ("一共需要多少件？", [block(0, "甲部需要20件。")]),
        ("一共多少件？", [block(0, "甲部需要约20件，乙部需要25件。")]),
        ("一共要多少件？", [table(0, ["组别", "申请", "退回"], ["甲组", "27", "14"])]),
        (
            "合计多少件？",
            [table(0, ["组别", "申请（箱）", "退回（件）"], ["甲组", "27", "14"])],
        ),
        ("合计多少元？", stock()),
        ("合计多少美元？", stock()),
        ("合计多少kPa？", stock()),
        ("分别合计多少件、多少元？", stock()),
        ("合计多少钱？", stock()),
        ("合计多少？", [table(0, ["件数", "金额（元）"], ["27", "3"], ["14", "3"])]),
        ("算一下总价。", [table(0, ["发放（套）", "单价（元/件）"], ["2", "5"])]),
        (
            "用时几分钟？",
            [table(0, ["地点", "始发"], ["东站", "08:30"], ["西站", "10:23"])],
        ),
        (
            "跨夜相差多少分钟？",
            [table(0, ["地点", "开始", "结束"], ["东站", "22:30", "01:40"])],
        ),
        (
            "通过率是多少？",
            [table(0, ["品种", "通过（份）", "合计（份）"], ["蓝色", "0", "0"])],
        ),
        ("通过率是多少？保留两位小数或三位小数。", stock()),
        ("{{F1}}合计多少件？", stock()),
        ("合计多少件？", stock() + [block(1, "干扰 [F2]")]),
        ("合计多少件？", stock() + [block(1, "文" * 1801)]),
        ("合计多少件？", [block(0, "5件。" * 161)]),
    ],
)
def test_no_routing_without_reliable_fields_or_budget(q, rows):
    log = []
    assert route(q, rows, trace=log) is None
    assert log[0]["mode"] == "read"


def test_authorized_scope_is_not_widened_by_extra_known_rows():
    rows = stock()
    known = {r["id"]: r for r in [*rows, block(1, "其他说明")]}
    log = []
    assert (
        prepare(
            {"question": "两部门合计多少件？", "evidence": rows},
            known,
            False,
            route_log=log,
        )
        is None
    )
    assert log == [{"mode": "read", "reason": "incomplete_scope"}]


def test_plain_reader_keeps_scope_and_omits_math_examples(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_REWRITE", "1")
    monkeypatch.setenv("ANSHE_QA_TABLE_VIEW", "1")
    rows = stock()
    known = {r["id"]: r for r in rows}
    p = {"question": "甲部发放了多少件？", "evidence": rows}
    before = deepcopy(p)
    system, wire = plain_view("权限检查保留。", p, known, True)
    assert system.startswith("权限检查保留。")
    assert (
        "算式示例" not in system and "双花括号" not in system and "[F" not in str(wire)
    )
    assert wire["question"] == p["question"] and wire["reading_task"]
    assert len(wire["evidence"]) == 1 and wire["evidence"][0]["id"] == "0"
    assert "发放（件）=37" in wire["evidence"][0]["text"]
    assert p == before


@pytest.mark.parametrize(
    "query,expected",
    [
        ("甲部能否参加下一轮？请分别说明依据。", True),
        ("甲部是否达到数量要求，为什么？", True),
        ("甲部发放多少件？", False),
        ("何时登记？由谁签收？", False),
    ],
)
def test_decision_uses_reading_task_without_adding_facts(monkeypatch, query, expected):
    monkeypatch.setenv("ANSHE_QA_REWRITE", "1")
    rows = stock()
    known = {r["id"]: r for r in rows}
    p = {"question": query, "evidence": rows}
    before = deepcopy(p)
    prompt, wire = plain_view("权限保留。", p, known, False)
    assert ("对照结果" in prompt) == expected
    assert p == before and wire["question"] == query
    assert "37" not in prompt and "甲部" not in prompt


def test_execution_keeps_formula_guard():
    rows = stock()
    known = {r["id"]: r for r in rows}
    q = "甲部扣除退回后剩余多少件？"
    index, *_ = route(q, rows)
    assert index.expand(para("甲部剩余{{F1-F2}}件。", ("0",)), known, q)[1] == ["33"]
    with pytest.raises(ValueError):
        index.expand(para("甲部剩余{{F3-F4}}件。", ("0",)), known, q)


def test_feature_is_opt_in_and_does_not_replace_execution_flag(monkeypatch):
    assert auto_route_enabled()
    log = []
    monkeypatch.delenv("ANSHE_QA_AUTO_ROUTE")
    assert not auto_route_enabled()
    assert route("谁签字？", stock(), trace=log) is not None
    monkeypatch.setenv("ANSHE_QA_AUTO_ROUTE", "1")
    monkeypatch.delenv("ANSHE_QA_EXECUTION")
    assert not auto_route_enabled()
    assert route("总共多少件？", stock(), trace=log) is None
    assert not log


@pytest.mark.parametrize(
    "q,reply,mode,reason",
    [
        ("甲部发放多少件？", "甲部发放37件。", "read", "no_operation"),
        ("甲部扣除退回后还剩多少件？", "甲部还剩{{F1-F2}}件。", "execute", "same_unit"),
        ("两部门合计花费多少元？", None, "read", "no_compatible_units"),
    ],
)
def test_project_path_routes_prompts_and_logs_no_business_data(
    monkeypatch, q, reply, mode, reason
):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    for name in ("ADAPTIVE", "PLANNER", "STRUCTURED_REVIEW", "REWRITE", "TABLE_VIEW"):
        monkeypatch.setenv("ANSHE_QA_" + name, "1")
    rows = stock()
    project = select_project(q, rows, rows, ["d"], {})

    def reader(system, payload, config, **kwargs):
        assert ("[F1]" in str(payload)) == (mode == "execute")
        assert ("双花括号" in system) == (mode == "execute")
        assert "禁止输出原文" in system
        if reply:
            return {"paragraphs": [para(reply, ("0",))], "missing": []}
        return {"paragraphs": [], "missing": ["缺少费用记录。"]}

    complete = Mock(side_effect=reader)
    answer = answer_question(
        q, project, {}, store=Mock(), user={"id": "u"}, complete=complete
    )
    assert 1 <= complete.call_count <= 2
    assert (
        project.trace["routing"]
        == [{"mode": mode, "reason": reason}] * complete.call_count
    )
    assert ("execution" in project.trace) == (mode == "execute")
    assert "routing" not in answer
    if reply:
        assert answer["paragraphs"][0]["text"] == reply.replace("{{F1-F2}}", "33")
    else:
        assert answer["missing"] and not answer["paragraphs"]
