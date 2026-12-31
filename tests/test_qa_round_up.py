"""Strict duration roundup with explicit rounding evidence and source binding."""

import pytest

from safety_report.qa_equation import checked_text
from safety_report.qa_time_equation import checked_times

RULE = "不足一段的尾数按一整段收取机时费。"
SIZE = "每段20分钟，每段18元。"
CLAIM = "段数为向上取整(47分钟÷20分钟)=3。"
FEE = "费用为3×18元=54元。"


def rows(*texts):
    return [{"id": str(i), "text": text} for i, text in enumerate(texts)]


def test_verified_clock_roundup_then_multiply():
    cited = rows(
        "开始08:05，结束08:52。",
        "时段 | 每段分钟数 | 费用(元)\n甲 | 20分钟 | 18元",
        RULE,
    )
    previous = []
    assert checked_times("用时08:52-08:05=47分钟。", cited[:1], results=previous)
    pending = []
    verified = checked_text(
        CLAIM + FEE, cited, prior=previous, results=pending, bind_units=True
    )
    assert verified == "段数为向上取整(÷20分钟)。费用为×18元。"
    assert [v.amount for v, sources in pending] == [3, 54]
    assert all(sources == {"0", "1", "2"} for v, sources in pending)
    assert checked_text(CLAIM, cited[1:], prior=previous, results=[]) is None
    assert checked_text(FEE, cited[:-1], prior=pending, results=[]) is None
    assert (
        checked_text(FEE + "另有3台。", cited, prior=pending, results=[])
        == "费用为×18元。另有3台。"
    )


@pytest.mark.parametrize(
    "bad",
    [
        CLAIM.replace("=3", "=2"),
        CLAIM.replace("=3", "=300%"),
        CLAIM.replace("=3", "=3段"),
        CLAIM.replace("=3", "=3.0"),
        CLAIM.replace("47分钟", "47"),
        CLAIM.replace("20分钟", "20"),
        CLAIM.replace("20分钟", "20秒"),
        CLAIM.replace("20分钟", "20.0分钟"),
        CLAIM.replace("47分钟", "0分钟"),
        CLAIM.replace("47分钟", "(40分钟+7分钟)"),
        CLAIM.replace("20分钟", "0分钟"),
        CLAIM.replace("20分钟", "20分钟+7分钟"),
        CLAIM.replace("向上取整", ""),
        CLAIM.replace("向上取整", "不得向上取整"),
        CLAIM + "费用为3×18元=55元。",
    ],
)
def test_wrong_or_ambiguous_math_does_not_commit(bad):
    pending = []
    assert (
        checked_text(
            bad,
            rows("用时47分钟，另有20秒、40分钟、7分钟、0分钟。", SIZE, RULE),
            prior=[],
            results=pending,
        )
        is None
    )
    assert not pending


@pytest.mark.parametrize(
    "size,rule",
    [
        (SIZE, ""),
        (SIZE, "若获批准不足一段按一段计算。"),
        (SIZE, "若获批准，不足一段按一段计算。"),
        (SIZE, RULE + "本次按实际分钟计算。"),
        (SIZE + "每段40分钟。", RULE),
        (SIZE, "不足一小时按一小时计算。"),
        (SIZE, "不允许不足一段按一段计算。"),
        (SIZE, "不足一段按一段计算，但另有例外。"),
        (SIZE, RULE + "不足一段不收。"),
        (SIZE, RULE + "按四舍五入。"),
        (SIZE, RULE + "不足一小时按一小时计算。"),
        ("其他记录20分钟，每段40分钟。", RULE),
        ("每段20秒，另有20分钟。", RULE),
        ("每段20，另有20分钟。", RULE),
        ("每段20分钟以上。", RULE),
        ("每段约20分钟。", RULE),
    ],
)
def test_scope_unit_or_rule_missing(size, rule):
    assert (
        checked_text(CLAIM, rows("用时47分钟。", size, rule), prior=[], results=[])
        is None
    )


def test_only_previous_numerator_is_reusable():
    cited = rows("用时47分钟。", "每段20，原值18分钟和2分钟。", RULE)
    values = []
    assert checked_text("18分钟+2分钟=20分钟。", cited, prior=[], results=values)
    assert checked_text(CLAIM, cited, prior=values, results=[]) is None
    assert checked_text(CLAIM, rows("用时47分钟。", SIZE, RULE)) is None


def test_hour_and_exact_multiple():
    cited = rows("每小时60分钟。", "用时120分钟。", "不足一小时按一小时计算。")
    assert checked_text("向上取整(120分钟÷60分钟)=2。", cited, prior=[], results=[])
    assert (
        checked_text("向上取整(120分钟÷60分钟)=3。", cited, prior=[], results=[])
        is None
    )
    assert (
        checked_text("向上取整(120分钟÷60分钟)=2。", cited[1:], prior=[], results=[])
        is None
    )
