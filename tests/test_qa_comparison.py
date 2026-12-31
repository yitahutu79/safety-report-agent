"""Cross-checks on synthetic document pairs. No search or model calls."""

import pytest

from safety_report.qa_comparison import comparison_lookup


def doc(label, text, **kw):
    return {
        "source": label + ".docx",
        "document_id": label,
        "document_revision": 1,
        "text": text,
        "locator": "body[5]",
    } | kw


Q = "对照应急预案与验收评价，清洗液180的最大库存量一致吗？"
C = "预评价与安全设施设计对危险化学品是否构成重大危险源的结论一致吗？"
R = C + "给出设计中清洗液的实际量与临界量之比。"
FIRST = "本企业危险化学品储存单元未构成重大危险源。"
SECOND = "该工程危险化学品不构成危险化学品重大危险源。"
RATIO = (
    "物质名称=清洗液-180 | 实际量（t）=1.25 | 临界量（t）=10 | 实际量/临界量=0.125＜1"
)


def pair(a=FIRST, b=SECOND, r=RATIO):
    return {
        "s": doc("预评价", a),
        "p": doc("安全设施设计", b),
        "r": doc("安全设施设计", r),
    }


def mass(left="0.80", right="800", unit="kg"):
    return {
        "a": doc(
            "应急预案",
            f"名称=清洗液-180（试剂10%，水90%） | 单位=kg | 采购量=780 | 最大库存量（t）={left}",
        ),
        "b": doc("验收评价", f"名称=清洗液180 | 单位={unit} | 最大库存量={right}"),
    }


def test_column_overrides_unit_for_another_field_and_keeps_original_values():
    result = comparison_lookup(Q, mass())
    assert not result["missing"]
    a, b, v = result["paragraphs"]
    assert "0.80吨" in a["text"] and a["evidence_ids"] == ["a"]
    assert "800kg" in b["text"] and b["evidence_ids"] == ["b"]
    assert "库存量一致" in v["text"] and v["evidence_ids"] == ["a", "b"]


@pytest.mark.parametrize(
    "value,unit,same",
    [
        ("801", "Kg", False),
        ("800000", "克", True),
        ("0.80", "千克", False),
        ("0.8", "吨", True),
    ],
)
def test_exact_decimal_comparison(value, unit, same):
    verdict = comparison_lookup(Q, mass(right=value, unit=unit))["paragraphs"][-1][
        "text"
    ]
    assert ("不一致" not in verdict) == same


@pytest.mark.parametrize(
    "change",
    [
        ("清洗液180", "清洗液180A"),
        ("清洗液180", "前清洗液180"),
        ("单位=kg", "单位=L"),
        ("单位=kg", "单位=t/a"),
        ("单位=kg", "单位=T"),
        ("单位=kg", ""),
        ("最大库存量", "年库存量"),
        ("800", "约800"),
        ("800", "800吨"),
        ("800", "≤800"),
        ("800", "800 | 最大库存量=90"),
    ],
)
def test_mass_rejects_rates_ambiguous_units_bounds_and_materials(change):
    known = mass()
    known["b"]["text"] = known["b"]["text"].replace(*change)
    assert not comparison_lookup(Q, known)


def test_row_must_be_in_original_and_visible_and_unique():
    rows = [["名称", "单位", "最大库存量"], ["清洗液180", "kg", "800"]]
    known = mass()
    known["b"]["table_rows"] = rows
    assert comparison_lookup(Q, known)
    rows[1][-1] = "804"
    assert not comparison_lookup(Q, known)
    rows[1][-1] = "800"
    rows.append(rows[1])
    assert not comparison_lookup(Q, known)


@pytest.mark.parametrize(
    "q",
    [
        Q + "还要给出位置。",
        Q + "请计算差多少。",
        Q.replace("180", "18"),
        Q.replace("验收评价", "应急预案"),
    ],
)
def test_do_not_answer_extra_fields_or_single_source(q):
    assert comparison_lookup(q, mass()) is None


def test_conclusions_copy_complete_scope_and_ratio_has_own_evidence():
    result = comparison_lookup(R, pair())
    assert not result["missing"]
    a, b, v, r = result["paragraphs"]
    assert FIRST in a["text"] and a["evidence_ids"] == ["s"]
    assert SECOND in b["text"] and b["evidence_ids"] == ["p"]
    assert v["text"].endswith("判断一致。") and v["evidence_ids"] == ["s", "p"]
    assert "0.125<1" in r["text"] and r["evidence_ids"] == ["r"]


@pytest.mark.parametrize(
    "claim",
    [
        "",
        "临界量是指构成重大危险源所规定的最小数值。",
        "若该工程危险化学品构成重大危险源，另行核对。",
        "本公司是否构成重大危险源？",
        "未核实是否构成重大危险源。",
        SECOND + "本公司构成重大危险源。",
    ],
)
def test_ratio_or_definition_never_implies_document_conclusion(claim):
    result = comparison_lookup(R, pair(b=claim))
    assert result["missing"]
    assert [p["evidence_ids"] for p in result["paragraphs"]] == [["s"], ["r"]]


def test_opposite_explicit_polarity_and_scope_mismatch():
    result = comparison_lookup(C, pair(b=SECOND.replace("不构成", "构成")))
    assert result["paragraphs"][-1]["text"].endswith("判断不一致。")
    result = comparison_lookup(C, pair(b=FIRST.replace("储存", "生产")))
    assert result["missing"] and len(result["paragraphs"]) == 2


def test_inconsistent_revision_and_ratio_in_wrong_document():
    records = pair()
    records["r"]["document_revision"] = 2
    assert not comparison_lookup(R, records)["paragraphs"]
    records["r"] = doc("预评价", RATIO)
    result = comparison_lookup(R, records)
    assert result["missing"] and "0.125" not in str(result)


def test_ambiguous_material_and_inverted_comparator():
    for value in (
        RATIO + "\n" + RATIO.replace("180", "340"),
        RATIO.replace("＜", "＞"),
    ):
        result = comparison_lookup(R, pair(r=value))
        assert result["missing"] and "0.125" not in str(result)


def test_equivalent_repetition_preserves_one_citation_but_opposite_or_changed_scope_blocks():
    known = pair()
    repeated = "4）依据《模拟辨识规程》GB123-2000辨识，本企业所涉及的危险化学品储存单元不构成危险化学品重大危险源。"
    known["extra"] = doc("预评价", repeated)
    result = comparison_lookup(C, known)
    assert not result["missing"] and result["paragraphs"][0]["evidence_ids"] == ["s"]
    for extra in [
        repeated.replace("不构成", "构成"),
        repeated.replace("储存单元", "生产单元"),
        FIRST + "仅供参考。",
    ]:
        known["extra"] = doc("预评价", extra)
        assert comparison_lookup(C, known)["missing"]


def test_requested_material_code_cannot_match_a_longer_code():
    assert not comparison_lookup(R.replace("清洗液", "清洗液-180"), pair())["missing"]
    assert comparison_lookup(R.replace("清洗液", "清洗液18"), pair())["missing"]
