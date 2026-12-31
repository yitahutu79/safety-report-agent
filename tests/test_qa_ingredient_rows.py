"""Artificial fixed-width records for composition extraction."""

import pytest

from safety_report.qa_ingredient_rows import (
    ingredient_bonus,
    ingredient_excerpt,
    ingredient_lookup,
)

Q = "对照两份说明书，CAS 122-33-4 的含量各是多少？"
A = """有害物成分 CAS-No.       含量    GHS
测试组分甲     2 - <7%       测试分类
122-33-4                H111
测试组分乙      8-13%
123-44-5                H222"""
B = """危险成分：
122-33-4  测试组分甲      15-<25%
125-33-0  测试组分乙      5-10%"""
DUAL = "危险组分的 CAS 和 EINECS 分别是什么？占比是多少？"
DETAIL = """危险组分
CAS NO：122-33-4      示例组分    12-14%
EINECS：206-123-5
下一章节"""
NAMED = "成分甲的 CAS 号是什么？它和成分乙的浓度各是多少？"
NAMES = """成分名称      浓度  CAS No.
成分甲  12-29%    122-33-4
成分乙  20-24%    ---
其他  48-56%    ---"""


def row(text, tag="X99", **kwargs):
    return dict(
        {
            "text": text,
            "document_id": tag,
            "library": "internal",
            "qa_datasheet": True,
            "qa_product": tag,
            "source": tag + ".pdf",
            "document_revision": 1,
        },
        **kwargs,
    )


def test_same_cas_in_two_layouts_preserves_each_open_endpoint_and_citation():
    a, b = ingredient_excerpt(Q, A), ingredient_excerpt(Q, B)
    assert a in A and b in B and "H222" not in a and "125-33-0" not in b
    out = ingredient_lookup(Q, {"one": row(a), "two": row(b, "Y95")})
    assert out["missing"] == []
    x, y = out["paragraphs"]
    assert "X99" in x["text"] and "2-<7%" in x["text"] and x["evidence_ids"] == ["one"]
    assert "Y95" in y["text"] and "15-<25%" in y["text"] and y["evidence_ids"] == ["two"]


def test_dual_registry_ids_must_be_on_one_record():
    clip = ingredient_excerpt(DUAL, DETAIL)
    assert clip in DETAIL and "下一章节" not in clip
    out = ingredient_lookup(DUAL, {"one": row(clip)})
    assert all(v in out["paragraphs"][0]["text"] for v in ("122-33-4", "206-123-5", "12-14%"))


def test_never_carry_the_first_identifier_to_the_next_name():
    out = ingredient_lookup(NAMED, {"one": row(NAMES)})
    x, y = out["paragraphs"]
    assert "成分甲" in x["text"] and "122-33-4" in x["text"] and "12-29%" in x["text"]
    assert "成分乙" in y["text"] and "20-24%" in y["text"] and "CAS" not in y["text"]
    assert ingredient_lookup("成分甲和成分乙的CAS号和浓度各是多少？", {"a": row(NAMES)}) is None


@pytest.mark.parametrize(
    "text",
    [
        "毒理学信息\n122-33-4  LD50   5 mg/kg",
        "CAS 122-33-4\n其他成分 4-7%",
        "成分及比例\n122-33-4 124-32-6 化合物 8-10%",
        A.replace("122-33-4", "  122-33-4"),
        B.replace("122-33-4", "9122-33-4"),
        B.replace("15-<25%", "15-<25% 23-27%"),
    ],
)
def test_no_bonus_for_ambiguous_percentages_or_unrelated_mentions(text):
    assert not ingredient_bonus(Q, text)
    assert ingredient_excerpt(Q, text) is None


@pytest.mark.parametrize(
    "q,text",
    [
        ("请查询CAS的本批次实测含量？", B),
        ("成分甲的CAS和浓度上限是什么？", NAMES),
        (DUAL, DETAIL.replace("EINECS", "下一组分\nEINECS")),
        (DUAL, DETAIL + " \nCAS NO: 123-44-5   另一组分  5-9%"),
        (Q, A),
    ],
)
def test_incomplete_or_unsupported_request_goes_back_to_reader(q, text):
    assert ingredient_lookup(q, {"one": row(text)}) is None


def test_other_libraries_and_unrouted_records_are_ignored():
    assert ingredient_lookup(NAMED, {"r": row(NAMES, qa_datasheet=False)}) is None
    assert ingredient_lookup(NAMED, {"r": row(NAMES, library="public")}) is None


def test_expand_product_name_only_if_document_and_question_both_match():
    q = "对照 METAL K-B 82 和 TEST 715 的成分表，CAS 122-33-4 的含量各是多少？"
    rows = {
        "first": row(A, "b82", source="METAL_K-B_82.pdf"),
        "second": row(B, "test715", source="TEST_715.pdf"),
    }
    answer = ingredient_lookup(q, rows)["paragraphs"]
    assert answer[0]["text"].startswith("METAL K-B 82，")
    assert answer[1]["text"].startswith("TEST 715，")
    rows["first"]["source"] = "K-B_82.pdf"
    assert "METAL" not in ingredient_lookup(q, rows)["paragraphs"][0]["text"]
