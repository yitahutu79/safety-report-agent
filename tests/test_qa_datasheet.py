"""Synthetic multi-vendor PDF property lookups."""

import pytest

from safety_report.qa_datasheet import (
    datasheet_hits,
    lookup_properties,
    pack_datasheets,
)


def doc(key, model, body, revision=1):
    return [
        {
            "source": "供方_" + model + ".pdf",
            "id": key + str(n),
            "locator": f"page[{n}]",
            "document_id": key,
            "document_revision": revision,
            "text": value,
            "offset": 0,
            "library": "internal",
        }
        for n, value in enumerate(["安全技术说明书\n产品名称：" + model, body], 1)
    ]


def response(q, rows):
    hits = datasheet_hits(q, rows, 8)
    assert hits
    packed = pack_datasheets(q, hits)
    return lookup_properties(q, {h["id"]: h for h in packed})


def imprint_sheets():
    a = doc("a", "云杉树脂", "甲方服务公司\n2023年4月2日")
    b = doc("b", "白桦胶粉", "乙方服务公司\n2022-05-30")
    a[0]["text"] += "\n红叶有限公司\n2021年5月1日"
    b[0]["text"] += "\n绿叶有限公司\n2020年9月3日"
    return a, b


@pytest.mark.parametrize(
    "query, ids",
    [
        ("云杉树脂的封面、白桦胶粉的末页，各自的公司与日期？", ["a1", "b2"]),
        ("白桦胶粉的首页，云杉树脂的最后一页，厂商和日期分别是什么？", ["b1", "a2"]),
    ],
)
def test_named_pages_survive_ranking_and_cropping(monkeypatch, query, ids):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    a, b = imprint_sheets()
    pool = b[::-1] + a[::-1]
    hits = datasheet_hits(query, pool, 8)
    assert [h["id"] for h in hits] == ids
    assert all(h.get("qa_imprint") for h in hits)
    assert pack_datasheets(query, hits) == hits
    assert all("qa_imprint" not in h for h in pool)


@pytest.mark.parametrize(
    "issue",
    ["ambiguous", "split", "missing", "negative", "budget", "other", "off"],
)
def test_do_not_force_ambiguous_or_incomplete_pages(monkeypatch, issue):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "0" if issue == "off" else "1")
    q = "云杉树脂的封面、白桦胶粉的末页，各自的公司与日期？"
    a, b = imprint_sheets()
    if issue == "ambiguous":
        q = "云杉树脂与白桦胶粉的末页，公司与日期？"
    elif issue == "split":
        b.append(dict(b[-1], id="b3", offset=200))
    elif issue == "missing":
        b[-1]["text"] = "乙方服务公司"
    elif issue == "negative":
        q = "不要看" + q
    elif issue == "budget":
        b[-1]["text"] += "附注" * 1000
    elif issue == "other":
        q += "请另查电话号码。"
    hits = datasheet_hits(q, a + b, 8)
    assert not any(h.get("qa_imprint") for h in hits or [])


def test_each_requested_product_supplies_its_own_row():
    a = doc("a", "Z 32", "气味: 温和\n颜色：浅黄\n闪点:  136℃")
    b = doc("b", "XTA 44 CN", "颜色：无色\n闪点:  142℃")
    c = doc("c", "Z 32A", "颜色：黑色\n闪点:  150℃")
    d = doc("d", "XY-10", "颜色：蓝色\n闪点:  60℃")
    out = response("比较 Z 32、XTA 44 CN 和 XY-10 的闪点，哪种最高？", c + a + b + d)
    assert len(out["paragraphs"]) == 3
    assert "最高" in out["paragraphs"][1]["text"]
    assert set(out["paragraphs"][1]["evidence_ids"]) == {"a2", "b2", "d2"}
    assert all("150" not in p["text"] for p in out["paragraphs"])


@pytest.mark.parametrize("value", ["≥150 ℃", "150°F", "135℃", "150℃ (25°C)"])
def test_no_comparison_of_different_units_bounds_or_ties(value):
    rows = doc("a", "AB 22", "闪点: 135℃") + doc("b", "AB 23", "闪点: " + value)
    assert response("AB 22 与 AB 23 闪点哪种较高？", rows) is None


def test_temperature_specific_properties_never_use_another_temperature():
    rows = doc("a", "D 18", "运动粘度： 12 mm²/s (25 °C)")
    assert response("D18 在50℃时的运动黏度多少？", rows)["missing"]
    assert response("D18 在25℃时的运动黏度多少？", rows)["paragraphs"]


def test_multiple_fields_and_no_borrowing_density_of_vapour():
    rows = doc("a", "M-17", "密度: 1.33 g/ml\n蒸气密度: 5.36\n颜色：乳白色")
    out = response("M-17 的密度和颜色各是多少？", rows)
    assert len(out["paragraphs"]) == 2
    assert "5.36" not in str(out)


def test_site_records_do_not_route_to_datasheet():
    assert (
        datasheet_hits("F31 厂内的实际采购量是多少？", doc("a", "F31", "颜色: 红色"), 8)
        is None
    )


def test_only_matching_identifiers_and_no_revision_merge():
    rows = doc("a", "XY 51", "颜色: 蓝色") + doc("a", "XY 51", "颜色: 白色", revision=2)
    assert not datasheet_hits("XY 51 颜色？", rows, 8)
    assert not datasheet_hits("XY 511 颜色？", rows[:2], 8)
    assert not datasheet_hits(
        "XY 51 颜色？", [{**x, "library": "public"} for x in rows], 8
    )


def test_ambiguous_property_and_unsupported_condition_fall_back():
    rows = doc("d", "VE 12", "颜色：无色\n颜色：浅色")
    assert response("VE 12 的颜色？", rows) is None
    assert response("VE 12 的颜色与危害？", rows) is None


def test_registered_mark_and_short_grade_stay_on_distinct_sheets():
    a = doc("a", "R-67® Dispersion", "运动粘度 76 mm2/s")
    a[0]["text"] = "化学品安全技术说明书\n1.1 产品标识\n注册名称  R-67® Dispersion"
    b = doc("b", "T-25B", "动粘滞率 44 mm2/s")
    c = doc("c", "R-67A", "动粘滞率 84 mm2/s")
    q = "两款乳液中 R-67 Dispersion 和 T-25B 的运动黏度各是多少？"
    hits = datasheet_hits(q, a + b + c, 8)
    assert [h["id"] for h in hits[:2]] == ["a2", "b2"]
    assert {h["document_id"] for h in hits} == {"a", "b"}
    assert not datasheet_hits("R-675 的颜色？", a, 8)


def test_numbered_grade_keeps_family_and_number_together():
    a = doc("a", "FOXTEX ORBIT OIL NO. 3", "气味: 温和")
    b = doc("b", "FOXTEX ORBIT OIL NO. 35", "气味: 清香")
    c = doc("c", "PLUTO OIL NO. 3", "气味: 刺激")
    for q in ["ORBIT OIL NO.3", "Orbit Oil No 3", "ORBIT OIL NO． 3"]:
        assert {
            h["document_id"] for h in datasheet_hits(q + " 气味是什么？", a + b + c, 8)
        } == {"a"}
    for q in [
        "Oil No. 3",
        "ORBIT OIL NO. 31",
        "ORBIT OIL NO. 3.7",
        "FOXTEX ORBIT OIL NO 4",
    ]:
        assert not datasheet_hits(q + "的气味？", a + b + c, 8)


def test_hazard_numbers_and_generic_descriptors_are_not_grades():
    a = doc("a", "M-49 Emulsion", "标签：H420 P301")
    for q in ["Emulsion 的说明书？", "P301 是什么？", "M-491 的危险性？"]:
        assert not datasheet_hits(q, a, 8)


def test_two_ingredients_in_a_single_product_are_not_two_products():
    body = "成分/组成信息\n危险组分 浓度 (% w/w)\n甲物质 1%\n乙物质 2%"
    a = doc("a", "D-12A", body)
    hits = datasheet_hits("D-12A的两种危险组分甲物质和乙物质的质量百分数？", a, 8)
    assert hits and hits[0]["text"] == body
    assert not datasheet_hits("D-12A和另一款产品的闪点是多少？", a, 8)


def test_prioritise_hazard_statements_over_ingredient_codes_and_glossary():
    a = doc("a", "G-29", "GHS标签要素\n危险性说明 H331 环境影响")
    glossary = {
        **a[1],
        "id": "a4",
        "locator": "page[4]",
        "text": "末页 H 代码词汇表 H319 H331 H400",
    }
    components = {
        **a[1],
        "id": "a3",
        "locator": "page[3]",
        "text": "危险组分 浓度和 H 代码 H319",
    }
    assert (
        datasheet_hits("G-29 成品标签的 H 代码？", a + [glossary, components], 8)[0][
            "id"
        ]
        == "a2"
    )


def test_first_page_is_preferred_over_the_repeated_revision_banner():
    a = doc("a", "DA-12", "修订日期：2018-02-01\n最早发布日期：2010-01-01")
    a[0]["text"] += "\n修订日期：2018-02-01"
    assert datasheet_hits("DA-12 本版修订日期是哪天？", a, 8)[0]["id"] == "a1"


def test_chemical_inventories_are_different_from_site_stock():
    a = doc("x", "R-78", "国家库存表\nAB  全部列出")
    assert datasheet_hits("R-78 在国家库存表中的状态？", a, 8)[0]["id"] == "x2"
    assert not datasheet_hits("R-78 当前库存还有多少？", a, 8)


def test_english_title_and_identifier_only_from_first_page():
    a = doc("x", "EX-64", "气味: 清香")
    a[0]["text"] = "SAFETY DATA SHEET\nProduct identifier: Z-98®"
    assert datasheet_hits("Z-98 的气味？", a, 8)[0]["id"] == "x2"
