"""Check when a field lookup can safely end an evidence-based answer."""

import pytest

from safety_report.knowledge_qa import answer_question
from safety_report.qa_fields import event_gap, field_instructions, table_lookup


def _table(rows, uid="stock"):
    return {
        "id": uid,
        "document_id": "inventory",
        "document_revision": 1,
        "locator": "body[7]",
        "source": "物资台账.docx",
        "table_rows": rows,
        "text": "\n".join(
            " | ".join(f"{k}={v}" for k, v in zip(rows[0], row)) for row in rows[1:]
        ),
    }


def test_qualified_names_are_distinct_records_even_when_one_is_hidden():
    tab = _table(
        [
            ["库房", "物料", "编号"],
            ["西库", "防护面罩", "Y-46"],
            ["东库", "防护面罩", "Y-67"],
        ]
    )
    question = "东库和西库的防护面罩，编号是什么？"
    assert table_lookup(question, {"stock": tab}) is None
    tab["text"] = tab["text"].splitlines()[0]
    assert table_lookup("东库防护面罩的编号是什么？", {"stock": tab}) is None
    tab["table_rows"][2][2] = ""
    assert table_lookup("东库防护面罩的编号是什么？", {"stock": tab}) is None


def test_a_shared_name_without_a_distinct_key_does_not_prove_a_conflict():
    tab = _table([["物料", "编号"], ["密封垫", "B31"], ["密封垫", "B32"]])
    assert table_lookup("密封垫的编号是什么？", {"stock": tab}) is None


def test_merged_group_headers_also_qualify_a_record():
    tab = _table(
        [
            ["物料", "编号"],
            ["一季度", "一季度"],
            ["矿用电缆", "L-778"],
            ["二季度", "二季度"],
            ["矿用电缆", "L-909"],
        ]
    )
    assert table_lookup("矿用电缆的编号是什么？", {"stock": tab}) is None


def test_require_whole_cells_on_one_line_and_preserve_genuine_conflicts():
    rows = [["物料", "编号"], ["防护面罩", "Y-46"]]
    q = "防护面罩的编号是什么？"
    first = _table(rows)
    assert table_lookup(q, {"stock": first})["paragraphs"] == [
        {"text": "防护面罩的编号为Y-46。", "evidence_ids": ["stock"]}
    ]
    for bad in ("物料=防护面罩 | 编号=Y-460", "物料=防护面罩\n物料=安全钩 | 编号=Y-46"):
        assert table_lookup(q, {"stock": dict(first, text=bad)}) is None
    other = _table([rows[0], ["防护面罩", "Y-83"]], "update")
    answer = table_lookup(q, {"stock": first, "update": other})
    assert len(answer["paragraphs"]) == 2
    assert "不一致" in answer["missing"][0]


@pytest.mark.parametrize(
    "question",
    [
        "防护面罩的编号是什么，领走几套？",
        "防护面罩的编号和领用总计？",
        "防护面罩的编号和发放数量合计是多少？",
    ],
)
def test_no_partial_or_calculated_answer(question):
    tab = _table([["物料", "编号", "已领用"], ["防护面罩", "Y-46", "3套"]])
    assert table_lookup(question, {"stock": tab}) is None


def test_reader_gets_both_qualified_rows_and_zero_quantities():
    tab = _table(
        [
            ["仓库", "物料", "编号", "调拨", "已领用"],
            ["南库", "照明组件", "W-12", "7套", "5套"],
            ["北库", "照明组件", "W-23", "4套", "0套"],
        ]
    )
    q = "请列出南库和北库照明组件的编号，实际领走几套？"
    views = []

    def reader(system, payload, *args, **kwargs):
        views.extend(row["text"] for row in payload["evidence"])
        return {"paragraphs": [], "missing": ["测试占位"]}

    answer_question(q, [tab], {"enterprise_fact_qa": True}, complete=reader)
    assert views == [tab["text"]]


@pytest.mark.parametrize(
    "question",
    [
        "质量复审没通过？请按验收报告说明缺少哪些附图。",
        "稽核未通过，验收会议纪要提出的原因是什么？",
        "审核未通过。验收纪要写的补交时间是哪天？",
        "根据验收记录说明材料未通过验收的原因。",
        "从验收报告核对复测日期。",
    ],
)
def test_document_reference_is_not_an_acceptance_status_request(question):
    assert event_gap(question, [{"text": "复审不通过，附图缺少图例。"}]) is None


@pytest.mark.parametrize(
    "question", ["是否已通过竣工验收？", "验收的具体日期？", "验收正式结论如何？"]
)
def test_actual_acceptance_still_requires_evidence(question):
    assert event_gap(question, [{"text": "后续须提交一份竣工材料。"}])["missing"]
    assert event_gap(question, [{"text": "验收结论为不合格。"}]) is None


def _pricing():
    order = _table(
        [
            ["物资", "原申领量", "调整后申领量", "执行单价"],
            ["防护围裙", "40件", "60件", "9.50元/件"],
        ]
    )
    bill = _table([["物资", "结算金额"], ["防护围裙", "578元"]], "bill")
    bill.update(document_id="bill", source="核算表.docx")
    return {"stock": order, "bill": bill}


@pytest.mark.parametrize(
    "question",
    [
        "请按防护围裙的最新申领量和单价算一遍总额，跟结算金额对一下。",
        "按防护围裙的实际用量复算结算金额。",
        "防护围裙的数量乘以单价，结算金额对不对？",
        "防护围裙的结算金额与采购记录能对上吗？",
        "防护围裙的结算金额跟收货凭证对一对。",
        "防护围裙的结算金额和发货单相符吗？",
        "防护围裙请列出申领量、单价以及结算金额。",
    ],
)
def test_one_booked_amount_is_not_a_calculation_or_reconciliation(question):
    assert table_lookup(question, _pricing()) is None


def test_plain_booked_value_is_still_available():
    result = table_lookup("核算表里防护围裙的结算金额是多少？", _pricing())
    assert result["paragraphs"] == [
        {"text": "防护围裙的结算金额为578元。", "evidence_ids": ["bill"]}
    ]


def test_derived_request_leaves_inputs_and_booked_amount_for_reader():
    known = _pricing()
    views = {}

    def reader(system, payload, *args, **kwargs):
        assert "同时引用参数和对照值的来源" in system
        views.update({row["id"]: row["text"] for row in payload["evidence"]})
        return {"paragraphs": [], "missing": ["测试占位"]}

    answer_question(
        "请用调整后的防护围裙申领量和单价算算费用，核对结算金额。",
        list(known.values()),
        {"enterprise_fact_qa": True},
        complete=reader,
    )
    assert views == {uid: row["text"] for uid, row in known.items()}


def test_no_cross_table_instructions_for_one_source_or_simple_queries():
    known = _pricing()
    assert not field_instructions("核算表里防护围裙的结算金额是多少？", known)
    assert not field_instructions("按数量和单价复算费用。", {"stock": known["stock"]})


@pytest.mark.parametrize(
    "question",
    [
        "本月防护围裙能计多少件？执行单价也列一下。",
        "防护围裙可结算几件，执行单价呢？",
        "防护围裙的计量数量和执行单价是多少？",
        "防护围裙的执行单价和含税金额是多少？",
        "防护围裙按执行单价应付多少钱？",
        "按执行单价推算防护围裙的总额。",
        "用防护围裙的执行单价推算本期应收。",
    ],
)
def test_price_column_cannot_answer_quantity_or_extended_cost(question):
    assert table_lookup(question, _pricing()) is None


@pytest.mark.parametrize(
    "question",
    [
        "防护围裙的执行单价是多少钱？",
        "计量约定中防护围裙的执行单价是多少？",
        "工程量清单上防护围裙的执行单价呢？",
    ],
)
def test_simple_unit_price_still_projects_the_original_column(question):
    assert table_lookup(question, _pricing())["paragraphs"] == [
        {"text": "防护围裙的执行单价为9.50元/件。", "evidence_ids": ["stock"]}
    ]


def test_complete_explicit_price_rectangle_still_projects():
    tab = _table([["物资", "数量", "含税单价"], ["棉布手套", "3双", "4元/双"]])
    result = table_lookup("棉布手套的数量和含税单价是多少？", {"stock": tab})
    assert result["paragraphs"] == [
        {"text": "棉布手套的数量为3双，含税单价为4元/双。", "evidence_ids": ["stock"]}
    ]


def test_billable_quantity_and_derived_amount_reach_the_reader():
    known = _pricing()
    evidence = []

    def reader(system, payload, *args, **kwargs):
        evidence.extend(row["id"] for row in payload["evidence"])
        return {"paragraphs": [], "missing": ["测试占位"]}

    answer_question(
        "防护围裙本次应计多少件？请附上执行单价和算出来的含税金额。",
        list(known.values()),
        {"enterprise_fact_qa": True},
        complete=reader,
    )
    assert set(evidence) == set(known)


def test_linked_record_always_defers_before_single_table_projection():
    tab = _table([["物料", "编号"], ["搬运小车", "WX-733"]])
    question = "搬运小车的编号是什么？"
    assert table_lookup(question, {"stock": tab})["paragraphs"]
    linked = {"id": "link", "text": "调拨单", "qa_link_code": "WX-733"}
    assert table_lookup(question, {"stock": tab, "link": linked}) is None


def _appointments():
    return _table(
        [
            ["批次", "复核日期", "复核地点", "电子档号"],
            ["HP-737", "3月9日", "北厂", "E-13"],
            ["HP-773", "3月6日", "西厂", "E-37"],
        ]
    )


def test_expanded_labels_belong_to_the_same_event_and_visible_record():
    query = "调取 HP-737 的复核表，请查看复核日期、地点和对应的电子档号。"
    tab = _appointments()
    answer = table_lookup(query, {"stock": tab})
    assert answer["paragraphs"] == [
        {
            "text": "HP-737的复核日期为3月9日，复核地点为北厂，电子档号为E-13。",
            "evidence_ids": ["stock"],
        }
    ]
    tab["text"] = tab["text"].splitlines()[1]
    assert table_lookup(query, {"stock": tab}) is None


@pytest.mark.parametrize(
    "change",
    ["duplicate", "ambiguous", "absent", "extra", "unrelated", "partial", "other_key"],
)
def test_no_partial_projection_for_unresolved_label_or_identifier(change):
    table = _appointments()["table_rows"]
    query = "调取HP-737的复核表，复核日期、地点和电子档号。"
    if change == "duplicate":
        table.append(["HP-737", "4月2日", "南厂", "E-10"])
    elif change == "ambiguous":
        for row, value in zip(table, ["地点", "一厂", "二厂"]):
            row.append(value)
    elif change == "absent":
        table[1][2] = ""
    elif change == "extra":
        query = query.replace("地点", "地点、经办人")
    elif change == "unrelated":
        table[0][2] = "初核地点"
    elif change == "partial":
        query = query.replace("HP-737", "HP-73")
    elif change == "other_key":
        query = query.replace("复核表", "入库表")
    assert table_lookup(query, {"stock": _table(table)}) is None


def test_month_qualified_fields_stay_bound_through_validation():
    tab = _table(
        [
            ["资产编号", "所属部门", "校准日期", "经办人"],
            ["AY-136", "仪器组", "11月12日", "林宁"],
            ["AY-163", "工程部", "1月15日", "周文"],
        ]
    )
    q = "资产AY-136属于哪个部门？十一月是哪天进行的校准，经办人是谁？"
    answer = answer_question(
        q,
        [tab],
        {"enterprise_fact_qa": True, "qa_evidence_review": True},
        complete=lambda *a, **kw: pytest.fail("unexpected reader call"),
    )
    assert answer["paragraphs"] == [
        {
            "text": "AY-136的所属部门为仪器组，校准日期为11月12日，经办人为林宁。",
            "evidence_ids": ["stock"],
        }
    ]
    assert table_lookup(q.replace("十一月", "一月"), {"stock": tab}) is None
