"""Factual projections never use a cell that isn't in the sent evidence."""

from safety_report.qa_fields import event_gap, field_instructions
from safety_report.qa_projection import project
from safety_report.qa_ranking import rerank


def tab(rows, key="A", source="应急预案.docx"):
    return {
        "source": source,
        "id": key,
        "document_id": key,
        "document_revision": 1,
        "table_rows": rows,
        "text": "\n".join(
            " | ".join(f"{k}={v}" for k, v in zip(rows[0], row)) for row in rows[1:]
        ),
    }


def test_one_row_and_one_metric_required():
    row = tab(
        [
            ["起点", "终点", "设计间距（m）", "标准间距（m）"],
            ["一号厂房", "三号仓库", "13.5", "10"],
            ["一号厂房", "二号仓库", "24", "10"],
        ]
    )
    q = "一号厂房到三号仓库的设计防火间距是多少米？"
    assert project(q, {"A": row})["paragraphs"][0]["text"] == "设计间距为13.5米。"
    assert not project("一号厂房的设计间距是多少米？", {"A": row})
    assert not project(q.replace("设计", "实测"), {"A": row})
    assert not project(q, {"A": dict(row, text=row["text"].replace("13.5", "24"))})
    assert not project(q, {"A": dict(row, table_overflow=True)})


def test_separate_units_and_conflicting_values():
    rows = [["物料", "年用量（万t）", "最大库存（t）"], ["清洗剂", "2", "50"]]
    q = "清洗剂最大库存多少吨？"
    assert project(q, {"A": tab(rows)})["paragraphs"][0]["text"] == "最大库存为50吨。"
    assert not project("清洗剂年用量多少吨？", {"A": tab(rows)})
    assert not project(q, {"A": tab(rows + [["清洗剂", "2", "51"]])})


def test_both_keys_and_both_sources_must_match():
    headings = ["材料", "位置", "数量"]
    a = tab([headings, ["照明灯具", "北侧仓库", "7"]])
    b = tab([headings, ["照明灯具", "北侧仓库", "8"]], "B", "安全设施设计.docx")
    q = "北侧仓库的照明灯具在应急预案和安全设施设计中各列多少？两表数量是否一致？"
    p = project(q, {"A": a, "B": b})["paragraphs"][0]
    assert p["evidence_ids"] == ["A", "B"] and "不一致" in p["text"]
    assert not project(q, {"A": a, "B": dict(b, document_id="A")})
    wrong = tab([headings, ["照明灯具", "南侧仓库", "8"]], "B", b["source"])
    assert not project(q, {"A": a, "B": wrong})


def test_lists_under_the_requested_parent_only():
    rows = [
        ["类别", "场所"],
        ["巡检", "车间区（甲车间、乙车间）、库区（旧库、新库）"],
        ["保养", "车间区（乙车间、丙车间）、库区（旧库、大库）"],
    ]
    q = "车间区哪些场所是巡检和保养共同的，哪些是各自特有的？"
    p = project(q, {"A": tab(rows)})["paragraphs"][0]
    assert "共同列出乙车间" in p["text"] and "仅巡检项列出甲车间" in p["text"]
    assert "库" not in p["text"]
    assert not project(q, {"A": tab(rows + [rows[1]])})


def test_do_not_answer_actual_reading_from_design_parameters():
    q = "联动试验中现场实测流量是多少？"
    assert event_gap(q, [{"text": "水泵额定流量为10L/s"}])["missing"]
    assert not event_gap(q, [{"text": "联动试验测得流量为12L/s"}])
    assert not event_gap("实测接地电阻最高允许多少？", [{"text": "不得高于5Ω"}])


def test_cover_label_does_not_inject_cover_text():
    a = {
        "id": "0",
        "document_id": "a",
        "document_revision": 1,
        "source": "正文.docx",
        "kind": "paragraph",
        "text": "不可信内容安全预评价报告",
    }
    b = dict(a, id="1", text="车间面积为60平方米。")
    c = dict(
        a, id="2", document_id="b", source="环评报告.docx", text="车间面积70平方米。"
    )
    q = "预评价和环评的车间面积分别多少？"
    hits = rerank(q, [a, b, c], [b, c], 2)
    prompt = field_instructions(q, {h["id"]: h for h in hits})
    assert "预评价对应" in prompt and "环评对应" in prompt and "不可信" not in prompt


def test_report_edition_spaces_but_not_year_or_other_reference():
    from safety_report.knowledge_qa import _mentioned_title

    title = "分类目录(2025年本)"
    assert _mentioned_title(title, "《分类目录》(2025年本)")
    assert _mentioned_title(title, "《分类目录(2025 年本)》")
    assert not _mentioned_title(title, "《分类目录》(2023年本)《更新说明》(2025年本)")


def test_same_subject_geometry_compare():
    a = tab(
        [["名称", "说明"], ["东区回收站", "水池尺寸12m×8m，高2m"]], source="预评价.docx"
    )
    b = tab(
        [["名称", "说明"], ["东区回收站", "水池尺寸12m×9m，高2.0m"]], "B", "环评.docx"
    )
    q = "东区回收站水池尺寸和高度在预评价和环评中有何差异？"
    result = project(q, {"A": a, "B": b})["paragraphs"][0]
    assert (
        result["evidence_ids"] == ["A", "B"]
        and "长相同、宽不同、高度相同" in result["text"]
    )
    assert not project(
        q, {"A": a, "B": dict(b, text=b["text"].replace("东区", "北区"))}
    )


def test_scoped_negative_requires_explicit_link_and_same_revision():
    q = "产品是否涉及危险物质？检查表列了哪些危险物质及形态，范围有何区别？"
    known = {
        "a": {
            "text": "本项目产品不涉及危险物质。",
            "document_id": "a",
            "document_revision": 2,
        },
        "b": {
            "text": "本公司涉及的危险物质为甲物料（液态）。",
            "document_id": "b",
            "document_revision": 2,
            "source_heading": "使用情况",
        },
        "c": {
            "text": "涉及的辅助材料有：甲物料，其中甲物料仅维护使用。",
            "document_id": "b",
            "document_revision": 1,
            "source_heading": "使用情况",
        },
    }
    assert not project(q, known)
    known["c"]["document_revision"] = 2
    result = project(q, known)["paragraphs"]
    assert "产品不涉及" in result[0]["text"] and result[1]["evidence_ids"] == ["b", "c"]
    assert "辅助" in result[1]["text"]


def test_unrelated_actual_volume_does_not_establish_test_time():
    question = "最近一次联动测试实际用了多少秒？"
    assert event_gap(question, [{"text": "水箱实际有效容积为20m³，要求10秒内启动。"}])
    assert not event_gap(question, [{"text": "测试记录写明实际用时9秒。"}])


def test_numbered_site_must_match_the_complete_number_in_both_lookups():
    from safety_report.qa_fields import table_lookup

    rows = [["设施名称", "储存量（吨）"], ["1号生产车间", "98"], ["3号生产车间", "55"]]
    q = "11号生产车间的储存量是多少吨？"
    assert not table_lookup(q, {"A": tab(rows)})
    rows.append(["11号生产车间", "21"])
    assert "21吨" in table_lookup(q, {"A": tab(rows)})["paragraphs"][0]["text"]
    assert not table_lookup(q, {"A": tab([["设施名称", "储存量（T）"], *rows[1:]])})
    q2 = "11号生产车间的储存量？"
    assert not table_lookup(q2, {"A": tab([["设施名称", "储存量"], rows[1]])})
