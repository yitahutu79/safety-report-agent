import pytest
from safety_report.knowledge_qa import answer_question


def forbidden_model(*args, **kwargs):
    pytest.fail("精确问题不应消耗模型额度")


def fallback(*args, **kwargs):
    return {"paragraphs": [], "missing": ["需要专业分析"]}


def cad():
    return [
        dict(id=handle, source="图纸.dwg", locator=f"CAD/Model/entity[{handle}]", text=title)
        for handle, title in [("11", "甲平面图"), ("A1", "乙平面图"), ("B2", "甲平面图"),
                              ("D2", "甲模板平面图"), ("F1", "标高 123.0")]
    ]


def article():
    return dict(id="x", source="测试文件.docx", locator="body[1]",
                text="第一条 为了保障作业安全，减少事故，根据《示例法》等法律、法规，制定本规定。")


def test_cad_two_options_do_not_summarize_extra_titles():
    response = answer_question("平面图标注的是甲还是乙？", cad(), {}, complete=forbidden_model)
    assert response["paragraphs"] == [
        {"text": "甲平面图", "evidence_ids": ["11", "B2"]},
        {"text": "乙平面图", "evidence_ids": ["A1"]},
    ]
    assert not response["missing"]


def test_cad_locators_are_metadata_not_measurements():
    response = answer_question("图纸标注的平面图名称和位置是什么？", cad(), {}, complete=forbidden_model)
    assert len(response["paragraphs"]) == 3
    assert not response["missing"]
    for source in response["sources"]:
        assert any(source["locator"] in p["text"] and source["text"] in p["text"]
                   and source["id"] in p["evidence_ids"] for p in response["paragraphs"])


def test_unasked_relationship_and_ambiguous_drawings_need_analysis():
    for question, sources in [
        ("平面图有哪些？是否符合要求？", cad()),
        ("平面图上建筑的实际位置是什么？", cad()),
        ("平面图有哪些？", [*cad(), dict(cad()[0], source="另一张.dwg", id="new")]),
    ]:
        assert answer_question(question, sources, {}, complete=fallback)["missing"] == ["需要专业分析"]


@pytest.mark.parametrize("q", ["第一条规定的制定目的和法律依据分别是什么？", "第1条的制定依据与目的是什么？"])
def test_purpose_and_basis_come_from_one_article(q):
    response = answer_question(q, [article()], {}, complete=forbidden_model)
    assert response["paragraphs"] == [{"text": "制定目的是保障作业安全，减少事故，依据为《示例法》等法律、法规。",
                                       "evidence_ids": ["x"]}]
    assert response["sources"][0]["clauses"] == ["第一条"]
    assert not response["missing"]


def test_purpose_and_basis_do_not_weaken_validity_or_article_checks():
    row = dict(article(), corpus="approved_knowledge", validity_status="unknown")
    question = "第一条的制定目的和依据是什么？"
    response = answer_question(question, [row], {}, complete=forbidden_model)
    assert response["validity_warnings"]
    assert answer_question(question + "现行有效吗？", [row], {}, complete=fallback)["missing"] == ["需要专业分析"]
    assert not answer_question("第二条的目的和依据是什么？", [row], {}, complete=forbidden_model)["sources"]
