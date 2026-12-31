import pytest

from safety_report.qa_calculation import balance_support

BODY = "本次工程费总额为90.20元。已付预付款70.10元，应从总额中扣除。"


def fact(text, ref="a"):
    return {"text": text, "evidence_ids": [ref]}


def check(
    claim="抵扣预付款后还需支付余款20.10元。", body=BODY, operands=None, **changes
):
    before = [fact("工程费总额为90.20元。"), fact("已付预付款70.10元。")]
    row = {
        "id": "a",
        "library": "internal",
        "kind": "paragraph",
        "text": body,
        "locator": "body[2]",
    }
    return balance_support(
        "总额多少，扣除预付款后的余款多少？",
        before if operands is None else operands,
        fact(claim),
        {"a": row | changes},
    )


def test_recompute_in_decimal_and_bind_to_roles():
    assert check() is True
    assert check("余款是20.1元") is True
    assert check("余款为20.11元") is False
    assert check("余款为90.2元") is False
    assert check(operands=[fact("已付预付款70.1元"), fact("总额90.20元")]) is True
    assert check(operands=[fact("总额为70.10元"), fact("已付90.20元")]) is None


@pytest.mark.parametrize(
    "text",
    [
        BODY.replace("扣除", "不应扣除"),
        BODY.replace("扣除", "核对"),
        BODY.replace("总额为", "总额约为"),
        BODY.replace("90.20元", "90.20万元"),
        BODY.replace("已付", "拟付"),
        BODY + "另付30元。",
        BODY + "预付款已抵扣。",
    ],
)
def test_never_infer_ambiguous_or_additional_amounts(text):
    assert check(body=text) is None


def test_no_bypass_for_unrelated_claims_or_other_records():
    assert check(operands=[fact("总额为90.2元"), fact("已付70.1元", "b")]) is None
    assert check("已支付余款20.10元。") is None
    assert check("余款为20.1元，手续合格。") is None
    assert check("余款为20.1万美元。") is None
    assert check(library="public") is None
    assert check(article_label="第五条") is None
    assert check(locator="video[2]") is None


def run_balance(extra, *, missing=None, body=BODY, **conf):
    from safety_report.knowledge_qa import answer_question

    row = {
        "source": "核算.docx",
        "id": "a",
        "library": "internal",
        "kind": "paragraph",
        "document_id": "r",
        "document_revision": 1,
        "locator": "body[5]",
        "text": body,
    }
    paragraphs = [fact("工程费总额为90.20元。"), fact("已付预付款70.10元。"), *extra]
    return answer_question(
        "工程费总额和预付款多少，扣除预付款后的余款多少元？",
        [row],
        {"enterprise_fact_qa": True, "qa_evidence_review": True, **conf},
        complete=lambda *args, **kwargs: {
            "paragraphs": paragraphs,
            "missing": missing or [],
        },
    )


@pytest.mark.parametrize("value", ["20.10", "20.11", "70.10"])
def test_wiring_rejects_an_incorrect_amount_even_if_present_in_source(value):
    result = run_balance([fact(f"余款为{value}元。")])
    assert len(result["paragraphs"]) == (3 if value == "20.10" else 2)
    assert bool(result["missing"]) == (value != "20.10")


def test_fill_omitted_result_only_for_two_checked_operands():
    extra = fact("扣除已付款后应支付余款20.10元。")
    assert run_balance([])["paragraphs"][-1] == extra
    assert run_balance([fact("应从总额中扣除。")])["paragraphs"][-1] == extra
    assert len(run_balance([], missing=["待核对"])["paragraphs"]) == 2
    assert len(run_balance([], qa_repair=True)["paragraphs"]) == 2


@pytest.mark.parametrize(
    "replacement",
    [
        "不从总额中扣除",
        "暂缓扣除",
        "从下期总额中扣除",
        "另行确认是否扣除",
        "从其他费用中扣除",
    ],
)
def test_no_derived_result_on_ambiguous_instruction(replacement):
    result = run_balance([], body=BODY.replace("应从总额中扣除", replacement))
    assert len(result["paragraphs"]) == 2
