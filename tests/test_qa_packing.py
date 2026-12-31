from safety_report.qa_packing import compact_evidence


def test_abbreviated_equipment_names_keep_both_matching_table_rows():
    hit = {
        "id": "a",
        "source": "设备记录.docx",
        "locator": "body[12]",
        "text": "",
        "table_rows": [
            ["车间", "岗位", "检测值", "限值"],
            ["成品车间", "80T 冲压机", "71.2", "85"],
            ["成品车间", "40T 冲压机", "73.5", "85"],
            ["成品车间", "20T 冲压机", "78.1", "85"],
            ["成品车间", "180T 冲压机", "79.1", "85"],
        ],
    }
    question = "成品车间80T和40T冲压机岗位的检测值各是多少，限值是多少？"
    text = compact_evidence(question, [hit])[0]["text"]
    assert "岗位=80T 冲压机 | 检测值=71.2 | 限值=85" in text
    assert "岗位=40T 冲压机 | 检测值=73.5 | 限值=85" in text
    assert "20T" not in text and "180T" not in text


def test_first_page_field_is_packed_with_the_requested_other_section():
    def page(key, number, text):
        return {
            "id": key,
            "source": "安全资料.pdf",
            "locator": f"page[{number}]",
            "text": text,
        }

    section = page("section", 5, "第十六部分 其他信息\n更新日期：2019-03-01")
    ordinary = [
        page(str(n), n, f"说明文字\n修订日期：2022-03-01   第 {n} 页")
        for n in (2, 3, 4)
    ]
    cover = page("cover", 1, "原始说明书\n修订日期：2022-03-01")
    q = "首页“修订日期”和第十六部分“更新日期”分别是哪一天？"
    packed = compact_evidence(q, [section, *ordinary, cover])
    assert [item["id"] for item in packed[:2]] == ["cover", "section"]


def _item(key, text, source="乙厂控评报告.docx", rows=None):
    item = {"id": key, "source": source, "locator": "body[10]", "text": text}
    if rows:
        item["table_rows"] = rows
    return item


def test_separate_reports_keep_location_separate_from_protected_process():
    preview = "乙厂预评价.docx"
    design = "乙厂设计专篇.docx"
    rows = [
        ["设施名称", "处理风量", "防护工序"],
        ["喷淋净化塔", "7000m3/h", "配料岗位"],
    ]
    parameters = "主要防护设施分布\n设施名称 | 处理风量 | 防护工序\n喷淋净化塔 | 7000m3/h | 配料岗位"
    hits = [
        _item("design-table", parameters, design, rows),
        _item("preview-table", parameters, preview, rows),
        _item("design-risk", "喷淋净化塔停止可能影响运行。", design),
        _item("location", "喷淋净化塔安装在二号车间东侧独立区域。", preview),
    ]
    result = compact_evidence(
        "核对喷淋净化塔。预评价中喷淋净化塔安装在哪里？设计专篇防护工序和处理风量是什么？",
        hits,
    )
    assert [item["id"] for item in result] == ["location", "design-table"]


def test_measurement_question_keeps_subject_chemical_and_limit_on_each_target_row():
    instruments = [
        ["检测项目", "收集器"],
        ["乙苯", "吸附管"],
        ["甲苯", "吸收瓶"],
    ]
    exposure = [
        ["车间", "岗位", "检测项目", "CTWA(mg/m3)", "PC-TWA(mg/m3)", "检测地点"],
        ["制件车间", "涂装工", "乙苯", "<0.12", "5", "涂装线一"],
        ["制件车间", "涂装工", "乙苯", "<0.18", "5", "涂装线二"],
        ["制件车间", "涂装工", "甲苯", "0.80", "10", "涂装线二"],
        ["制件车间", "装配工", "乙苯", "0.53", "5", "装配台"],
    ]
    noise = [["车间", "岗位", "噪声限值"], ["制件车间", "涂装工", "85"]]
    hits = [
        _item("noise", "工作岗位噪声结果表。制件车间涂装工噪声限值85。", rows=noise),
        _item(
            "collector",
            "现场采样表。检测项目为乙苯，收集器为吸附管。",
            rows=instruments,
        ),
        _item("background", "制件车间涂装工接触乙苯，另有噪声来源。"),
        _item(
            "exposure",
            "岗位检测表。\n" + "\n".join(" | ".join(row) for row in exposure),
            rows=exposure,
        ),
    ]
    result = compact_evidence(
        "现场采样表中，乙苯对应的收集器是什么？岗位检测表中，制件车间涂装工的乙苯CTWA和PC-TWA是多少？",
        hits,
    )
    assert [item["id"] for item in result] == ["collector", "exposure"]
    assert "吸附管" in result[0]["text"] and "吸收瓶" not in result[0]["text"]
    text = result[1]["text"]
    assert "CTWA(mg/m3)=<0.12 | PC-TWA(mg/m3)=5 | 检测地点=涂装线一" in text
    assert "CTWA(mg/m3)=<0.18 | PC-TWA(mg/m3)=5 | 检测地点=涂装线二" in text
    assert "甲苯" not in text and "装配工" not in text


def test_responsibility_question_keeps_direct_statement_ahead_of_budget():
    responsibility = _item(
        "payer", "专项体检应书面告知结果。职业性体检费用由用人单位承担。"
    )
    budget = _item(
        "budget",
        "年度预算表。职业性体检 | 员工体检费用 | 10",
        rows=[
            ["类别", "项目", "万元"],
            ["职业性体检", "员工体检费用", "10"],
        ],
    )
    result = compact_evidence(
        "员工体检费用由谁承担？这里指职业性体检费用", [responsibility, budget]
    )
    assert [item["id"] for item in result] == ["payer"]


def test_parallel_question_prefers_factual_paragraph_over_numbered_heading():
    hits = [
        _item("design", "磨床的降噪措施为安装隔声罩。", "乙厂设计专篇.docx"),
        _item("heading", "（三）成品车间粉尘测量结果评价"),
        _item("body", "成品车间检测中，一号筛分机读数偏高。"),
    ]
    result = compact_evidence(
        "设计专篇中磨床的降噪措施是什么？控评报告中成品车间粉尘测量结果评价指出哪台设备读数偏高？",
        hits,
    )
    assert [item["id"] for item in result] == ["design", "body"]


def test_parallel_question_pairs_narrative_with_exact_numbered_table():
    def table(key, number):
        caption = f"表 {number} 试验方法"
        rows = [
            ["序号", "项目", "校准方法"],
            ["6．", "炉温", "比较法"],
            ["7．", "油压", "直接法"],
        ]
        body = "\n".join(" | ".join(row) for row in rows)
        return {
            **_item(key, caption + "\n" + body, rows=rows),
            "table_caption": caption,
        }

    hits = [
        _item("body", "设备调试时测温探头放在出料端，采用夹具固定。"),
        table("other", "7.2-10"),
        table("target", "7.2-1"),
    ]
    result = compact_evidence(
        "设备调试时测温探头放在哪个部位？设备调试时测温探头采用哪种固定方式，表 7.2-1 列出的炉温校准方法是什么？",
        hits,
    )
    assert [item["id"] for item in result] == ["body", "target"]
    assert "校准方法=比较法" in result[1]["text"] and "油压" not in result[1]["text"]
