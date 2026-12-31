"""Exercise the actual evidence budget using invented documents and values."""

from safety_report.qa_packing import compact_evidence


def passage(key, text, *, doc="a", revision=1, heading=""):
    return {
        "id": key,
        "text": text,
        "document_id": doc,
        "document_revision": revision,
        "source": doc + ".docx",
        "source_heading": heading,
        "locator": f"body[{key}]",
    }


def table(key, rows, doc="a"):
    return {
        **passage(key, "\n".join(" | ".join(r) for r in rows), doc=doc),
        "table_rows": rows,
    }


def test_same_entity_in_header_and_headerless_continuation():
    a = table(1, [["设施名称", "面积"], ["一号树脂存放库", "90m²"]])
    b = table(5, [["", "添加剂仓库", "200m²"], ["", "一号树脂存放库", "80m²"]], doc="b")
    noise = [passage(i, "仓库面积请参见附表", doc="b") for i in range(2, 5)]
    result = compact_evidence("两份表里一号树脂存放库的面积分别是多少？", [a, *noise, b])
    assert [c["id"] for c in result] == [1, 5]
    assert "90m²" in result[0]["text"] and "80m²" in result[1]["text"]
    assert "200m²" not in result[1]["text"]


def test_composite_row_keys_include_normalized_location():
    rows = [["设备", "车间", "数量"], ["巡检扫描仪", "1＃组装车间", "40"],
            ["巡检扫描仪", "2＃组装车间", "19"]]
    a = table(1, rows)
    b = table(2, [*rows[:2], ["巡检扫描仪", "2＃组装车间", "23"]], "b")
    result = compact_evidence("两个表里2号组装车间的巡检扫描仪数量一致吗？", [a, b])
    assert "数量=19" in result[0]["text"]
    assert "数量=23" in result[1]["text"]
    assert all("数量=40" not in c["text"] for c in result)


def test_requested_symbol_requires_both_subject_and_column():
    wrong_field = table(1, [["测点", "P"], ["冷却管线", "6"]])
    wrong_subject = table(2, [["测点", "Q"], ["供热管线", "31"]])
    correct = table(5, [["测点", "Q"], ["冷却管线", "25"], ["供热管线", "66"]])
    hits = [wrong_field, wrong_subject, passage(3, "冷却管线的测点"), passage(4, "流量"), correct]
    result = compact_evidence("冷却管线流量Q是多少？", hits)
    assert [c["id"] for c in result] == [5]
    assert "Q=25" in result[0]["text"] and "66" not in result[0]["text"]


def test_second_part_can_recover_facts_outside_first_four():
    start = passage(1, "设备维护记录保存不全，缺少详细的维护工作安排。")
    noise = [passage(i, "维护工作安排") for i in range(2, 5)]
    end = passage(8, "针对设备维护记录的问题，建议增加归档系统，以内部信件告知职工。")
    q = "设备维护记录有哪些问题？建议增加什么系统，如何告知职工？"
    hits = [start, *noise, end]
    assert [h["id"] for h in compact_evidence(q, hits)][-1] == 8
    end["document_revision"] = 2
    assert 8 not in [h["id"] for h in compact_evidence(q, hits)]


def test_completion_of_truncated_paragraph_cannot_cross_revision():
    prefix = "根据分厂设备管理制度，岗位记录实行专人负责，每周检查一次，检查结果写入台账，记录人负责更新相关记录，并上报"
    start = passage(1, prefix)
    noise = [passage(i, "分厂设备管理制度") for i in range(2, 5)]
    other = passage(5, prefix + "乙部门。", revision=2)
    current = passage(6, prefix + "甲部门。")
    q = "设备管理制度中记录人和班长的职责分别是什么？"
    result = compact_evidence(q, [start, *noise, other, current])
    assert result[0]["id"] == 6
    assert all("乙部门" not in c["text"] for c in result)


def test_requested_parameter_under_matched_title_is_recovered_in_same_revision():
    from safety_report.qa_packing import recover_labeled_fields
    title = passage(1, "空调系统操作手册")
    intro = passage(2, "1 空调工艺参数")
    value = passage(3, "机组功率：12kW")
    register = table(4, [["设备", "规格"], ["空调机组", "12kW"]], doc="b")
    q = "表中空调机组规格与空调系统操作手册功率相符吗？"
    hits = [title, register]
    pool = [title, intro, value, register]
    updated = recover_labeled_fields(q, pool, hits, 2)
    assert [r["id"] for r in compact_evidence(q, updated)] == [3, 4]
    value["document_revision"] = 2
    assert recover_labeled_fields(q, pool, hits, 2) == hits
    value["document_revision"] = 1
    intro["text"] = "其他设备操作手册"
    assert recover_labeled_fields(q, pool, hits, 2) == hits


def test_ambiguous_parameter_under_title_not_inserted():
    from safety_report.qa_packing import recover_labeled_fields
    title = passage(1, "送风管理规程")
    main = passage(2, "主机功率：18kW")
    backup = passage(3, "备用功率：45kW")
    row = table(4, [["设备", "规格"], ["风机", "18kW"]], doc="b")
    q = "送风管理规程中的功率与表中设备规格相符吗？"
    assert recover_labeled_fields(q, [title, main, backup, row], [title, row], 2) == [title, row]


def test_enumeration_keeps_complete_list_over_dangling_heading():
    title = passage(1, "每日巡检操作手册")
    partial = passage(2, "巡检注意观察以下项目：")
    facts = passage(3, "设备巡检中要注意观察设备外观、负荷、工作状态等。")
    question = "设备巡检期间注意观察哪些项目？"
    assert compact_evidence(question, [title, partial, facts]) == [facts]
    partial["document_id"] = "b"
    assert len(compact_evidence(question, [title, partial, facts])) == 3


def test_table_selected_by_nearby_caption_not_another_copy_of_the_name():
    row = [["部门", "岗位"], ["装配小组", "组长"]]
    older = table(1, row)
    caption = passage(4, "项目培训人员登记表")
    near = table(6, row)
    q = "培训人员登记表里装配小组的岗位是什么？"
    assert [h["id"] for h in compact_evidence(q, [older, caption, near])] == [6]
    near["document_revision"] = 2
    assert len(compact_evidence(q, [older, caption, near])) > 1


def test_qualified_headers_of_same_metric_in_two_tables():
    a = table(3, [["场所", "白班用电量（度）"], ["4#车间", "98"]])
    b = table(8, [["场所", "夜班用电量（度）"], ["4#车间", "72"]])
    unrelated = [passage(i, "4号车间设有白班与夜班") for i in (1, 2, 4, 5)]
    q = "4号车间白班与夜班的用电量分别是多少？"
    hits = [*unrelated, a, b]
    assert [h["id"] for h in compact_evidence(q, hits)] == [3, 8]
    b["document_revision"] = 2
    assert [h["id"] for h in compact_evidence(q, hits)] != [3, 8]


def test_both_requested_sections_present_despite_heading_spacing():
    a = passage(1, "采用机械通风。", heading="3 总体 / 3.1.2车间通风")
    b = passage(8, "采用自然通风。", heading="7 设计 / 7.5 车间通风")
    hits = [passage(i, "车间通风设计。") for i in (3, 4, 5, 6)] + [a, b]
    q = "第3.1.2节和第7.5节提到的车间通风方式是否一致？"
    result = compact_evidence(q, hits)
    assert [h["id"] for h in result] == [1, 8]
    assert result[0]["text"].startswith("3.1.2 ") and result[1]["text"].startswith("7.5 ")
