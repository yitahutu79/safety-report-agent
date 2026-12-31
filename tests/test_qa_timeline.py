from copy import deepcopy

import pytest

from safety_report.qa_timeline import (
    derived_interval,
    event_interval_answer,
    interval_answer,
    linked_day_support,
    natural_day_support,
)

QUESTION = "请对照会议纪要和整改答复，评审会哪天开，整改答复何时落款，二者相隔几天？"


@pytest.fixture
def rows():
    def line(source, index, text):
        return {
            "source": source + ".docx",
            "locator": f"body[{index}]",
            "id": source + str(index),
            "library": "internal",
            "document_id": source,
            "document_revision": 1,
            "sha256": source,
            "kind": "paragraph",
            "text": text,
        }

    title = "《东区改造工程可行性研究报告》"
    return [
        line("会议纪要", 1, "2024年2月28日，建设单位召开了" + title + "的评审会议。"),
        line("整改答复", 1, title + "修订情况"),
        line("整改答复", 2, "某评价机构"),
        line("整改答复", 3, "2024年3月1 日"),
    ]


def test_inclusive_endpoint_is_not_assumed(rows):
    answer = interval_answer(QUESTION, rows, 3)
    assert answer["sources"] == [rows[i] for i in (0, 1, 3)]
    total = answer["paragraphs"][-1]
    assert "相隔2天" in total["text"]
    assert total["evidence_ids"] == [r["id"] for r in answer["sources"]]
    assert not interval_answer(QUESTION, rows, 2)


@pytest.mark.parametrize(
    "change",
    [
        "work_days",
        "missing",
        "other_project",
        "repeated",
        "revised",
        "public",
        "planned",
        "additional_date",
        "invalid",
        "reverse",
        "trailing",
        "other_file",
    ],
)
def test_ambiguous_or_invalid_date_pair_never_computed(rows, change):
    q = QUESTION
    if change == "work_days":
        q = q.replace("几天", "几个工作日")
    if change == "missing":
        rows.pop()
    if change == "other_project":
        rows[1]["text"] = rows[1]["text"].replace("东区", "西区")
    if change == "repeated":
        rows.insert(0, deepcopy(rows[0]))
    if change == "revised":
        rows[2]["document_revision"] = 2
    if change == "public":
        rows[1]["library"] = "public"
    if change == "planned":
        rows[0]["text"] = rows[0]["text"].replace("召开了", "拟召开")
    if change == "additional_date":
        rows[2]["text"] = "2024年2月29日"
    if change == "invalid":
        rows[-1]["text"] = "2024年2月31日"
    if change == "reverse":
        rows[-1]["text"] = "2024年2月1日"
    if change == "trailing":
        rows.append(dict(rows[-1], id="appendix", text="附件另见说明"))
    if change == "other_file":
        q = q.replace("会议纪要", "会议材料")
    assert interval_answer(q, rows, 8) is None


EVENT = "按项目记录排一下时间。水质检测报告哪天出具，泵站工程验收评审会哪天开，前者比后者早多少个自然日？"


@pytest.fixture
def events(rows):
    original = rows[0]
    report = dict(
        original,
        id="r",
        source="项目记录.docx",
        locator="body[8]",
        text="水质样品于2024年2月28日由独立检测中心出具了《水质检测报告》（结论另见附件）。",
    )
    meeting = dict(
        report,
        id="m",
        locator="body[3]",
        text="依据有关规定，业主于2024年3月1 日组织召开了东区泵站工程验收评审会，各方出席。",
    )
    return [meeting, report]


def test_event_roles_are_in_original_sources_and_gap_crosses_leap_day(events):
    before = deepcopy(events)
    answer = event_interval_answer(EVENT, events)
    assert events == before
    assert answer["sources"] == events[::-1]
    assert [p["evidence_ids"] for p in answer["paragraphs"]] == [
        ["r"],
        ["m"],
        ["r", "m"],
    ]
    assert [p["text"] for p in answer["paragraphs"]] == [
        "报告于2024年2月28日出具。",
        "会议于2024年3月1日召开。",
        "报告出具比会议召开早2个自然日。",
    ]
    assert answer["missing"] == []


def test_quoted_report_title_and_actual_actions_after_named_events(events):
    q = "《水质检测报告》出具日、泵站工程验收评审会召开日分别是哪天？二者相隔几天？"
    events[1]["text"] = "《水质检测报告》于2023年12月31日正式出具。"
    events[0]["text"] = "泵站工程验收评审会于2024年1月1日举行。"
    assert "相隔1天" in event_interval_answer(q, events)["paragraphs"][-1]["text"]


def test_explicit_project_abbreviation_and_same_day(events):
    events[0]["text"] = (
        "2024年2月28日，主办单位召开了东区泵（XYZ）站工程建设项目（以下简称“本项目”）验收评审会。"
    )
    assert event_interval_answer(EVENT, events) is None
    q = EVENT.replace("前者比后者早", "两者相隔")
    assert "相隔0天" in event_interval_answer(q, events)["paragraphs"][-1]["text"]


@pytest.mark.parametrize(
    "replace_with",
    [
        ("水质检测报告", "检测报告"),
        ("水质检测报告", "气体检测报告"),
        ("项目记录", "项目汇报"),
        ("泵站工程", "园区工程"),
        ("评审会", "论证会"),
        ("自然日", "工作日"),
        ("自然日", "日历周"),
        ("出具", "拟出具"),
        ("哪天开", "是否召开"),
        ("前者比后者早", "后者比前者早"),
        ("自然日？", "自然日，谁主持？"),
        ("自然日？", "自然日，出具单位是哪家？"),
        ("自然日？", "自然日（含首日）？"),
        ("哪天出具", "哪天召开"),
    ],
)
def test_event_unknown_subject_conflicting_role_and_extra_requests(
    events, replace_with
):
    assert event_interval_answer(EVENT.replace(*replace_with), events) is None


@pytest.mark.parametrize(
    "index,old,new",
    [
        (1, "于", "拟于"),
        (1, "于", "预计于"),
        (1, "于", "应于"),
        (1, "于", "原定于"),
        (0, "于", "计划于"),
        (0, "于", "拟于"),
        (0, "召开了", "决定召开"),
        (0, "召开了", "没有召开"),
        (0, "出席", "出席，会议取消"),
        (0, "3月1 日", "2月27日"),
        (0, "3月1 日", "2月30日"),
        (0, "3月1 日", "3月1日、3月8日"),
        (1, "出具了", "收到"),
        (1, "出具了", "未出具"),
        (1, "出具了", "出具了《其他检测报告》及"),
        (1, "28日", "28日后"),
        (1, "水质检测报告", "其他报告"),
        (0, "泵站工程", "西区改造"),
        (1, "水质样品", "2024年2月15日取得水质样品后"),
    ],
)
def test_event_is_not_a_date_near_a_title(events, index, old, new):
    events[index]["text"] = events[index]["text"].replace(old, new)
    assert event_interval_answer(EVENT, events) is None


@pytest.mark.parametrize(
    "meta",
    [
        {"document_revision": 2},
        {"document_id": "replacement"},
        {"sha256": "other"},
        {"source": "其他意见.docx"},
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第五条"},
        {"id": "r"},
        {"id": ""},
        {"kind": "table"},
    ],
)
def test_no_cross_document_or_unverified_revision(events, meta):
    events[0].update(meta)
    assert event_interval_answer(EVENT, events) is None


@pytest.mark.parametrize("index", [0, 1])
def test_repeated_or_missing_event_rejected(events, index):
    assert event_interval_answer(EVENT, events[index : index + 1]) is None
    extra = dict(events[index], id="extra", locator="body[10]")
    extra["text"] = extra["text"].replace("2024", "2022")
    assert event_interval_answer(EVENT, events + [extra]) is None


FOLLOW_UP = (
    "设备联调是哪天开展的？质量组又是什么时候复查整改项目的？两次活动相差几个自然日？"
)


@pytest.fixture
def follow_up(rows):
    def part(doc, index, text):
        return dict(
            doc, id=f"{doc['document_id']}-{index}", locator=f"body[{index}]", text=text
        )

    a, b = rows[:2]
    project = "东区扩建工程 · WH-1028 / "
    return [
        part(a, 1, project + "记录第1号"),
        part(a, 2, "2024年2月28日，业主单位开展东区扩建工程设备联调。质检人员参加。"),
        part(b, 1, project + "复查第3号"),
        part(b, 2, "质量组于2024年3月1日复查设备联调及线路检查整改项目。"),
        part(b, 8, "下次复查暂定于2024年3月20日。"),
        part(b, 10, "2024年3月3日"),
    ]


def test_follow_up_binds_roles_across_matching_projects_before_top_k(follow_up):
    from safety_report.qa_openrag import compute_answer

    untouched = deepcopy(follow_up)
    mode, answer = compute_answer(FOLLOW_UP, follow_up[::-1], 2)
    assert mode == "calendar_interval"
    assert follow_up == untouched
    first, second = follow_up[1], follow_up[3]
    assert answer["sources"] == [first, second] and not answer["missing"]
    assert [p["text"] for p in answer["paragraphs"]] == [
        "设备联调于2024年2月28日开展。",
        "质量组于2024年3月1日复查整改项目。",
        "两个事件相隔2个自然日。",
    ]
    assert [p["evidence_ids"] for p in answer["paragraphs"]] == [
        [first["id"]],
        [second["id"]],
        [first["id"], second["id"]],
    ]
    assert interval_answer(FOLLOW_UP, follow_up, 1) is None
    assert interval_answer(FOLLOW_UP, [first, second], 8) is None
    assert event_interval_answer(FOLLOW_UP, [first, second]) is None


def test_follow_up_alternate_syntax_year_boundary_and_same_day(follow_up):
    q = "请整理工程时间线。消防演练何时组织，运维部何时复核遗留问题？两者间隔多少自然日？"
    for i in (0, 2):
        follow_up[i]["text"] = "项目编号：AZ-0548"
    follow_up[1]["text"] = "运营公司于2023年12月31日组织了消防演练。"
    follow_up[3]["text"] = "2024年1月1 日，运维部复核消防演练的遗留问题。"
    assert "相隔1个自然日" in interval_answer(q, follow_up, 8)["paragraphs"][-1]["text"]
    follow_up[1]["text"] = "运营公司于2024年1月1日组织了消防演练。"
    assert "相隔0个自然日" in interval_answer(q, follow_up, 8)["paragraphs"][-1]["text"]


@pytest.mark.parametrize(
    ("index", "old", "new"),
    [
        (0, "WH-1028", "WH-1030"),
        (2, "东区", "西区"),
        (2, "东区扩建工程 · WH-1028", "其他记录"),
        (1, "东区", "北区"),
        (1, "开展", "拟开展"),
        (1, "开展", "未开展"),
        (1, "2月28日", "2月30日"),
        (1, "28日", "28日后"),
        (1, "28日", "28日、29日"),
        (1, "质检人员参加", "随后取消"),
        (3, "质量组", "试验组"),
        (3, "于", "定于"),
        (3, "于", "原定于"),
        (3, "复查", "准备复查"),
        (3, "复查", "没有复查"),
        (3, "复查", "提交"),
        (3, "设备联调", "设备采购"),
        (3, "整改项目", "技术文件"),
        (3, "3月1日", "2月27日"),
        (3, "3月1日", "3月1日和3月3日"),
    ],
)
def test_follow_up_declines_ambiguous_or_inconsistent_records(
    follow_up, index, old, new
):
    follow_up[index]["text"] = follow_up[index]["text"].replace(old, new)
    assert interval_answer(FOLLOW_UP, follow_up, 8) is None


@pytest.mark.parametrize(
    "change",
    [
        {"document_revision": 2},
        {"document_id": "other"},
        {"sha256": "different"},
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第二条"},
        {"source": "记录.xlsx"},
        {"kind": "table"},
        {"offset": 300},
        {"id": ""},
    ],
)
def test_follow_up_checks_both_document_revisions(follow_up, change):
    follow_up[3].update(change)
    assert interval_answer(FOLLOW_UP, follow_up, 8) is None


def test_follow_up_declines_another_occurrence_and_extra_questions(follow_up):
    for old, new in (
        ("自然日", "工作日"),
        ("自然日", "自然日（含首日）"),
        ("自然日？", "自然日？谁负责？"),
        ("质量组", "运维组"),
        ("复查", "检查"),
        ("设备联调", "工厂联调"),
    ):
        assert interval_answer(FOLLOW_UP.replace(old, new), follow_up, 8) is None
    extra = dict(follow_up[1], id="again", locator="body[11]")
    extra["text"] = extra["text"].replace("28日", "29日")
    assert interval_answer(FOLLOW_UP, follow_up + [extra], 8) is None


def test_shared_date_is_not_a_project_number_and_conflicting_titles_fail(follow_up):
    for i, place in ((0, "东区"), (2, "西区")):
        record = follow_up[i]
        title = place + record["source"].removesuffix(".docx")
        follow_up.append(dict(record, id=f"title{i}", locator="body[0]", text=title))
    assert interval_answer(FOLLOW_UP, follow_up, 8) is None
    for i in (0, 2):
        follow_up[i]["text"] = follow_up[i]["text"].replace("WH-1028", "2024-03-01")
    assert interval_answer(FOLLOW_UP, follow_up[:-2], 8) is None


@pytest.fixture
def checked_days(rows):
    a, b = rows[:2]
    known = {
        "a": dict(
            a,
            id="a",
            text="2024年2月28日16时09分，检修组在二楼查验承包方提交的竣工图。照片存档。",
        ),
        "b": dict(
            b,
            id="b",
            text="东桥运营公司采购部于2024年3月1日完成备件签收。返修件不在本批次。",
        ),
    }
    verified = [
        {"text": "检修组查验竣工图日期为2024年2月28日。", "evidence_ids": ["a"]},
        {
            "text": "东桥运营公司采购部于2024年3月1日完成备件签收。",
            "evidence_ids": ["b"],
        },
    ]
    return {
        "question": "检修组查验竣工图与采购部完成备件签收分别是什么时间？相差多少个自然日？",
        "verified": verified,
        "paragraph": {"text": "两天相隔2个自然日。", "evidence_ids": ["b", "a"]},
        "known": known,
    }


def test_calendar_difference_needs_two_verified_events_and_both_sources(checked_days):
    original = deepcopy(checked_days)
    assert natural_day_support(**checked_days) is True
    assert checked_days == original
    checked_days["paragraph"].update(
        text="检修组查验竣工图与采购部完成备件签收相差2个自然日。",
        evidence_ids=["a", "b"],
    )
    assert natural_day_support(**checked_days) is True
    checked_days["paragraph"]["text"] = (
        "采购部完成备件签收与采购部完成备件签收相差2个自然日。"
    )
    assert natural_day_support(**checked_days) is False


@pytest.mark.parametrize(
    ("start", "end", "count"),
    [
        ("2023年12月31日", "2024年1月1日", 1),
        ("2026年5月1日", "2026年5月1日", 0),
        ("2023年3月1日", "2024年3月1日", 366),
        ("2025年3月1日", "2025年2月28日", 1),
    ],
)
def test_calendar_delta_exact_dates_no_inclusive_count(checked_days, start, end, count):
    for index, (uid, old, new) in enumerate(
        [("a", "2024年2月28日", start), ("b", "2024年3月1日", end)]
    ):
        for row in [checked_days["verified"][index], checked_days["known"][uid]]:
            row["text"] = row["text"].replace(old, new)
    checked_days["paragraph"]["text"] = f"两个日期间隔为{count}个自然日。"
    assert natural_day_support(**checked_days) is True
    checked_days["paragraph"]["text"] = f"相隔{count + 1}个自然日。"
    assert natural_day_support(**checked_days) is False


@pytest.mark.parametrize(
    "claim",
    [
        "两天未相隔2个自然日。",
        "两者相隔约2个自然日。",
        "两者相隔-2个自然日。",
        "相差2天。",
        "两日期相差2个工作日。",
        "两日期间隔48小时。",
        "两者相差2.0个自然日。",
        "两天相隔2个自然日和1小时。",
        "两天相隔2个自然日，验收合格。",
        "两者相差2个自然日（含首日）。",
        "两天相隔2个自然日。已批准。",
        "两次签收相隔2个自然日。",
        "两者至少相隔2个自然日。",
    ],
)
def test_natural_day_difference_does_not_license_other_claims(checked_days, claim):
    checked_days["paragraph"]["text"] = claim
    assert natural_day_support(**checked_days) is False


@pytest.mark.parametrize(
    "constraint",
    ["含首尾", "扣除节假日", "按24小时算", "不按自然日", "预计日期", "只计工作日"],
)
def test_natural_day_question_must_be_unambiguous(checked_days, constraint):
    checked_days["question"] += constraint
    assert natural_day_support(**checked_days) is False


@pytest.mark.parametrize(
    ("uid", "old", "new"),
    [
        ("a", "28日", "29日"),
        ("a", "28日", "30日"),
        ("a", "查验", "没有查验"),
        ("a", "检修组", "项目组"),
        ("a", "竣工图", "施工图"),
        ("a", "查验", "拟查验"),
        ("a", "16时09分", "至3月1日"),
        ("a", "竣工图。", "竣工图。2024年2月27日另行检查。"),
        ("b", "于", "计划于"),
        ("b", "于", "应于"),
        ("b", "1日", "1日后"),
        ("b", "完成", "未完成"),
        ("b", "采购部", "办公室"),
        ("b", "备件签收", "货物采购"),
    ],
)
def test_difference_date_and_event_must_match_actual_record(
    checked_days, uid, old, new
):
    row = checked_days["known"][uid]
    row["text"] = row["text"].replace(old, new)
    assert natural_day_support(**checked_days) is False


@pytest.mark.parametrize(
    "ids", [[], ["a"], ["a", "a"], ["a", "b", "a"], ["a", "missing"], ["a", "c"]]
)
def test_natural_day_exact_citation_pair(checked_days, ids):
    checked_days["known"]["c"] = dict(checked_days["known"]["b"], id="c")
    checked_days["paragraph"]["evidence_ids"] = ids
    assert natural_day_support(**checked_days) is False


def test_natural_day_rejects_unverified_duplicate_and_wrong_scope(checked_days):
    facts = checked_days["verified"]
    for invalid in (
        [],
        facts[:1],
        facts + [facts[0]],
        [facts[0], facts[0]],
        [dict(facts[0], evidence_ids=["a", "b"]), facts[1]],
    ):
        assert natural_day_support(**{**checked_days, "verified": invalid}) is False
    a, b = checked_days["known"].values()
    for change in [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第一条"},
        {"document_id": b["document_id"]},
        {"source": b["source"]},
        {"id": "other"},
    ]:
        assert (
            natural_day_support(
                **{**checked_days, "known": {"a": dict(a, **change), "b": b}}
            )
            is False
        )
    checked_days["paragraph"]["text"] = "共采购备件2件。"
    assert natural_day_support(**checked_days) is None


@pytest.mark.parametrize("days", [1, 2])
def test_generated_day_difference_after_individual_fact_validation(checked_days, days):
    from safety_report.knowledge_qa import answer_question

    # The wrong interval also occurs as a calendar day in the second source.
    last = dict(checked_days["paragraph"], text=f"两天相隔{days}个自然日。")
    original = [*checked_days["verified"], last]
    answer = answer_question(
        checked_days["question"],
        list(checked_days["known"].values()),
        {"enterprise_fact_qa": True, "qa_evidence_review": True},
        complete=lambda *args, **kwargs: {
            "paragraphs": deepcopy(original),
            "missing": [],
        },
    )
    assert answer["paragraphs"] == (original if days == 2 else original[:2])
    assert bool(answer["missing"]) == (days != 2)


def test_derive_missing_difference_for_named_events_only(checked_days):
    question = checked_days["question"]
    facts = checked_days["verified"]
    sources = checked_days["known"]
    before = deepcopy(checked_days)
    result = derived_interval(question, facts, sources)
    assert checked_days == before
    assert result == {"text": "两个日期相隔2个自然日。", "evidence_ids": ["a", "b"]}
    assert natural_day_support(question, facts, result, sources) is True
    assert derived_interval(question, facts[::-1], sources) is None
    assert derived_interval(question, facts[:1], sources) is None
    assert derived_interval(question, [*facts, result], sources) is None


def test_derive_calendar_days_only_when_stated_clock_matches(checked_days):
    facts = checked_days["verified"]
    sources = checked_days["known"]
    q = "检修组查验竣工图和采购部完成备件签收分别是哪天？两天相隔多少个自然日，按日期相减算。"
    facts[0]["text"] = "检修组查验竣工图是2024年2月28日16时09分。"
    facts[1]["text"] = "采购部完成备件签收是2024年3月1日。"
    original = facts[0]["text"]
    assert derived_interval(q, facts, sources)["evidence_ids"] == ["a", "b"]
    for changed in (
        "16时08分",
        "16时",
        "25时09分",
        "16时99分",
        "16时09分后",
        "16时09分，已合格",
    ):
        facts[0]["text"] = original.replace("16时09分", changed)
        assert derived_interval(q, facts, sources) is None


@pytest.mark.parametrize(
    "query",
    [
        "检修组查验竣工图与采购部完成备件签收分别是什么时间？",
        "检修组查验竣工图与采购部完成备件签收相隔几个工作日？",
        "检修组查验竣工图与采购部完成备件签收相隔几个自然日，含首尾？",
        "检修组查验竣工图与采购部完成备件签收相隔几个自然日？谁负责？",
        "检修组查验竣工图与采购部完成备件签收相隔几个自然日？与付款又相隔几个自然日？",
        "检修组查验竣工图与财务部完成备件签收相差多少自然日？",
        "检修组查验竣工图与采购部完成备件签收延期几个自然日？",
        "签约与验收相差多少个自然日？",
        "两天相隔几个自然日？",
    ],
)
def test_derive_declines_mismatched_events_and_ambiguous_requests(checked_days, query):
    assert (
        derived_interval(query, checked_days["verified"], checked_days["known"]) is None
    )


def test_derive_requires_one_original_reference_per_event(checked_days):
    q = checked_days["question"]
    a, b = checked_days["verified"]
    sources = checked_days["known"]
    for ids in ([], ["a", "b"], ["b"], ["unknown"]):
        assert derived_interval(q, [dict(a, evidence_ids=ids), b], sources) is None
    for text in (
        "检修组于2024年2月28日拟查验竣工图。",
        "检修组于2024年2月27日查验竣工图。",
        "检修组于2024年2月28日查验合同。",
    ):
        sources["a"]["text"] = text
        assert derived_interval(q, [a, b], sources) is None


def _linked(bridge=False):
    known, facts = {}, []

    def put(uid, pairs, fact):
        doc = "乙" if uid == "c" else "甲"
        rows = [list(pairs), list(pairs.values())]
        known[uid] = {
            "id": uid,
            "source": doc + ".docx",
            "document_id": doc,
            "document_revision": 1,
            "locator": f"body[{ord(uid)}]",
            "sha256": doc,
            "library": "internal",
            "corpus": "project",
            "kind": "table",
            "table_start_row": 2,
            "table_rows": rows,
            "raw_text": "\n".join(" | ".join(row) for row in rows),
            "text": " | ".join(f"{k}={v}" for k, v in pairs.items()),
        }
        facts.append({"text": fact, "evidence_ids": [uid]})

    if bridge:
        put(
            "a",
            {"任务编号": "AV-37", "复查批号": "JT-801"},
            "AV-37对应的复查批号是JT-801。",
        )
        put(
            "b",
            {"任务编号": "AV-37", "交接日期": "2月16日"},
            "AV-37的交接日期是2月16日。",
        )
        q = "AV-37对应的复查批号是什么？复核在交接前还是交接后，相差几天？"
        gap = "复核在交接后，相差13天。"
    else:
        put(
            "b",
            {
                "任务编号": "AV-37",
                "任务名称": "校准",
                "交接日期": "2月16日",
                "复查批号": "JT-801",
            },
            "校准 AV-37 的二月交接日期为2月16日，复查批号为JT-801。",
        )
        q = "校准 AV-37 从二月交接到对应复核相隔多少个自然日？按日期相减。"
        gap = "2月29日减去2月16日相隔13个自然日。"
    put("c", {"原批号": "JT-801", "复核日期": "2月29日"}, "JT-801的复核日期是2月29日。")
    known["c"].update(
        qa_followup="linked",
        qa_link_code="jt-801",
        qa_link_from="av-37",
        qa_link_date="2024年2月29日",
        qa_link_origin="a" if bridge else "b",
    )
    return q, facts, {"text": gap, "evidence_ids": ["b", "c"]}, known


@pytest.mark.parametrize("bridge", [True, False])
def test_linked_day_both_paths(bridge):
    q, facts, claim, known = _linked(bridge)
    assert linked_day_support(q, facts, claim, known) is True
    claim["evidence_ids"].reverse()
    assert linked_day_support(q, facts, claim, known) is True
    for ids in (["c"], ["b", "b"], ["c", "a"], ["b", "c", "a"]):
        assert (
            linked_day_support(q, facts, claim | {"evidence_ids": ids}, known) is False
        )
    for wrong in (
        "复核在交接前，相差13天。",
        "2月16日减去2月29日相隔13个自然日。",
        claim["text"].replace("13", "12"),
    ):
        assert linked_day_support(q, facts, claim | {"text": wrong}, known) is False
    for extra in ("仅算工作日", "包括首尾", "跨月", "按三月算", "去掉周末"):
        assert linked_day_support(q + extra, facts, claim, known) is None


@pytest.mark.parametrize(
    ("i", "old", "new"),
    [
        (0, "JT-801", "JT-810"),
        (1, "2月16日", "2月17日"),
        (2, "复核", "复查"),
        (2, "JT-801", "JT-810"),
    ],
)
def test_linked_day_wrong_field_date_or_key(i, old, new):
    q, facts, claim, known = _linked(True)
    facts[i]["text"] = facts[i]["text"].replace(old, new)
    assert linked_day_support(q, facts, claim, known) is False


@pytest.mark.parametrize(
    "fields",
    [
        {"qa_link_from": "av-38"},
        {"qa_link_code": "jt-881"},
        {"qa_link_origin": "b"},
        {"qa_link_date": "2023年2月29日"},
        {"qa_link_date": "2024年3月31日"},
        {"library": "public"},
        {"source": "待审草案.docx"},
        {"text": "原批号=JT-801 | 复核日期=2月28日"},
        {"table_overflow": True},
        {"raw_text": "不同原文"},
    ],
)
def test_linked_day_ambiguous_record_defers(fields):
    q, facts, claim, known = _linked(True)
    known["c"].update(fields)
    assert linked_day_support(q, facts, claim, known) is None
