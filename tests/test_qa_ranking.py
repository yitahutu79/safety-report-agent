"""Deterministic evidence selection checks. No user material or model calls."""
from copy import deepcopy

from safety_report.qa_ranking import rerank


def item(key, source, text, **fields):
    return {"id": key, "source": source, "text": text, **fields}


def test_pool_is_the_only_authority():
    allowed = item("rev:2:4", "公开说明", "检修计划已更新")
    stale = item("rev:1:4", "旧版", "检修计划、日期及注意事项")
    fake = {**allowed, "text": "untrusted"}
    assert rerank("检修计划", [], [stale]) == []
    assert rerank("检修计划", [allowed], [stale, fake])[0] is allowed
    assert rerank("检修计划", [allowed], [allowed], limit=0) == []
    assert rerank("《旧版.pdf》检修计划", [allowed], [allowed]) == []


def test_named_source_and_comparison_project_do_not_override_actual_design():
    project = item("p", "安全设施设计专篇.pdf", "喷房配置两台排烟风机")
    neighbor = item("n", project["source"], "喷房配置排烟风机四台，规格型号见附件",
                    source_heading="第三章 / 类比项目调查")
    other = item("b", "验收评价.pdf", "喷房排烟风机规格型号见附件")
    pool = [other, neighbor, project]
    snapshot = deepcopy(pool)
    result = rerank("只看《安全设施设计专篇.pdf》，喷房配置的排烟风机规格型号？", pool, pool[:2])
    assert result[0] is project
    assert other not in result
    assert pool == snapshot


def test_supply_second_question_from_outside_initial_hit_list():
    a = item("a", "生产线预评价.docx", "生产线用电负荷由变电站提供，年耗电量为5万度。")
    b = item("b", "生产线控评报告.docx", "现有生产线运行期间的用水量为每日9吨。")
    distractors = [item(str(i), a["source"], "预计年耗电量有变化，需定期核实。")
                   for i in range(4)]
    result = rerank("生产线预评价的年耗电量是多少？控制效果评价的运行期间用水量是多少？",
                    distractors + [a, b], distractors, limit=2)
    assert {c["id"] for c in result} == {"a", "b"}


def test_identifier_and_table_header_beats_nearby_wrong_rows():
    other = item("1", "工程机械清单.xlsx", "编号=AB9319 | 使用部门=总装", sheet_name="叉车")
    correct = item("2", other["source"], "编号=AB9307 | 使用部门=冲压", sheet_name="叉车")
    assert rerank("按《工程机械清单》，AB9307使用部门是哪个？", [other, correct], [other], 1) == [correct]


def test_actual_inspection_date_precedes_due_date():
    source = "设备清单.xlsx"
    new = item("01", source, "检验日期=2024-12-24 | 下次检验日期=2025-12-24 | 报告编号=345",
               sheet_name="设备外部检验")
    old = item("02", source, "检验日期=2023-12-24 | 下次检验日期=2024-12-24 | 报告编号=234",
               sheet_name="设备外部检验")
    assert rerank("设备2024年的外检报告编号是什么？", [old, new], [old], 1) == [new]


def test_existing_code_gate_is_not_broadened():
    generic = item("x", "说明", "本料可用于制备")
    actual = item("y", "型号", "牌号为TZ-900")
    assert rerank("TZ-900可用于制备吗？", [generic, actual], [actual]) == [actual]
    assert not rerank("TZ-901可用于制备吗？", [generic, actual], [])


def test_explicit_sds_selects_only_named_material_across_pages():
    file = "R-902_乙酸乙酯_(Ethyl_Acetate)_CN.pdf"
    cover = item("cover", file, "化学品安全技术说明书\n产品名称：乙酸乙酯     版本：第三版")
    storage = item("storage", file, "储存注意事项：与氧化剂分开存放。")
    transport = item("transport", file, "运输注意事项：严禁与食用化学品混运。")
    wrong = item("wrong", "丙酮SDS.pdf", "储存时分开存放、运输时严禁与还原剂混运。")
    report = item("report", "工厂事故应急报告.docx", "乙酸乙酯应分开存放，严禁混运，参见安全技术说明书。")
    pool = [cover, storage, transport, wrong, report]

    result = rerank("按乙酸乙酯安全技术说明书，储存时和哪些物品分开存放？运输时严禁和哪些物品混运？",
                    pool, [report, wrong, storage], limit=2)
    assert {source["id"] for source in result} == {"storage", "transport"}
    assert rerank("按异丙醇安全技术说明书，储存条件是什么？", pool, pool) == []
    assert rerank("安全技术说明书提到了哪些产品名称？", pool, [cover])


def test_bare_filename_limits_search_to_the_exact_file():
    selected = item("selected", "西站验收评价.pdf", "机房配备两台防爆风机。")
    other = item("other", "东站验收评价.pdf", "机房通风配置为三台防爆风机。")
    result = rerank("按西站验收评价.pdf，机房通风配置是什么？", [other, selected], [other])
    assert result == [selected]
    assert rerank("按南站验收评价.pdf，机房通风配置是什么？", [other, selected], [other]) == []


def test_exclusive_named_document_is_not_expanded_by_genre_in_the_question():
    selected = item("selected", "西站设备说明.docx", "控评报告应检查机房通风配置。")
    other = item("other", "西站控评报告.pdf", "机房通风配置为三台防爆风机。")
    result = rerank("只看《西站设备说明.docx》，控评报告应检查哪些配置？",
                    [other, selected], [other])
    assert result == [selected]


def test_multiple_explicit_report_groups_get_a_seat_in_the_answer_window():
    planned = item("planned", "配料线预评价.docx", "扩建后接害员工共28人。")
    measured = item("measured", "配料线控评报告.docx",
                    "2024年5月在岗职业健康检查：应查人数32人，实查人数31人。")
    distractors = [item(str(i), measured["source"],
                        "2024年5月在岗职业健康检查结果，关于应查人数和实查人数的复查报告。")
                   for i in range(5)]
    result = rerank("核对配料线人员数据。预评价写的扩建后接害员工有多少人？"
                    "控评报告中2024年5月在岗职业健康检查的应查和实查人数分别是多少？",
                    distractors + [planned, measured], [measured, *distractors, planned])
    assert {source["id"] for source in result[:2]} == {"planned", "measured"}


def test_sds_location_qualifier_keeps_exact_product_identity():
    target = item("target", "氯化钠SDS.pdf",
                  "第十部分 稳定性和反应性\n禁配物：示例物质。\n避免接触的条件：高湿。")
    misc = item("misc", "含氯物料贮存说明.docx", "禁配物：其他物质。")
    pool = [misc, target]
    assert rerank("请按检测室使用的氯化钠SDS第十部分，禁配物和避免接触的条件是什么？",
                  pool, [misc]) == [target]
    assert rerank("请按检测室氯化钠混合物SDS第十部分，禁配物是什么？", pool, [misc, target]) == []


def test_comparison_prefers_matching_rows_to_table_title_in_both_sources():
    design = "码头设计专篇.docx"
    evaluation = "码头验收评价.docx"
    caption = "应急设备一览表"
    head = "序号 | 设备名称 | 数量 | 存放位置"
    design_head = item("d1", design, f"{caption}\n{head}\n1 | 救生衣 | 40 | 储备柜")
    evaluation_head = item("e1", evaluation, f"{caption}\n{head}\n1 | 救生圈 | 9 | 登船口")
    design_row = item("d2", design, "5 | 移动发电机 | 2 | 检修间",
                      table_rows=[head.split(" | "), ["5", "移动发电机", "2", "检修间"]])
    evaluation_row = item("e2", evaluation, "16 | 移动发电机 | 3 | 工具室\n17 | 救生圈 | 9 | 登船口")
    query = "设计专篇和验收评价的应急设备一览表中，移动发电机有多少台，分别存放在哪里？"
    result = rerank(query, [design_head, evaluation_head, design_row, evaluation_row],
                    [design_head, evaluation_head], limit=2)
    assert {row["id"] for row in result} == {"d2", "e2"}


def test_vehicle_identity_matches_a_complete_model_in_the_same_row_as_the_plate():
    name = "叉车台账.xlsx"
    columns = ["品牌", "型号", "车牌号/编号", "使用部门"]
    other_row = ["西岭", "TG90X24", "示例二号", "收货区"]
    exact_row = ["西岭", "TG90X2", "示例一号", "收货区"]
    other = item("other", name, " | ".join(other_row), table_rows=[columns, other_row])
    correct = item("correct", name, " | ".join(exact_row), table_rows=[columns, exact_row])
    question = "《叉车台账》中收货区西岭TG90X2叉车登记的车牌号是什么？"
    assert rerank(question, [other, correct], [other], limit=1) == [correct]


def test_requested_sds_section_is_retrieved_for_both_named_products():
    first_name = "a_乙酸乙酯_CN.pdf"
    second_name = "b_碳酸钠_CN.pdf"
    first_cover = item("first-cover", first_name, "安全技术说明书\n产品名称：乙酸乙酯\n")
    second_cover = item("second-cover", second_name, "安全技术说明书\n产品名称：碳酸钠\n")
    first = item("first", first_name, "第八部分 接触控制\n工程控制：密闭操作，局部排风。")
    second = item("second", second_name, "第八部分 接触控制\n工程控制：应加强自然通风。")
    distractor = item("report", "设备检查报告", "第八部分 工程控制，通风方式见附件。")
    high_hits = [first_cover, second_cover, distractor]
    result = rerank("请对照乙酸乙酯和碳酸钠两份安全技术说明书。第八部分工程控制怎么写？",
                    [*high_hits, first, second], high_hits, limit=2)
    assert {row["id"] for row in result} == {"first", "second"}
    result = rerank("请对照乙酸乙酯SDS和碳酸钠SDS。第八部分工程控制怎么写？",
                    [*high_hits, first, second], high_hits, limit=2)
    assert {row["id"] for row in result} == {"first", "second"}


def test_safety_data_sheet_material_keeps_grade_and_name_in_scope():
    sheet = "b180_MZ550_消泡剂_CN.pdf"
    cover = item("cover", sheet, "MZ550A消泡剂物资安全资料表\n物品名称：消泡剂\n物品型号：MZ550A")
    properties = item("properties", sheet, "第九部分 物理及化学性质\n物质状态：液体。")
    unrelated = item("unrelated", "MZ551消泡剂SDS.pdf", "闪点：99℃。")
    pool = [cover, properties, unrelated]
    result = rerank("仅凭废水线MZ550消泡剂的物资安全资料表，能把闪点填为多少？",
                    pool, [unrelated, cover, properties])
    assert {row["id"] for row in result} == {"cover", "properties"}
    assert rerank("仅凭废水线MZ5500消泡剂的物资安全资料表，能把闪点填为多少？",
                  pool, [unrelated, cover, properties]) == []


def test_leading_report_scope_keeps_titles_and_other_named_reports_as_subjects():
    name = "装配线控评报告.docx"
    filing = item("filing", name, "企业于2020年4月17日取得《生产线备案通知书》。")
    history = item("history", name, "预评价于2022年5月编制完成，设计专篇于2022年8月通过专家审核。")
    other = item("other", "装配线预评价.docx", "编制完成后应提交专家审核。")
    attachment = item("attachment", "生产线备案通知书.pdf", "备案办理情况。")
    result = rerank("装配线控评报告中，企业哪天取得《生产线备案通知书》？"
                    "预评价和设计专篇分别哪年哪月编制完成或通过评审？",
                    [other, attachment, filing, history], [other, attachment], limit=2)
    assert {row["id"] for row in result} == {"filing", "history"}
    result = rerank("在《装配线控评报告.docx》中，企业哪天取得《生产线备案通知书》？"
                    "预评价和设计专篇分别哪年哪月编制完成或通过评审？",
                    [other, attachment, filing, history], [other, attachment], limit=2)
    assert {row["id"] for row in result} == {"filing", "history"}
    result = rerank("预评价和控评报告中，分别如何说明专家审核？",
                    [other, attachment, filing, history], [other, history], limit=2)
    assert {row["id"] for row in result} == {"other", "history"}


def test_sheet_lookup_uses_a_complete_hyphenated_asset_id_in_both_named_tabs():
    book = "压力容器台账.xlsx"
    yearly = item("year", book, "容器年检\n产品编号=Q21-7700 | 下次检验日期=2026-03-30",
                  sheet_name="容器年检", locator="xl/worksheets/sheet1.xml:row[3]")
    regular = item("regular", book, "容器定检\n产品编号=Q21-7700 | 下次检验日期=2028-06-30",
                   sheet_name="容器定检", locator="xl/worksheets/sheet2.xml:row[4]")
    archived = item("archived", book, "容器报废\n产品编号=Q21-7700 | 下次检验日期=2024-03-30",
                    sheet_name="容器报废", locator="xl/worksheets/sheet3.xml:row[3]")
    neighbor = item("neighbor", book, "容器年检\n产品编号=Q21-77000 | 下次检验日期=2027-03-30",
                    sheet_name="容器年检", locator="xl/worksheets/sheet1.xml:row[4]")
    result = rerank("《压力容器台账》中，容器年检和定检两张表里Q21-7700的下次检验日期分别是哪天？",
                    [neighbor, archived, yearly, regular], [neighbor, archived, yearly], limit=4)
    assert result == [yearly, regular]


def test_plural_sds_preamble_uses_products_and_field_labels_from_following_clause():
    first_name = "a_柠檬酸_CN.pdf"
    second_name = "b_磷酸二氢钠_CN.pdf"
    first_cover = item("first-cover", first_name, "安全技术说明书\n产品名称：柠檬酸\n")
    second_cover = item("second-cover", second_name, "安全技术说明书\n产品名称：磷酸二氢钠\n")
    first = item("first", first_name, "第九部分 理化特性\n熔点(℃)：152。")
    second = item("second", second_name, "理化特性\n外观：粉末     熔点/凝固点(℃)：56。")
    confused = item("distractor", "c_氢氧化钠SDS.pdf", "熔点/凝固点(℃)：318。")
    high_hits = [first_cover, second_cover, confused]
    result = rerank("对照两份安全技术说明书，柠檬酸“熔点”和磷酸二氢钠“熔点/凝固点”各是多少？",
                    [*high_hits, first, second], high_hits, limit=2)
    assert {row["id"] for row in result} == {"first", "second"}


def test_report_comparison_prefers_measurements_to_an_unrequested_building_table():
    reports = ("扩建设计专篇.docx", "扩建验收评价.docx")
    source_rows = []
    distractions = []
    for i, name in enumerate(reports):
        distractions.append(item(f"build-{i}", name, "一览表\n1 | 东侧厂房 | 18000 | 15",
                                 table_rows=[["序号", "建构筑物名称", "建筑面积", "高度"],
                                             ["1", "东侧厂房", "18000", "15"]]))
        source_rows.append(item(f"flow-{i}", name, "东侧厂房新风系统每小时的新风量为36000m3。"))
    result = rerank("扩建设计专篇和验收评价中，东侧厂房新风系统每小时的新风量分别是多少？",
                    distractions + source_rows, distractions, limit=2)
    assert {row["id"] for row in result} == {"flow-0", "flow-1"}


def test_process_marker_is_local_to_the_same_revision_and_section():
    marker = item("a", "工艺说明.docx", "（1）ABC 线：", document_id="d",
                  document_revision=1, source_heading="工艺分述")
    part = dict(marker, id="b", text="装配工序中由人工检查外观。")
    query = "ABC线装配工序如何检查外观？"
    result = rerank(query, [marker, part], [part])
    assert result[0]["line_context_id"] == "a"
    assert result[1]["id"] == "a"
    assert "line_context_id" not in part
    for changed in (dict(marker, document_revision=2), dict(marker, source_heading="维修说明")):
        assert not any("line_context_id" in r for r in rerank(query, [changed, part], [part]))


def test_cross_tab_lookup_keeps_the_specific_class_in_the_same_workbook():
    def sample(key, tab, row, revision=1):
        return item(key, "设备清单.xlsx", tab + "\n" + row, document_id="book",
                    document_revision=revision, sheet_name=tab,
                    locator="xl/worksheets/sheet1.xml:row[" + key + "]")

    device = sample("1", "部件记录", "产品编号=A12-74 | 到期时间=2030.3")
    general = sample("2", "管理要求", "类别=生产设备 | 说明=按计划记录")
    special = sample("3", "管理要求", "类别=辅助生产设备 | 说明=逐一记录")
    other = sample("4", "管理要求", "类别=辅助生产设备 | 说明=旧记录", 2)
    q = "设备清单中产品编号A12-74到期时间是哪个年月？“管理要求”表中辅助生产设备怎么记录？"
    ranked = rerank(q, [device, general, special, other], [device])
    assert [r["id"] for r in ranked] == ["1", "3"]
