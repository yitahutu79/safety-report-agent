import pytest

from safety_report.knowledge_qa import _supported_clauses, _supported_facts
from safety_report.qa_pdf_measures import bind_measures


def page(text):
    return {
        "text": text,
        "id": "doc:2:3",
        "document_revision": 2,
        "source": "检测.pdf",
        "locator": "page[9]",
    }


BUDGET = """序号 项目 投资（万元）
1． 通风系统（管线、风机等）配置   7.6
     与更新
2． 维护费  2
合计  9.6"""
SOUND = """岗位/工种 8h等效声级 40h等效声级 职业接触限值 结果判定
[dB(A)] [dB(A)] [dB(A)]
7#巡检工 72.5 73.6 85 不超标
8#巡检工 73.6 74.2 85 不超标"""
PACKED = SOUND.replace("[dB(A)] [dB(A)] [dB(A)]\n", "")
STD = "接触噪声强度符合《厂区检测 第 1\n部分：测量》（XX 101-2010）的限值要求。"
FINDING = "噪声测量结果符合《厂区检测 第1部分：测量》（XX 101-2010）的限值要求。"


def validate(result):
    assert result
    assert _supported_clauses(*result)
    assert _supported_facts(*result)


def test_amount_bound_to_wrapped_row():
    source = page(BUDGET)
    claim = "通风系统配置与更新的预算为7.6万元。"
    validate(bind_measures("通风系统配置与更新预算多少？", claim, [source]))
    assert source == page(BUDGET)


@pytest.mark.parametrize(
    "claim",
    [
        "通风系统配置与更新的预算为2万元。",
        "通风系统配置的预算为7.6万元。",
        "维护费的预算为2元。",
    ],
)
def test_exact_row_and_unit(claim):
    assert bind_measures("", claim, [page(BUDGET)]) is None


def test_duplicate_row_and_hidden_conflict():
    conflicting = BUDGET.replace("合计", "3． 维护费  7.6\n合计")
    claim = "维护费的预算为2万元。"
    assert bind_measures("", claim, [page(conflicting)]) is None
    assert bind_measures("", claim, [page(BUDGET)], [page(conflicting)]) is None


def test_preserve_hour_column_and_restore_unit():
    claim = "7号巡检工的40小时等效声级是73.6。"
    bound = bind_measures("", claim, [page(PACKED)], [page(SOUND)])
    validate(bound)
    assert bound[0] == claim[:-1] + " dB(A)。"
    assert bind_measures("", claim, [page(PACKED)]) is None


@pytest.mark.parametrize(
    "claim",
    [
        "7号巡检工的8小时等效声级是73.6。",
        "7号巡检工的40小时等效声级是85。",
        "7号巡检工的8小时等效声级是74.2。",
    ],
)
def test_neighbour_values_and_limit_rejected(claim):
    assert bind_measures("", claim, [page(SOUND)]) is None


@pytest.mark.parametrize(
    "change",
    [
        {"text": SOUND.replace("dB(A)", "dB(C)")},
        {"text": SOUND.replace("72.5", "70.1")},
        {"document_revision": 1},
        {"locator": "page[1]"},
    ],
)
def test_no_unit_from_distinct_measurement_or_revision(change):
    claim = "7号巡检工的8小时等效声级是72.5。"
    result = bind_measures("", claim, [page(PACKED)], [dict(page(SOUND), **change)])
    assert result is None or result[0] == claim


def test_title_line_wrap_and_immediate_reason():
    evidence = STD + "本次噪声检测时间不属于生产季节，建议再次补测。"
    result = bind_measures("为何需要补测？", FINDING, [page(evidence)])
    validate(result)
    assert result[0].endswith("本次噪声检测时间不属于生产季节。")
    assert bind_measures("", FINDING, [page(evidence)])[0] == FINDING


@pytest.mark.parametrize(
    "other",
    [
        STD.replace("符合", "不符合"),
        STD.replace("2010", "2011"),
        STD.replace("噪声", "粉尘"),
        STD.replace("噪声", "低频噪声"),
    ],
)
def test_wrong_factor_conclusion_or_edition(other):
    assert bind_measures("", FINDING, [page(other)]) is None


def test_nonpdf_unmodified():
    x = [dict(page(STD), source="样表.xlsx")]
    assert bind_measures("", FINDING, x) == (FINDING, x)


def test_second_workshop_with_the_same_role_is_ambiguous():
    original = SOUND + "\n试验车间 7#巡检工 74.1 75.2 85 不超标"
    claim = "7号巡检工的8小时等效声级是72.5。"
    assert bind_measures("", claim, [page(PACKED)], [page(original)]) is None


def test_directly_adjacent_opposite_findings():
    original = STD + "噪声强度不符合" + STD.split("符合")[1]
    assert bind_measures("", FINDING, [page(STD)], [page(original)]) is None
