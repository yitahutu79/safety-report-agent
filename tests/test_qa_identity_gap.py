"""Only a specific unsupported identifier request should be short-circuited."""

import pytest

from safety_report.qa_identity_gap import identity_gap
from safety_report.qa_plan_rows import PlanRows


def table(**fields):
    rows = [list(fields), list(fields.values())]
    return {
        "library": "internal",
        "kind": "table",
        "table_rows": rows,
        "text": "\n".join(" | ".join(row) for row in rows),
    }


def note(text):
    return {"library": "internal", "kind": "paragraph", "text": text}


@pytest.mark.parametrize(
    "ask", ["收款账号末四位是什么？", "银行卡号后4位是多少？", "银行账号是多少"]
)
def test_amount_and_ticket_cannot_establish_an_account_number(ask):
    hits = [
        table(收据编号="QT-99", 费用="6300元"),
        note("支付日期以收款账户入账记录为准。"),
    ]
    assert "账号" in identity_gap("QT-99 的" + ask, hits)


@pytest.mark.parametrize(
    "question",
    [
        "订单号A-20的金额多少？",
        "客户登录账号是多少？",
        "请提供发票号码和证书编号分别是什么？",
        "车牌号是多少，什么时候出发？",
        "发票号码怎么填写？",
        "不需要运单号，证书编号是什么？",
        "合同编号和资产编号是多少？",
        "序列号A-9的检修时间是什么？",
    ],
)
def test_filter_or_multiple_requests_do_not_short_circuit(question):
    assert not identity_gap(question, [table(订单号="A-20", 金额="104元")])


@pytest.mark.parametrize(
    "question,label",
    [
        ("登记的车牌号是多少？", "车辆牌照号码"),
        ("设备的序列号是什么？", "序列号"),
        ("运单号是哪个？", "运单编号"),
        ("发票号码是多少？", "发票号码"),
        ("成交的合同编号是什么？", "合同编号"),
    ],
)
def test_unrelated_field_does_not_supply_the_requested_number(question, label):
    assert label in identity_gap(question, [table(申请单号="G36", 总额="150元")])


@pytest.mark.parametrize(
    "evidence",
    [
        table(号牌="青A12345"),
        note("东门岗记录了青A12345。"),
        note("牌照号码见登记凭证"),
        dict(table(客户="知了"), sheet_headers=["车辆编号"]),
        dict(table(条目="甲"), raw_text="车号 B7"),
        dict(table(条目="乙"), table_overflow=True),
        dict(table(条目="丙"), library="public"),
    ],
)
def test_decline_when_other_evidence_or_ambiguity_exists(evidence):
    question = "车辆的车牌号是多少？"
    assert not identity_gap(question, [table(凭据号="T11"), evidence])


def test_plan_needs_both_attached_and_ranked_sources():
    query = "款项对应的收款账号末四位是多少？"
    missing = table(付款单号="R-01", 实付="2400元")
    present = table(收款卡号="****9137")
    for left, right in ((missing, present), (present, missing)):
        rows = PlanRows([left], query, [], {"other": right}, {})
        assert not identity_gap(query, rows)
    rows = PlanRows([missing], query, [], {"other": table(备注="转账")}, {})
    assert "末四位" in identity_gap(query, rows)
    assert not identity_gap("车牌号码是多少？", rows)


def test_all_values_must_be_explicitly_missing():
    query = "请问发票号码是多少？"
    row = table(票号="未登记", 费用="280元")
    assert "发票号码" in identity_gap(query, [row])
    row["table_rows"].append(["XY-33", "120元"])
    row["text"] += "\nXY-33 | 120元"
    assert not identity_gap(query, [row])


def test_prose_alone_does_not_establish_a_table_gap():
    assert not identity_gap("资产编号是什么？", [note("信封于三日前送到")])
