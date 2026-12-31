from copy import deepcopy

import pytest

from safety_report.knowledge_qa import _supported_facts, answer_question
from safety_report.qa_adaptive import ProjectWindow
from safety_report.qa_row_guard import decision_rows
from safety_report.qa_table_units import validation_rows

QUESTION = "工艺部是否达到参展条件？"
ROWS = [
    ["部门", "展品数量", "登记"],
    ["设计部", "43", "待登记"],
    ["工艺部", "28", "完成"],
]


def _table(rows=ROWS, **kw):
    return {
        "id": "doc:1:1",
        "document_id": "doc",
        "document_revision": 1,
        "source": "登记.docx",
        "locator": "body[1]",
        "kind": "table",
        "table_rows": rows,
        "text": "\n".join(" | ".join(row) for row in rows),
        **kw,
    }


def test_foreign_value_fails_even_with_normalized_view():
    table = _table()
    rule = {
        **table,
        "kind": "paragraph",
        "id": "doc:1:0",
        "locator": "body[0]",
        "text": "参展要求展品数量不少于20件且登记完成。",
    }
    del rule["table_rows"]
    sources = [table, rule]
    saved = deepcopy(sources)
    known = {s["id"]: s for s in sources}
    wrong = "工艺部展品数量为43件。"
    assert _supported_facts(wrong, sources)
    narrowed = decision_rows(QUESTION, wrong, sources)
    assert narrowed[1] is rule
    assert narrowed[0]["table_rows"] == [ROWS[0], ROWS[2]]
    assert narrowed[0]["text"] == "部门 | 展品数量 | 登记\n工艺部 | 28 | 完成"
    view, _ = validation_rows(narrowed, known)
    assert not _supported_facts(wrong, narrowed + view)
    assert _supported_facts("工艺部展品数量为28件。", narrowed + view)
    assert sources == saved


@pytest.mark.parametrize(
    "question,text",
    [
        ("工艺部有多少件展品？", ""),
        ("工艺部是否有展品？", ""),
        ("工艺部和设计部是否达标？", ""),
        ("工艺部和综合部是否达标？", ""),
        ("综合部是否达标？", ""),
        ("除工艺部外是否达标？", ""),
        ("工艺部是否达标，请比较各部门。", ""),
        ("工艺部是否达标，合计多少？", ""),
        (QUESTION, "设计部展品数量为43件。"),
        (QUESTION, "工艺部与其他部门合计71件。"),
    ],
)
def test_non_single_decisions_unchanged(question, text):
    sources = [_table()]
    assert decision_rows(question, text, sources) is sources


@pytest.mark.parametrize(
    "sources",
    [
        [_table(), _table()],
        [_table(ROWS[:2])],
        [_table([*ROWS, ROWS[2]])],
        [_table([*ROWS, ["断行"]])],
        [_table([["部门", "登记", "登记"], *ROWS[1:]])],
        [_table([["类别", "数量", "登记"], *ROWS[1:]])],
        [_table([["部门", "编号", "数量"], *ROWS[1:]])],
        [_table([*ROWS, ["总计", "71", ""]])],
        [_table(table_overflow=True)],
        [_table(offset=20)],
        [_table(text="只显示片段")],
        [_table(table_rows=[])],
    ],
)
def test_ambiguous_tables_unchanged(sources):
    assert decision_rows(QUESTION, "", sources) is sources


def test_exact_code_and_visible_lines_only():
    rows = [["设备编号", "得分"], ["AB21", "76"], ["CD45", "87"]]
    visible = ["设备编号=AB21 | 得分=76", "设备编号=CD45 | 得分=87"]
    sources = [_table(rows, text="\n".join(visible))]
    for query in ("AB210是否达标？", "XAB21是否达标？"):
        assert decision_rows(query, "", sources) is sources
    assert decision_rows("AB21是否达标？", "得分76", sources)[0]["text"] == visible[0]


@pytest.mark.parametrize("amount,accepted", [(43, False), (28, True)])
def test_project_review_validates_against_selected_row(monkeypatch, amount, accepted):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    for key in (
        "EXECUTION",
        "AUTO_ROUTE",
        "STRUCTURED_REVIEW",
        "PLANNER",
        "ADAPTIVE",
        "REWRITE",
        "TABLE_VIEW",
    ):
        monkeypatch.setenv("ANSHE_QA_" + key, "1")
    table = _table()
    statement = {"text": f"工艺部展品数量为{amount}件。", "evidence_ids": [table["id"]]}

    def reader(*args, **kwargs):
        return {"paragraphs": [statement], "missing": []}

    answer = answer_question(
        QUESTION,
        ProjectWindow(QUESTION, [table], True),
        {
            "enterprise_fact_qa": True,
            "qa_evidence_review": True,
            "qa_full_project": True,
        },
        complete=reader,
    )
    assert answer["paragraphs"] == ([statement] if accepted else [])
    assert bool(answer["missing"]) != accepted
