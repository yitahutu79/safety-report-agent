"""Follow-up ranking tests on made-up records, independent of model weights."""

import pytest

from safety_report.qa_followup import supplement
from safety_report.qa_packing import compact_evidence


def row(n, text, **updates):
    return {
        "library": "internal",
        "document_id": "d",
        "document_revision": 3,
        "source": "验证表单.docx",
        "locator": f"body[{n}]",
        "id": f"d:3:{n}",
        "kind": "paragraph",
        "text": text,
    } | updates


def test_date_recovers_same_clause_and_reaches_reader():
    q = "传感器采集工作有遗漏，漏交的是哪天的数据？"
    lead = [
        row(i, f"4月1日项目开始，技术部已接收采集数据，通道{i}工作正常。")
        for i in range(3)
    ]
    extra = row(9, "仪表组仍须补交4月6日的采集数据。")
    trace = {}
    hits = supplement(q, [*lead, extra], lead, 8, trace)
    assert hits[:-1] == lead and len(lead) == 3
    assert hits[-1]["text"] == extra["text"] and "qa_followup" not in extra
    assert trace["followup"] == ["date"]
    assert extra["id"] in {h["id"] for h in compact_evidence(q, hits)}


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"document_revision": 4},
        {"document_id": "other"},
        {"source": "同名副本.docx"},
        {"article_label": "第五条"},
        {"locator": "video[9]"},
        {"qa_block_ids": ["abc"]},
        {"qa_datasheet": True},
        {"kind": "table"},
        {"text": "项目于4月6日启动。采集数据仍须补交。"},
    ],
)
def test_never_reopens_other_sources_or_interprets_unrelated_dates(change):
    q = "传感器采集工作有遗漏，漏交的是哪天的数据？"
    lead = [row(2, "传感器数据按日归档。")]
    extra = row(3, "仪表组仍须补交4月6日的采集数据。") | change
    assert supplement(q, [*lead, extra], lead, 8, {}) == lead


def test_batch_question_is_not_scoped_to_the_first_items_id():
    q = "P-82 有没有重测？实际退库的是哪个编号，退库时需要重新计费吗？"
    lead = [row(1, "P-82 未重测，继续使用。")]
    extra = row(2, "仪表退库时不重新计费，退库编号为P-51。")
    assert supplement(q, [*lead, extra], lead, 1, {}) == lead
    result = supplement(q, [*lead, extra], lead, 8, {})
    assert [h["id"] for h in result] == [lead[0]["id"], extra["id"]]


def test_pick_disposition_for_requested_zone_in_named_file():
    q = "按验证表单复查，C区的放行决定是什么？"
    lead = [
        row(1, "放行须按原定日期办理。"),
        row(2, "别处的记录。", source="备忘录.docx", document_id="b"),
    ]
    extra = row(4, "检查组决定暂缓放行C区的设备。")
    pool = [
        *lead,
        row(3, "同意放行D区并补交文书。"),
        row(5, "检查组昨日已同意放行C区。", source="备忘录.docx", document_id="b"),
        extra,
    ]
    result = supplement(q, pool, lead, 8, {})
    assert result[-1]["id"] == extra["id"]
    assert result[-1]["qa_followup"] == "decision"


def _answer(text, *evidence):
    return {
        "paragraphs": [{"text": text, "evidence_ids": ["1"]}],
        "sources": [row(1, evidence[0])],
        "sent_evidence": [row(i, s) for i, s in enumerate(evidence, 1)],
        "missing": [],
    }


def test_earlier_outcome_cannot_establish_the_next_planned_inspection():
    from safety_report.qa_followup import unsupported_substitution

    q = "后来那次抽检的实际日期和结果呢？"
    text = "抽检在2025年8月10日举行，结果不合格。"
    plan = "下次抽检计划于2025年8月30日进行。"
    assert "实际日期和结论" in unsupported_substitution(q, _answer(text, text, plan))
    assert not unsupported_substitution(
        q, _answer(text, text, plan, "8月28日提前完成，抽检合格。")
    )
    assert not unsupported_substitution(
        q, _answer(text, text, "下次抽检暂定2025年8月1日。")
    )
    assert not unsupported_substitution(
        "第一次抽检的实际日期和结果？", _answer(text, text, plan)
    )


def test_different_identifier_does_not_answer_the_requested_field():
    from safety_report.qa_followup import unsupported_substitution

    q = "能查到出厂序列号吗？"
    text = "批号为EFX2。"
    assert "序列号" in unsupported_substitution(q, _answer(text, text))
    assert not unsupported_substitution("序列号和批号一致吗？", _answer(text, text))
    assert not unsupported_substitution(
        q, _answer("资料未提供序列号，仅提供批号。", text)
    )
    assert not unsupported_substitution(
        q, _answer("序列号为SN-032。", "机身号为SN-032。")
    )


def test_edited_table_and_adoption_proof_require_same_revision_and_object():
    from safety_report.qa_followup import revision_views

    q = "白色滤纸变更后需要多少，首批一共交货多少，还差多少？"
    first = row(
        1,
        "白色滤纸",
        table_rows=[["名称", "交货量"], ["白色滤纸", "3包"]],
        kind="table",
    )
    scope = {"source": "尺寸变更.docx", "document_id": "other"}
    table = row(
        2,
        "新旧数量",
        **scope,
        kind="table",
        table_rows=[["名称", "A版", "B版"], ["白色滤纸", "8包", "5包"]],
    )
    note = row(3, "A版已撤回，按B版执行。", **scope)
    hits = [first, table, note]
    assert revision_views(q, hits, [first]) == [table, note]
    assert not revision_views(
        q, [first, table, note | {"document_revision": 2}], [first]
    )
    assert not revision_views(q.replace("白色滤纸", "蓝色滤纸"), hits, [first])
    assert not revision_views("仅查合同，" + q, hits, [first])
    assert not revision_views(
        q, hits + [row(4, "新增说明按A版执行。", **scope)], [first]
    )


@pytest.mark.parametrize(
    "question,field",
    [
        ("请查收货时间和运单号。", "运单编号"),
        ("发票号码是多少？", "发票号码"),
        ("装车地点和车牌号是什么？", "车辆牌照号码"),
        ("请问证书编号？", "证书编号"),
        ("实际入账日期是哪天，交易流水号是多少？", "实际到账日期和交易流水号"),
    ],
)
def test_identifier_needs_a_value_in_the_excerpt(question, field):
    from safety_report.qa_followup import omitted_identifier

    answer = {
        "paragraphs": [{"text": "计划九月交接。"}],
        "sent_evidence": [row(1, "费用为123456.80元，仓库计划九月交接。")],
    }
    assert omitted_identifier(question, answer) == f"本次引用的片段无法确认{field}。"
    assert omitted_identifier(question, {**answer, "missing": ["待补"]}) is None


@pytest.mark.parametrize(
    "question,excerpt",
    [
        ("车牌号是多少？", "车号详见附件"),
        ("车牌号是多少？", "送货车辆为贵A01234"),
        ("请查一下运单号。", "托运单号码不明"),
        ("发票号码怎么填？", "材料交接后开具"),
        ("不需要发票号码。", "开具部门为财务科"),
        ("证书编号是哪个？", "编号1234567"),
        ("流水号是什么？", "参考号待定"),
    ],
)
def test_identifier_reminder_declines_alternative_values_or_other_requests(
    question, excerpt
):
    from safety_report.qa_followup import omitted_identifier

    answer = {"paragraphs": [{"text": "已登记。"}], "sent_evidence": [row(1, excerpt)]}
    assert omitted_identifier(question, answer) is None


@pytest.fixture
def periods():
    def item(doc, index, text, **fields):
        return row(
            index,
            text,
            document_id=doc,
            source=doc + ".docx",
            id=doc + str(index),
            sha256=doc,
            **fields,
        )

    heading = "东区配送工程 · 项目代码 SN-904 / 附件"
    h1 = item("入库签收单", 1, heading)
    h2 = item("月度规则", 1, heading)
    table = item(
        "入库签收单",
        4,
        "货号 | 签收时间\nB-43 | 4月5日 15:30",
        kind="table",
        table_rows=[["货号", "签收时间"], ["B-43", "4月5日 15:30"]],
    )
    rule = item(
        "月度规则", 4, "以实际签收为准，4月5日16时及此前计入四月，此后列入五月。"
    )
    question = "本次分月结算时，B-43 在哪个月计入？请列出签收时间。"
    return question, [h1, h2, table, rule]


def test_separate_monthly_rule_and_serial_table_reach_reader(periods):
    from safety_report.qa_followup import period_evidence

    q, pool = periods
    trace = {}
    hits = period_evidence(q, pool, [pool[2]], 8, trace)
    assert trace["period_rule"]
    assert [x["qa_followup"] for x in hits] == ["event", "period"]
    assert all("qa_followup" not in x for x in pool)
    assert {h["id"] for h in compact_evidence(q, hits)} == {h["id"] for h in pool[2:]}


@pytest.mark.parametrize(
    "mode",
    [
        "different_code",
        "different_project",
        "restricted",
        "version",
        "duplicate",
        "no_code",
        "named",
        "without_event",
        "different_event",
        "single_doc",
        "singular",
    ],
)
def test_period_rule_does_not_loosen_general_identifier_search(periods, mode):
    from safety_report.qa_followup import period_evidence

    q, pool = periods
    left, right, event, rule = pool
    if mode == "different_code":
        right["text"] = right["text"].replace("904", "903")
    if mode == "different_project":
        right["text"] = right["text"].replace("东区", "西区")
    if mode == "restricted":
        rule["library"] = "public"
    if mode == "version":
        right["document_revision"] = 4
    if mode == "duplicate":
        pool.append(dict(rule, id="alternate", locator="body[9]"))
    if mode == "no_code":
        left["text"] = "工程办理通知"
    if mode == "named":
        q += "仅依据签收记录。"
    if mode == "without_event":
        event.pop("table_rows")
    if mode == "different_event":
        rule["text"] = rule["text"].replace("签收", "复核")
    if mode == "single_doc":
        q += "只看入库签收单。"
    if mode == "singular":
        q = "B-43 签收时间是哪一天？"
    assert period_evidence(q, pool, [event], 8, {}) == [event]


def test_opposite_obligation_needs_shared_evidence_and_matching_subject():
    from safety_report.qa_followup import conflicting_obligation

    first = {"text": "检修组需要提交验收记录。", "evidence_ids": ["a", "b"]}
    other = {"text": "检修组不需要提交验收记录。", "evidence_ids": ["c", "a"]}
    assert conflicting_obligation([first, other])
    assert conflicting_obligation([other, first])
    assert not conflicting_obligation([first, first])
    assert not conflicting_obligation([first, dict(other, evidence_ids=["f"])])
    assert not conflicting_obligation(
        [first, dict(other, text="维护组不需要提交验收记录。")]
    )
    assert not conflicting_obligation(
        [first, dict(other, text="条件不成立时，检修组不需要提交验收记录。")]
    )
    assert not conflicting_obligation(
        [first, dict(other, text="检修组无需提交验收记录副本。")]
    )
