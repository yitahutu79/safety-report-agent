import pytest

from safety_report.qa_packing import _table
from safety_report.qa_rate import rate_support

QUESTION = (
    "南区车间本次复检通过率是多少？按双方的约定，蓝海公司还用不用为南区另交整改报告？"
)
RULE = (
    "质量部按车间分别统计复检通过率，用该车间复检通过台数除以抽查台数，两种机型合并计算。"
    "复检通过率低于80%的车间，蓝海公司须另交整改报告。达到80%即可免交。"
)
RATE = "南区车间复检通过率为80%，计算方式为(3台+5台)/(4台+6台) = 8台/10台。"
DUTY = "蓝海公司无需为南区另交整改报告。"
TABLE = """区域 | 机型 | 抽查 | 复检通过 | 返修编号
东区车间 | 甲型 | 8台 | 6台 | A-2、4
东区车间 | 乙型 | 2台 | 1台 | A-7
南区车间 | 甲型 | 4台 | 3台 | B-6
南区车间 | 乙型 | 6台 | 5台 | B-1"""


def sample(table=TABLE, rule=RULE, rate=RATE, duty=DUTY):
    def hit(uid, doc, n, text, kind="paragraph"):
        return {
            "id": uid,
            "source": doc + ".docx",
            "document_id": doc,
            "document_revision": 1,
            "sha256": f"hash-{doc}",
            "library": "internal",
            "corpus": "project",
            "locator": f"body[{n}]",
            "offset": 0,
            "kind": kind,
            "text": text,
        }

    grid = hit("t", "现场记录", 4, table, "table")
    grid.update(
        raw_text=table,
        table_rows=[s.split(" | ") for s in table.splitlines()],
        table_start_row=2,
    )
    grid["text"] = _table(QUESTION, grid)
    known = {
        "t": grid,
        "r": hit("r", "验收约定", 1, rule),
        "p": hit("p", "现场记录", 2, "质量部会同蓝海公司逐台核验。"),
    }
    return [
        {"text": rate, "evidence_ids": ["t", "r"]},
        {"text": duty, "evidence_ids": ["r", "t"]},
    ], known


def test_exact_grouped_rate_with_packed_cells_and_inclusive_boundary():
    answer, known = sample()
    assert "东区" not in known["t"]["text"] and "区域=南区车间" in known["t"]["text"]
    assert rate_support(QUESTION, answer, known) is True
    known["t"]["text"] = TABLE
    assert rate_support(QUESTION, answer, known) is True
    q = "请问南区车间的复检通过率为多少，蓝海公司是否仍需要针对南区车间另交整改报告？"
    answer[0]["text"] = "南区车间的复检通过率是80.00％。"
    answer[1]["text"] = "蓝海公司不必针对南区车间另交整改报告。"
    assert rate_support(q, answer, known) is True


def test_exact_threshold_and_three_categories():
    below = RULE.replace("80%", "80.01%")
    assert rate_support(QUESTION, *sample(rule=below)) is False
    assert (
        rate_support(QUESTION, *sample(rule=below, duty=DUTY.replace("无需", "必须")))
        is True
    )
    assert rate_support(QUESTION, *sample(rule=RULE.replace("80%", "79.99%"))) is True
    rows = (
        TABLE
        + "\n南区车间 | 丙型 | 10台 | 7台 | B-5\n东区车间 | 丙型 | 12台 | 0台 | 无"
    )
    answer, known = sample(
        table=rows,
        rule=RULE.replace("两种", "三类"),
        rate="南区车间复检通过率为75%。",
        duty=DUTY.replace("无需", "需要"),
    )
    assert rate_support(QUESTION, answer, known) is True


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("80%", "70%"),
        ("80%", "约80%"),
        ("80%", "80.001%"),
        ("80%", "8 0%"),
        ("3台+5台", "4台+4台"),
        ("3台+5台", "3台+5件"),
        ("4台+6台", "6台+4台"),
        ("8台/10台", "4台/5台"),
        ("8台/10台", "10台/8台"),
        ("3台+5台", "8台"),
        ("南区", "东区"),
        ("复检", "初检"),
        ("。", "，已全部验收。"),
        ("无需", "必须"),
        ("无需", "可能无需"),
        ("无需", "并非无需"),
        ("蓝海", "红海"),
        ("整改报告", "复检报告"),
        ("为南区", "为东区"),
    ],
)
def test_validate_every_operand_and_exact_action(old, new):
    assert (
        rate_support(
            QUESTION, *sample(rate=RATE.replace(old, new), duty=DUTY.replace(old, new))
        )
        is False
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("低于", "不高于"),
        ("低于", "高于"),
        ("达到80%", "超过80%"),
        ("达到80%", "达到81%"),
        ("须另交", "不须另交"),
        ("合并计算", "分别计算"),
        ("复检通过台数除以抽查", "抽查台数除以复检通过"),
        ("除以抽查", "除以到货"),
        ("用该车间", "用所有车间"),
        ("两种", "三种"),
        ("通过台数", "通过件数"),
    ],
)
def test_wrong_or_ambiguous_rule_cannot_authorize_calculation(old, new):
    rule = RULE.replace(old, new)
    assert rate_support(QUESTION, *sample(rule=rule)) is not True


@pytest.mark.parametrize(
    "table",
    [
        TABLE.replace("4台 | 3台", "4件 | 3台"),
        TABLE.replace("4台 | 3台", "4台 | 约3台"),
        TABLE.replace("4台 | 3台", "0台 | 0台"),
        TABLE.replace("4台 | 3台", "4台 | 5台"),
        TABLE.replace("南区车间 | 甲型", "东区车间 | 甲型"),
        TABLE.replace("南区车间 | 甲型", "南区车间 | 乙型"),
        TABLE.replace("复检通过", "抽查"),
        TABLE.replace("甲型", "合计"),
        TABLE.rsplit("\n", 1)[0],
        TABLE + "\n" + TABLE.splitlines()[-1],
    ],
)
def test_group_completeness_same_units_and_counts(table):
    assert rate_support(QUESTION, *sample(table=table)) is not True


@pytest.mark.parametrize(
    ("uid", "change"),
    [
        ("t", {"library": "public"}),
        ("r", {"corpus": "approved_knowledge"}),
        ("r", {"validity_status": "superseded"}),
        ("r", {"raw_text": RULE + "本批次不适用。"}),
        ("p", {"raw_text": "计划由质量部会同蓝海公司逐台核验。"}),
        ("r", {"article_label": "第五条"}),
        ("r", {"id": "other"}),
        ("t", {"offset": 1800}),
        ("t", {"table_overflow": True}),
        ("t", {"table_start_row": 3}),
        ("t", {"table_rows": []}),
        ("t", {"raw_text": TABLE + "\n遗漏"}),
        ("t", {"source_heading": "试算示例"}),
        ("p", {"text": "质量部会同其他公司逐台核验。"}),
        ("p", {"document_revision": 3}),
        ("p", {"text": "质量部会同蓝海公司逐台核验。复检通过率调整为90%。"}),
    ],
)
def test_conflicting_sources_or_partial_rows(uid, change):
    answer, known = sample()
    known[uid].update(change)
    assert rate_support(QUESTION, answer, known) is not True


def test_hidden_row_does_not_count_as_presented_and_second_rule_rejected():
    answer, known = sample()
    known["t"]["text"] = known["t"]["text"].splitlines()[-1]
    assert rate_support(QUESTION, answer, known) is False
    answer, known = sample()
    known["r2"] = dict(
        known["r"], id="r2", locator="body[9]", text=RULE.replace("80%", "82%")
    )
    assert rate_support(QUESTION, answer, known) is not True


def test_raw_paragraph_and_different_column_order_inside_one_document():
    table = "\n".join(
        " | ".join(reversed(row.split(" | "))) for row in TABLE.splitlines()
    )
    answer, known = sample(table=table)
    anchor = known.pop("p")
    known["r"].update({key: anchor[key] for key in ("source", "document_id", "sha256")})
    known["r"]["raw_text"] = RULE
    assert rate_support(QUESTION, answer, known) is True
    known["r"]["raw_text"] = RULE + "本次抽查除外。"
    assert rate_support(QUESTION, answer, known) is False


@pytest.mark.parametrize(
    "refs",
    [["r"], ["t", "t"], ["t", "p"], ["r", "t", "p"], ["r", "missing"], [[], "r"], None],
)
def test_no_extra_unrelated_or_invalid_citations(refs):
    answer, known = sample()
    answer[1]["evidence_ids"] = refs
    assert rate_support(QUESTION, answer, known) is False


def test_outside_scope_does_not_intercept_original_validation():
    answer, known = sample()
    assert rate_support("合同税率是多少，是否需要提交发票？", answer, known) is None
    assert rate_support(QUESTION.replace("南区", "其他"), answer, known) is None
    assert rate_support(QUESTION, answer[:1], known) is None
    assert (
        rate_support(QUESTION, *sample(rule="复检通过率为80%，不需另交报告。")) is None
    )
    assert rate_support(QUESTION, answer, {"r": known["r"]}) is None
    assert rate_support(QUESTION, *sample(rate="达到规定要求。")) is None
