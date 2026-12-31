"""No real materials, services or model calls are required."""

import pytest

from safety_report import knowledge_qa
from safety_report.qa_sds_validation import sheet_ids, validation_copy


def passage(text, **extra):
    return {
        "id": "row",
        "source": "示例_ZQ_82_中文.pdf",
        "locator": "page[4]",
        "library": "internal",
        "document_id": "a",
        "document_revision": 3,
        "text": text,
        "clauses": [],
        "qa_datasheet": True,
        **extra,
    }


def accepted(text, answer, **extra):
    src = passage(text, **extra)
    check = validation_copy(answer, [src])
    assert src["text"] == text
    return (
        check is not None
        and knowledge_qa._supported_clauses(*check)
        and knowledge_qa._supported_facts(*check)
    )


def test_title_detection_never_crosses_revision_or_public_regulatory_boundaries():
    item = passage("第7部分：储存", qa_datasheet=False)
    front = {**item, "text": "安全技术说明书", "locator": "page[1]"}
    assert sheet_ids({"a": item}, [front]) == {"a"}
    for extra in [
        {"document_revision": 4},
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"document_id": "b"},
        {"article_label": "第八条"},
        {"locator": "body[1]"},
    ]:
        assert not sheet_ids({"a": {**item, **extra}}, [front])
    assert not sheet_ids({"a": item}, [item])


@pytest.mark.parametrize("tag", ["ZQ 82", "ZQ82", "ZQ-82"])
def test_filename_identifies_grade_not_a_new_number(tag):
    source = "8.1 防护措施\n防护材料：合成橡胶。"
    assert accepted(source, f"{tag} 的第8部分所列防护材料是合成橡胶。")
    assert not accepted(source, f"{tag} 的防护材料厚度为82毫米。")
    assert not accepted(source, f"{tag} 的防护材料厚度为82。")
    assert not accepted(source, "ZQ 83 的防护材料是合成橡胶。")


def test_product_from_catalog_must_not_authorize_extra_numbers():
    source = "物理状态：粉末。"
    assert accepted(source, "F27的物理状态为粉末。", qa_product="f27")
    assert not accepted(
        source, "F27的物理状态为粉末。", qa_product="f27", qa_datasheet=False
    )
    assert not accepted(source, "F27的物理状态为粉末，密度为27。", qa_product="f27")


def test_dotted_section_is_not_a_statute_or_a_numeric_source():
    body = "4.5 接触防护\n警示词：危险。"
    assert accepted(body, "第 4.5 节的警示词是危险。")
    assert not accepted(body, "第4.6节的警示词是危险。")
    assert not accepted(body, "第4.5条的警示词是危险。")
    assert not accepted("密度 4.5 克/立方厘米。", "第4.5节提及密度。")
    assert not accepted("4.5 克/立方厘米。", "第4.5节提及立方厘米。")
    assert not accepted(body, "警示词为危险，试验值是4.5kg。")


def test_identifiers_must_match_the_whole_code_in_the_cited_body():
    body = (
        "危险性说明 H411 危害水生生物。\n联合国编号 UN 2400。\n试验编号 412 和 2501。"
    )
    assert accepted(body, "危险性说明是H411。")
    assert accepted(body, "联合国编号是UN2400。")
    assert not accepted(body, "危险性说明是H412。")
    assert not accepted(body, "联合国编号是UN2501。")
    assert not accepted(body, "危险性说明是P411。")
    assert not accepted(body, "已登记的CAS号为2400-41-1。")


def test_hazard_code_never_comes_from_filename():
    assert not accepted(
        "危险性说明未列。", "危险性说明代码为H411。", source="SDS_H411.pdf"
    )


def test_complete_percent_range_shares_unit_with_lower_bound_only():
    body = "成分表 组分甲 2.75 - <12.60% 重量百分比"
    assert accepted(body, "组分甲浓度为2.75% 至 <12.60%，不包括上限。")
    assert not accepted(body, "组分甲浓度为2.75% 至 12.60%。")
    assert not accepted(body, "组分甲浓度为2.75% 至 <12.60%，上限包括在内。")
    assert not accepted(body, "组分甲浓度为2.75% 至 <12.61%。")
    assert not accepted(
        "组分甲 2.75 -\n组分乙 <12.60%", "组分甲浓度为2.75% 至 <12.60%。"
    )


def test_dates_stay_paired_to_their_own_fields():
    body = "修订日期：19.09.2024\n打印日期：21.10.2025"
    assert accepted(body, "修订日期为2024年9月19日，打印日期为2025年10月21日。")
    assert not accepted(body, "打印日期为2024年9月19日。")
    assert not accepted(body, "修订日期为2025年9月21日。")
    assert not accepted("打印日期：01.05.2023", "打印日期为2023年5月1日。")
    assert accepted("打印日期：01.05.2023", "打印日期为01.05.2023。")


def test_version_is_not_a_regulation_or_a_value():
    body = "版本：3.5.2"
    assert accepted(body, "版本号为3.5.2。")
    assert not accepted(body, "版本号为3.5.3。")
    assert not accepted(body, "闪点为3.5℃。")


def run_question(monkeypatch, q, rows, text, missing=None):
    from safety_report import qa_context_window, qa_packing, qa_signals

    monkeypatch.setattr(qa_packing, "compact_evidence", lambda question, hits: hits)
    monkeypatch.setattr(
        qa_context_window, "complete_context", lambda q, hits, packed: packed
    )
    monkeypatch.setattr(qa_signals, "focus_values", lambda q, packed: packed)

    def complete(*args, **kwargs):
        if missing:
            return {"paragraphs": [], "missing": missing}
        return {"paragraphs": [{"text": text, "evidence_ids": ["row"]}], "missing": []}

    return knowledge_qa.answer_question(
        q,
        rows,
        {"enterprise_fact_qa": True, "qa_evidence_review": True},
        complete=complete,
    )


@pytest.mark.parametrize(
    "channel,caption,doc,revision,include",
    [
        ("空运", "空运", "a", 3, True),
        ("空运", "海运", "a", 3, False),
        ("空运", "空运", "a", 2, False),
        ("空运", "空运", "b", 3, False),
        ("", "", "a", 3, False),
        (None, None, "a", 3, False),
    ],
)
def test_transport_reference_requires_exact_nonempty_channel_and_revision(
    monkeypatch, channel, caption, doc, revision, include
):
    rows = [
        passage("危险性类别：无。", qa_transport=channel, qa_transport_heading_id="h"),
        passage(
            caption or "标题",
            id="h",
            document_id=doc,
            document_revision=revision,
            qa_transport_heading=caption,
        ),
    ]
    answer = run_question(monkeypatch, "列明危险性类别。", rows, "危险性类别为无。")
    expected = ["row", "h"] if include else ["row"]
    assert [s["id"] for s in answer["sources"]] == expected
    assert answer["paragraphs"][0]["evidence_ids"] == expected


def test_out_of_scope_section_is_a_factual_gap_without_legal_warning(monkeypatch):
    question = "请核对第4.3节的警示内容。"
    rows = [passage("4.4 警示内容\n警示词：危险。")]
    answer = run_question(monkeypatch, question, rows, "第4.3节的警示词为危险。")
    assert not answer["paragraphs"] and not answer["sources"]
    assert not any("条款" in m for m in answer["missing"])
    reply = "第4.4节的警示词为危险。"
    answer = run_question(monkeypatch, question.replace("4.3", "4.4"), rows, reply)
    assert answer["paragraphs"][0]["text"] == reply
    assert answer["sources"][0]["clauses"] == []


def test_gap_preserves_requested_section_but_not_an_invented_statute(monkeypatch):
    question = "请核对第4.3节的警示内容。"
    rows = [passage("4.4 警示内容\n警示词：危险。")]
    request = "需要第 4.3 节的原文。"
    gaps = [request, "补充《示例法规》第三条。", "还缺第4.8节。"]
    answer = run_question(monkeypatch, question, rows, "", gaps)
    assert request in answer["missing"]
    assert not any("示例法规" in m or "4.8" in m for m in answer["missing"])


def test_mentions_of_sds_in_project_reports_do_not_activate_sheet_handling():
    row = passage("请查看本企业安全技术说明书，SDS 已统一归档。", qa_datasheet=False)
    assert not sheet_ids({"row": row}, [row])


def test_numbered_product_requires_the_full_cited_label_and_the_status_cell():
    sheet = "海运：依照相关规则。\n海洋污染物质：无"
    source = "sample_NORTH_LUBE_NO__7_CN.pdf"
    assert accepted(sheet, "NORTH LUBE NO. 7 的结论是“无”。", source=source)
    assert not accepted(sheet, "SOUTH LUBE NO. 7 的结论是“无”。", source=source)
    assert not accepted(sheet, "NORTH LUBE NO. 8 的结论是“无”。", source=source)
    assert not accepted(sheet, "NORTH LUBE NO. 7 的结论是“是”。", source=source)
    assert not accepted(sheet, "NORTH LUBE NO. 7 的粘度是7。", source=source)
    assert not accepted(
        sheet + "\n其他标记：有", "NORTH LUBE NO. 7 的结论是“无”。", source=source
    )
    assert not accepted(
        "海运：无相关资料", "NORTH LUBE NO. 7 的结论是“无”。", source=source
    )


def test_test_points_require_the_same_temperature_and_method_not_just_matching_numbers():
    sheet = (
        "试验编号 [ASTM D-123]\n"
        "粘度：23 cSt (23 mm2/sec) @ 28 C | 4.7 cSt (4.7 mm2/sec) @ 82 C [ASTM D 321]"
    )
    claim = "28℃的粘度是23 cSt，82℃的粘度是4.7 cSt，方法为 ASTM D 321。"
    assert accepted(sheet, claim)
    assert not accepted(sheet, claim.replace("321", "123"))
    assert not accepted(sheet, claim.replace("28℃", "82℃"))
    assert not accepted(sheet, claim.replace("23 cSt", "4.7 cSt"))
    assert not accepted(sheet, claim.replace("28℃", "-28℃"))
    assert not accepted(sheet.replace("@ 28 C", "@ 28 F"), claim)
    assert not accepted("配方编号：28 C", "温度为28℃。")


def test_inventory_quantifiers_are_bound_to_the_matching_code():
    rows = "国家  国家库存  状态\nXX   ABB  并未列出所有成分\nYY   CDD  所有成分均列出"
    assert accepted(rows, "ABB 并未列出所有成分，而 CDD 所有成分均列出。")
    assert not accepted(rows, "ABB 所有成分均列出。")
    assert not accepted(rows, "产品的组分未在当地名录（ABB）中列出。")
    assert not accepted(rows, "CDD 并未列出所有成分。")
    assert not accepted(rows, "ABB 并未列出所有成分。因此 ABB 应当改为全部列出。")
    assert not accepted("ABB 当地名录", "产品的组分未在当地名录（ABB）中列出。")
    assert not accepted("国家库存状态\nABB 并未列出所有成分", "该名录的成分均未列出。")


def test_publication_and_revision_dates_are_not_interchangeable():
    sheet = "发行日期：24.07.2022\n前次修订日期：2020-06-13\n修订日期：2021-07-08"
    assert accepted(sheet, "发行日期是2022年7月24日。")
    assert not accepted(sheet, "修订日期是2020年6月13日。")
    assert not accepted(sheet, "发行日期是2021年7月8日。")


def test_short_name_never_licenses_a_different_document():
    assert not accepted(
        "物性数据为典型值。", "另一份 NORTH OIL NO. 2 的物性数据为典型值。"
    )


def test_standard_celsius_notation_stays_bound_to_its_measurement():
    source = "粘度: 23 mm²/s (28 °C)"
    assert accepted(source, "28℃的粘度为23 mm²/s。")
    assert not accepted(source, "28℃的粘度为28 mm²/s。")


@pytest.mark.parametrize("tag", ["P-47", "H-47"])
def test_short_hyphenated_catalog_model_never_overrides_hazard_codes(tag):
    body = "物理状态：液体。"
    claim = f"{tag} Fluid 的物理状态是液体。"
    opts = {"qa_product": tag.lower() + "fluid"}
    assert accepted(body, claim, **opts)
    assert accepted(body, f"{tag}的物理状态是液体。", **opts)
    assert not accepted(body, claim.replace("Fluid", "Paste"), **opts)
    assert not accepted(body, claim.replace("47", "4"), **opts)
    assert not accepted(body, claim.replace("47", "471"), **opts)
    assert not accepted(body, claim, **opts, qa_datasheet=False)
    assert not accepted(body, f"{tag} Fluid 的温度为47℃。", **opts)
    assert not accepted(body, f"防范说明代码为{tag[0]}471。", **opts)
    assert not accepted(body, f"防范说明代码为{tag[0]}471。", qa_product=f"{tag}1fluid")
