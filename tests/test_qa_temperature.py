"""Temperature calculations from synthetic, authorized single-sheet evidence."""

from copy import deepcopy

import pytest

from safety_report.qa_datasheet import datasheet_hits
from safety_report.qa_temperature import temperature_answer

QUESTION = "按示例醇说明书的理化特性，熔点和沸点各是多少摄氏度？这两个读数相差多少度？"
PAIR = "熔点（℃）：－8.35\n沸点 (°C) : 96.1"


def evidence(text=PAIR, **kw):
    return {
        "id": "physical",
        "document_id": "sheet",
        "document_revision": 8,
        "source": "示例醇.pdf",
        "locator": "page[6]",
        "sha256": "a" * 64,
        "library": "internal",
        "qa_datasheet": True,
        "qa_product": "示例醇",
        "text": text,
        **kw,
    }


def test_exact_values_share_one_original_reference_and_survive_sds_routing():
    page = evidence(
        "第九部分：理化特性\n主要成分：纯品\n外观与性状：液体\npH：\n" + PAIR
    )
    title = evidence("安全技术说明书\n产品名称：示例醇", id="first", locator="page[1]")
    for row in (page, title):
        del row["qa_product"], row["qa_datasheet"]
    routed = datasheet_hits(QUESTION, [title, page], 8)
    assert routed
    before = deepcopy(routed)
    answer = temperature_answer(QUESTION, routed)
    assert routed == before
    assert answer["sources"] == [routed[0]]
    assert answer["sources"][0]["text"] == page["text"]
    assert not answer["missing"]
    assert [p["text"] for p in answer["paragraphs"]] == [
        "熔点为-8.35℃。",
        "沸点为96.1℃。",
        "两项读数相差104.45℃。",
    ]
    assert all(p["evidence_ids"] == ["physical"] for p in answer["paragraphs"])


@pytest.mark.parametrize(
    "q,body,delta",
    [
        (
            "示例醇的沸点与熔点相差多少度？",
            "熔 点 ： − 0.2 ° C\n\n沸点： + 0.1 摄氏度",
            "0.3",
        ),
        ("请计算示例醇的熔点、沸点温差", "沸点为-3.7℃\r\n熔点为 - 11.2 °C", "7.5"),
        ("示例醇的闪点和引燃温度差几度？", "闪点(摄氏度)：15\n引燃温度：50℃", "35"),
        ("示例醇的凝固点及沸点差值是多少？", "凝固点=0.01℃\n沸点=1.11℃", "1.10"),
    ],
)
def test_absolute_difference_preserves_signs_whitespace_and_decimal_precision(
    q, body, delta
):
    result = temperature_answer(q, [evidence(body)])
    assert result["paragraphs"][-1]["text"] == f"两项读数相差{delta}℃。"


@pytest.mark.parametrize(
    "value",
    [
        "0.1至1.1℃",
        "0.1~1.1℃",
        "-4--1℃",
        "≥3℃",
        "<3℃",
        "约15℃",
        "不确定",
        "15±1℃",
        "15℃（估计）",
        "15°F",
        "15K",
        "15",
        "",
        "无资料",
        "1 5℃",
        "-310℃",
        "15℃ (99kPa)",
        "15℃\n（99kPa）",
        "15℃\n±2℃",
        "15℃\n至17℃",
    ],
)
def test_no_unsafe_value_or_unverified_unit(value):
    assert temperature_answer(QUESTION, [evidence("熔点：-1℃\n沸点：" + value)]) is None


@pytest.mark.parametrize(
    "body",
    [
        "熔点(℃)：3",
        "初沸点: 30℃\n熔点: 1℃",
        "产品名称：其他醇\n第九部分：理化特性\n" + PAIR,
        "熔点：1℃\n另一物质：其他醇\n沸点：30℃",
        "测试条件：低压\n" + PAIR,
        "熔点：1℃（95kPa）\n沸点：30℃（105kPa）",
        "熔点（℃）：1°F\n沸点：30℃",
        PAIR + "\n熔点：5℃",
        "示例醇熔点：3℃\n其他醇沸点：5℃",
    ],
)
def test_mixed_subjects_conditions_and_missing_or_conflicting_fields_fall_back(body):
    assert temperature_answer(QUESTION, [evidence(body)]) is None


@pytest.mark.parametrize(
    "change",
    [
        {"document_revision": 9},
        {"document_id": "elsewhere"},
        {"sha256": "b" * 64},
        {"source": "另一文件.pdf"},
        {"qa_product": "其他醇"},
        {"qa_datasheet": False},
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"locator": "body[8]"},
        {"article_label": "第五条"},
        {"sha256": ""},
        {"id": ""},
    ],
)
def test_never_mix_sources_or_unrouted_fields(change):
    second = evidence("另页", **change)
    assert temperature_answer(QUESTION, [evidence(), second]) is None


def test_no_cross_page_join_or_silent_pick_from_disagreeing_values():
    other = {"id": "later", "locator": "page[7]"}
    assert (
        temperature_answer(
            QUESTION, [evidence("熔点: 1℃"), evidence("沸点: 60℃", **other)]
        )
        is None
    )
    assert (
        temperature_answer(
            QUESTION, [evidence(), evidence(PAIR.replace("96.1", "92.4"), **other)]
        )
        is None
    )
    assert (
        temperature_answer(QUESTION, [evidence(), evidence("沸点: 约80℃", **other)])
        is None
    )


@pytest.mark.parametrize(
    "q",
    [
        "示例醇熔点和沸点分别多少？",
        "示例醇和其他醇的熔点和沸点相差多少？",
        "其他醇熔点和沸点的温差是多少？",
        "示例醇的熔点和沸点相差多少华氏度？",
        "示例醇熔点和沸点温差在常压下是多少？",
        "示例醇熔点和沸点的温差、密度各是多少？",
        "示例醇熔点和沸点相差多少度？引用原文",
        "示例醇熔点和熔点的温差是多少？",
    ],
)
def test_no_extra_question_or_other_substance(q):
    assert temperature_answer(q, [evidence()]) is None
