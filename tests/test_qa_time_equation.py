"""A clock is one cited value. No borrowing digits or assuming midnight rollover."""

import pytest

from safety_report.knowledge_qa import _supported_facts
from safety_report.qa_equation import checked_text
from safety_report.qa_time_equation import checked_times


def check(text, *passages):
    return checked_times(text, [{"text": p} for p in passages])


PLUS = "09:10+34分钟+11分钟=09:55"
DIFF = "10:30-09:55=35分钟"
CLOCKS = "开始时刻09:55，结束时刻10:30。"
DURATIONS = "开始时刻09:10，装配时长34分钟，计量耗时11分钟。"
TABLE = "批次 | 开始时间 | 作业时长（分） | 间隔（分钟）\n甲 | 09:10 | 34 | 11"


@pytest.mark.parametrize(
    "equation, citations",
    [
        (PLUS, [DURATIONS]),
        (PLUS, [TABLE]),
        (PLUS, ["开始时刻 9:10", "装配时长（分）=34 | 计量时长(分钟)=11"]),
        (PLUS, ["开始时刻9:10，34分钟，11分钟"]),
        ("09：10 ＋ 34 分钟 ＋ 11 分钟 ＝ 09：55", [TABLE]),
        ("９：１０＋３４分钟＋１１分钟＝９：５５", [TABLE]),
        ("9:10－34分钟+11分钟=08:47", [DURATIONS]),
        ("23:58+1分钟=23:59", ["开始23:58，历时1分钟"]),
        ("00:01-1分钟=00:00", ["开始00:01，历时1分钟"]),
        ("09:10+11分钟+11分钟=09:32", ["起始09:10，甲耗时11分钟，乙耗时11分钟"]),
        (DIFF, [CLOCKS]),
        (DIFF, ["时段09:55至10:30。"]),
        (DIFF, ["时段09:55-10:30。"]),
        (DIFF, ["开始时刻 | 结束时刻\n09:55 | 10:30"]),
        (DIFF, ["同日记录\n开始 09:55\n结束 10:30"]),
        (DIFF, ["2024年2月29日 结束时刻10:30", "2024-02-29 开始时刻09:55"]),
        ("１０：３０ − 09：55 = 35 分钟", ["3月4日 结束时刻：10：30，开始时刻：9:55"]),
        ("10:30-10:30=0分钟", ["开始10:30，结束10:30"]),
        ("23:59-00:00=1439分钟", ["开始时间00:00，结束时间23:59"]),
    ],
)
def test_valid_daily_arithmetic(equation, citations):
    assert check(equation, *citations) == ""
    assert (
        check("排定时刻（" + equation + "），另有7件。", *citations)
        == "排定时刻（），另有7件。"
    )


@pytest.mark.parametrize(
    "source",
    [
        "共9件，作业10分钟，装配时长34分钟，计量耗时11分钟。",
        "09:10:30，作业34分钟，计量11分钟",
        "比例09:10，作业34分钟，计量11分钟",
        "开始109:10，作业34分钟，计量11分钟",
        "开始09:100，作业34分钟，计量11分钟",
        "时长 | 件数 | 批次\n09:10 | 34 | 11",
        "开始 | 件数 | 时长（分钟）\n09:10 | 34 | 11",
        "开始 | 评分（分） | 时长（分钟）\n09:10 | 34 | 11",
        "开始 | 时长（分） | 时长（分钟）\n09:10 | 34 | 0 | 11",
        "开始09:10，作业34，计量11",
        "开始09:10，作业134分钟，计量11分钟",
        "开始09:10，作业0.34分钟，计量11分钟",
        "开始09:10，作业34分钟30秒，计量11分钟",
        "开始09:10，作业1小时34分钟，计量11分钟",
        "开始09:10，作业不足34分钟，计量11分钟",
        "开始09:10，作业约34分钟，计量11分钟",
        "开始09:10，作业34分钟以内，计量11分钟",
        "开始09:10，作业-34分钟，计量11分钟",
        "开始09:10，作业34分钟，计量11秒",
        "次日" + DURATIONS,
    ],
)
def test_unproven_clock_or_minute_operand(source):
    assert check(PLUS, source) is None


@pytest.mark.parametrize(
    "equation",
    [
        "09:10+34分钟+11分钟=09:56",
        "09:10+34分钟+11分钟=09:555",
        "09:10+34分钟+11分钟=09:55:00",
        "09:10+34+11=09:55",
        "09:10+34分钟+11分钟=09:55+11分钟=10:06",
        "09:10+11分钟+11分钟=09:32",
        "09:10+34小时=09:44",
        "09:10+11分钟=09:21.5",
        "09:10++11分钟=09:21",
        "09:10:00+11分钟=09:21",
        "09:60+11分钟=10:11",
        "09:10+34分钟=9:4",
        "10:30-09:55=135分钟",
        "10:30-09:55=35",
        "10:30-09:55=-35分钟",
        "09:55-10:30=1405分钟",
        "10:30-10:30=0分钟",
        "次日" + PLUS,
        "3分钟+" + PLUS,
        PLUS + "，10:30-09:55=36分钟。",
    ],
)
def test_incorrect_or_malformed(equation):
    assert check(equation, DURATIONS, CLOCKS) is None


@pytest.mark.parametrize(
    "equation, source",
    [
        ("23:58+4分钟=00:02", "开始23:58，历时4分钟"),
        ("23:58+4分钟-4分钟=23:58", "开始23:58，各步4分钟和4分钟"),
        ("00:01-2分钟=23:59", "开始00:01，耗时2分钟"),
        ("23:59+1分钟=24:00", "开始23:59，耗时1分钟"),
        (DIFF, "2025-03-01 开始09:55\n2025-03-02 结束10:30"),
        (DIFF, "2025年2月29日 " + CLOCKS),
        (DIFF, "开始09:55，次日结束10:30"),
        (DIFF, "开始09:55，结束10:30 UTC"),
        (DIFF, "09:55\n10:30"),
    ],
)
def test_time_basis_must_not_cross_days(equation, source):
    assert check(equation, source) is None


def test_no_borrowing_dates_across_citations():
    assert check(DIFF, "09:55", "10:30") is None
    assert check(DIFF, "3月2日 09:55", "3月3日 10:30") is None
    assert check(DIFF, "3月2日 09:55", "10:30") is None
    assert check("3月3日 " + DIFF, "3月2日 " + CLOCKS) is None


@pytest.mark.parametrize(
    "text",
    [
        "预计09:10到达。",
        "09:10-09:55",
        "09:10-09:55 时长=45分钟",
        "09:10-09:55，数量=4。",
        "计划开始=09:55",
        "2024-03-01 10:30",
        "3+4=7件",
        "表内无数据",
    ],
)
def test_unrelated_text_is_unchanged(text):
    assert check(text) == text


def test_numeric_and_clock_verifiers_compose_without_excusing_other_claims():
    cited = [{"text": TABLE}, {"text": CLOCKS}, {"text": "甲3件，乙4件。"}]
    answer = "作业时长，" + PLUS + "。开始时刻，" + DIFF + "。甲乙共3件+4件=7件。"
    rest = checked_times(answer, cited)
    assert rest == "作业时长，。开始时刻，。甲乙共3件+4件=7件。"
    assert _supported_facts(checked_text(rest, cited), cited)
    assert not _supported_facts(checked_text(rest + "另有99件。", cited), cited)


def test_only_current_paragraphs_cited_text():
    assert checked_times(PLUS, [{"text": "09:10", "raw_text": DURATIONS}]) is None
    assert check(PLUS) is None
    assert checked_times(PLUS, [{}]) is None
