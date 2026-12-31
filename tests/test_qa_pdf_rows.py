"""Synthetic fixed-layout PDF excerpts. No database or provider is needed."""

import pytest

from safety_report.qa_pdf_rows import project_pdf_rows


def project(text, q="询问提升机的型号、备注、数量"):
    return project_pdf_rows(q, {"text": text, "locator": "page[13]"})


def machinery():
    heading = " 序号       设备名称           规格型号      台数          备注"
    row = "  21      垂直输送机（提升机）       HL-71      5         星云机械有限公"
    return "\n".join(
        [
            "3.5.1 设备方案",
            "表 3-7 生产设备",
            heading,
            " " * heading.index("台数") + "/套",
            "  20       离心机       LX-3        9        创新制造厂",
            row,
            " " * (row.index("星云") + 2) + "司",
            "  22       风机         FX-6        7        春风研究院",
        ]
    )


def test_labeled_row_selected_by_parenthesized_alias():
    result = project(machinery())
    assert "表 3-7 生产设备" in result
    assert result.splitlines()[-1] == (
        "序号=21 | 设备名称=垂直输送机（提升机） | 规格型号=HL-71 | 台数/套=5 | 备注=星云机械有限公司"
    )
    assert "离心机" not in result and "风机" not in result
    assert project(machinery(), "垂直输送机具体配置") == result


@pytest.mark.parametrize(
    "broken",
    [
        lambda s: s.replace("      5", "5"),
        lambda s: s.replace("      5", "    "),
        lambda s: s.replace("      5", "  11  5"),
        lambda s: s.replace(" /套", "      /套"),
        lambda s: s.replace(" 司\n", " 说明\n"),
        lambda s: s.replace(" 司\n", " 司 有限\n"),
        lambda s: s.replace("  22", "  21"),
        lambda s: s.replace("序号", "序列"),
    ],
)
def test_ambiguous_rows_and_continuations_keep_raw_text(broken):
    assert project(broken(machinery())) is None


def test_different_quantity_units_stay_bound_to_their_headers():
    q = "两条生产线中粗砂和细砾各用多少？"
    raw = """表 5.2 原料一览
 序号       材料名称     年消耗量（万t）
   5        粗砂            2.40
   6        石灰            0.17
   7        细砾            0.08
年耗费用见下表。"""
    projected = project(raw, q)
    assert projected.splitlines() == [
        "表 5.2 原料一览",
        "序号=5 | 材料名称=粗砂 | 年消耗量（万t）=2.40万吨",
        "序号=7 | 材料名称=细砾 | 年消耗量（万t）=0.08万吨",
    ]
    assert "2.40千克" in project(raw.replace("万t", "千克"), q)
    assert "2.40吨" in project(raw.replace("万t", "t"), q)
    assert project(raw.replace("万t", "万T"), q) is None
    assert project(raw.replace("万t", "t/h"), q) is None
    assert project(raw.replace("万t", "kg) 用量(m3"), q) is None
    assert project(raw.replace("2.40", "2.40kg"), q) is None
    assert project(raw.replace("石灰", "粗砂"), q) is None
    assert project(raw + "\n序号 名称 成本（元）", q) is None


def test_do_not_override_non_pdf_sources_or_unrelated_questions():
    q = "提升机的数量"
    assert project_pdf_rows(q, {"locator": "body[2]", "text": machinery()}) is None
    assert (
        project_pdf_rows(
            q, {"locator": "page[5]", "text": machinery(), "table_rows": [["x"]]}
        )
        is None
    )
    assert project(machinery(), "主要设备一共有几台？") is None


def test_only_explicit_three_field_equipment_request():
    from safety_report.knowledge_qa import _supported_facts
    from safety_report.qa_pdf_rows import equipment_fields

    q = "提升机的型号是什么？清单列了几台，备注写哪家公司？"
    source = {
        "library": "internal",
        "source": "设备.pdf",
        "text": project_pdf_rows(q, {"locator": "page[3]", "text": machinery()}),
        "qa_pdf_projection": True,
    }
    answer = equipment_fields(q, {"1": source})
    assert answer and "HL-71" in str(answer) and "5台" in str(answer)
    assert _supported_facts(answer["paragraphs"][0]["text"], [source])
    assert not equipment_fields(q, {"1": source, "2": source})
    assert not equipment_fields(q + "实际到货了吗？", {"1": source})
