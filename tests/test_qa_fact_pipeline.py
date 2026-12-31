"""Regression coverage for local evidence windows, provenance and structured answers."""

import json
from copy import deepcopy

from safety_report import provider
from safety_report.enterprise_ingest import qa_context
from safety_report.enterprise_server import local_completion
from safety_report.knowledge_qa import (
    _supported_facts,
    answer_question,
    article_matches,
)
from safety_report.qa_fields import align_section, corroborate
from safety_report.qa_packing import compact_evidence
from safety_report.qa_ranking import rerank


def _entry(uid, text, **kw):
    return {
        "id": uid,
        "document_id": "doc",
        "document_revision": 1,
        "source": "业务资料.docx",
        "locator": f"body[{uid}]",
        "text": text,
    } | kw


def _no_llm(*args, **kwargs):
    raise AssertionError("No model call expected")


def _ask(q, chunks, complete=_no_llm):
    return answer_question(q, chunks, {"enterprise_fact_qa": True}, complete=complete)


def test_exact_hierarchy_before_k_and_unknown_item():
    rows = [_entry("0", "第六条 具体列项如下：")]
    rows.extend(
        _entry(str(i), f"（{n}）记录{i}。")
        for i, n in enumerate("一二三四五六七八九十", 1)
    )
    candidates = qa_context(rows)
    for query in ["《业务资料》第六条第（二）项和第（九）项", "第6条第(2)项及第(9)项"]:
        hits = article_matches(query, candidates)
        assert [h["id"] for h in compact_evidence(query, hits)] == ["2", "9"]
    assert not article_matches("第六条第（十一）项", candidates)
    assert not article_matches("《其他文件》第六条第（九）项", candidates)


def test_named_file_cannot_leak_into_other_sources():
    row = _entry("1", "装置运行记录")
    assert not rerank("只依据《其他材料》，装置怎么运行？", [row], [row])


def test_hours_and_wrong_values_still_rejected():
    evidence = [_entry("1", "泵站连续运行12h。")]
    assert _supported_facts("泵站连续运行12小时。", evidence)
    assert not _supported_facts("泵站连续运行13小时。", evidence)
    assert not _supported_facts(
        "泵站连续运行12小时。", [_entry("1", "泵站工作频率12Hz。")]
    )


def test_only_declared_bracketed_citations_removed(monkeypatch):
    def fake(*a, **k):
        output = {
            "paragraphs": [
                {"text": "E7装置（E1）实测12米（E2）。", "evidence_ids": ["E1"]}
            ],
            "missing": [],
        }
        return {"choices": [{"message": {"content": json.dumps(output)}}]}

    monkeypatch.setattr(provider, "request_json", fake)
    model = local_completion("http://127.0.0.1:11434/v1", "test")
    raw = model(
        "只查资料", {"question": "测量值", "evidence": [_entry("a", "实测12米")]}, {}
    )
    assert raw["paragraphs"] == [
        {"text": "E7装置实测12米（E2）。", "evidence_ids": ["a"]}
    ]


def test_word_table_exact_projection_and_conflicts():
    def row(uid, value):
        return _entry(
            uid,
            "清单",
            table_rows=[
                ["地点", "管理部门", "负责工种"],
                ["装卸区", value, "搬运工"],
                ["配货区", "乙部门", "统计员"],
            ],
        )

    q = "装卸区的管理部门和负责工种是什么？"
    result = _ask(q, [row("a", "甲部门"), row("b", "丙部门")])
    assert len(result["paragraphs"]) == 2
    assert result["missing"] and "不一致" in result["missing"][0]
    assert all(
        "搬运工" in p["text"] and "统计员" not in p["text"]
        for p in result["paragraphs"]
    )
    assert {r["id"] for r in result["sources"]} == {"a", "b"}


def test_no_projection_of_later_conditions():
    result = _ask(
        "整改后首次复查时间是什么？", [_entry("1", "建议开展整改，现状记录如下。")]
    )
    assert not result["paragraphs"] and "整改后" in result["missing"][0]


def test_citation_repair_only_in_same_revision():
    text = "性能说明中，结构为不锈钢双层。"
    source = _entry("s", "一、包装说明\n结构为包装纸。", locator="page[1]")
    other = _entry("x", "二、性能说明\n结构为不锈钢双层。", locator="page[2]")
    for change in (
        {"document_revision": 2},
        {"document_id": "other"},
        {"text": "二、性能说明\n结构为铁皮。"},
        {},
    ):
        answer = {"text": text, "evidence_ids": ["s"]}
        align_section(answer, {"s": source, "x": {**other, **change}})
        assert answer["evidence_ids"] == (["s"] if change else ["x"])


def test_comparison_requires_both_exact_measurements():
    q = "对照两份文件，冷却水泵流量是否一致？"
    row = _entry("a", "冷却水泵流量10m3/h。")
    other = _entry("b", "冷却水泵流量10m3/h。", document_id="doc2")
    for value in ("10", "110", "11"):
        answer = {"text": "冷却水泵流量一致，为10m3/h。", "evidence_ids": ["a"]}
        corroborate(
            q, answer, {"a": row, "b": {**other, "text": f"冷却水泵流量{value}m3/h。"}}
        )
        assert answer["evidence_ids"] == (["a", "b"] if value == "10" else ["a"])


def test_bounded_window_never_mutates_sources():
    chunks = [
        _entry(str(i), "仪表标签及说明。\n" * 80 + "仪表型号为SH-20。")
        for i in range(8)
    ]
    copy = deepcopy(chunks)
    view = compact_evidence("仪表型号是什么？", chunks)
    assert view and "SH-20" in view[0]["text"]
    assert sum(len(x["text"]) for x in view) <= 1300
    assert copy == chunks


def test_numbered_sections_preserve_inequality_and_heading_identity():
    entries = [
        _entry("1", "机房备用供电时间 15min。", source_heading="3 设计 / 3.1.1 机房"),
        _entry(
            "2", "通道备用供电时间不少于45min。", source_heading="4 设计 / 4.2.1 通道"
        ),
    ]
    answer = _ask("3.1.1 和 4.2.1 供电时间各怎么写？", entries)
    assert not answer["missing"]
    first, second = answer["paragraphs"]
    assert "15min" in first["text"] and first["evidence_ids"] == ["1"]
    assert "不少于45min" in second["text"] and second["evidence_ids"] == ["2"]
    assert answer["sources"][1]["clauses"] == ["4.2.1"]
    assert _supported_facts("备用供电时间为15分钟。", entries[:1])
    assert not _supported_facts("备用供电时间为15米。", entries[:1])
    assert not _supported_facts("备用供电时间为15分钟。", entries[1:])


def test_multirow_money_limit_to_requested_cells():
    rows = [
        ["名称", "投资（ 万元）", "描述"],
        ["照明工程", "54", "照明工程和检测工程说明"],
        ["其他工程", "83", "检测工程说明"],
        ["检测工程", "35", "检测内容"],
    ]
    answers = _ask(
        "照明工程和检测工程各列了多少万元？", [_entry("a", "原表", table_rows=rows)]
    )
    assert [p["text"] for p in answers["paragraphs"]] == [
        "照明工程为54万元。",
        "检测工程为35万元。",
    ]
    assert not _supported_facts(
        "检测工程为35万元。", [_entry("b", "投资（万元）=54 | 人数=35")]
    )


def test_month_header_carries_forward_without_confusing_older_results():
    rows = [
        ["人数", "工时", "说明"],
        ["2022年4月"] * 3,
        ["66", "80", "现场资料" * 105],
        ["2023年3月"] * 3,
        ["23", "45", "后续工作" * 95],
    ]
    packed = compact_evidence(
        "2023年3月人数和工时分别是多少？", [_entry("a", "表", table_rows=rows)]
    )
    assert "2023年3月 | 人数=23 | 工时=45" in packed[0]["text"]
    assert "人数=66" not in packed[0]["text"]


def test_project_missing_assignment_never_uses_combined_headcount():
    result = _ask(
        "新招职工分到维修岗位有多少人？",
        [
            _entry("a", "无法提供新招人员岗位分配记录，按总定员统计。"),
            _entry("b", "维修岗位合计32人。"),
        ],
    )
    assert not result["paragraphs"] and "岗位" in result["missing"][0]


def test_only_compare_an_explicitly_shared_predicate():
    rows = qa_context(
        [
            _entry("1", "第三条 甲类企业有下列情形之一的，应当判定为风险："),
            _entry("2", "（一）区域存在积尘的；"),
            _entry("3", "第四条 乙类企业有下列情形之一的，应当判定为风险："),
            _entry("4", "（一）区域存在可燃积尘的；"),
        ]
    )
    answer = _ask("甲类企业和乙类企业的积尘表述有何区别？", rows)
    assert len(answer["paragraphs"]) == 2
    assert "存在积尘" in answer["paragraphs"][0]["text"]
    assert "第四条第一项" in answer["paragraphs"][1]["text"]
    assert not _supported_facts("该企业未安装装置也属于风险。", rows)


def test_specific_missing_fields_and_aggregate_cannot_answer_subgroups():
    for query, text, term in [
        ("校准证书编号是什么？", "序号=3 | 名称=电表 | 检测标准编号=GB 789", "证书"),
        ("原材料的CAS登记号是多少？", "纯品，有效成分占比70%，CAS号未标注", "CAS"),
        ("车间甲和车间乙分别采购多少台？", "车间甲和车间乙合计采购8台", "地点"),
    ]:
        result = _ask(query, [_entry("x", text)])
        assert not result["paragraphs"]
        assert term in result["missing"][0]


def test_duration_kinds_date_row_and_day_unit():
    sample = _entry("x", "应当自收到备案表之日起十五个工作日内复核。")
    assert _supported_facts("收到备案表之日起15个工作日内复核。", [sample])
    assert not _supported_facts("收到备案表之日起15日内复核。", [sample])
    assert not _supported_facts("收到备案表之日起5个工作日内复核。", [sample])
    row = _entry(
        "i",
        "表",
        table_rows=[
            ["采样日期", "湿度（%RH）"],
            ["2021.01.02", "34"],
            ["2021.01.03", "31"],
        ],
    )
    evidence = compact_evidence("2021年1月3日湿度如何？", [row])
    assert "2021.01.02" not in evidence[0]["text"]
    assert _supported_facts("2021年1月3日湿度为31%RH。", evidence)
    assert not _supported_facts("2021年1月2日湿度为31%RH。", evidence)


def test_no_extra_permission_from_a_definition():
    chunks = qa_context(
        [
            _entry("f", "第六条 乙类企业有下列情形之一的，应当判定为风险："),
            _entry("g", "（一）未设置自动测温装置的。"),
        ]
    )

    def ask(text):
        def reply(*args, **kwargs):
            return {
                "paragraphs": [{"text": text, "evidence_ids": ["g"]}],
                "missing": [],
            }

        return _ask("第六条第一项有哪些情形？", chunks, reply)

    answer = ask("未设置自动测温装置，可以判定为风险。")
    assert answer["paragraphs"] and "可以" not in answer["paragraphs"][0]["text"]
    assert not ask("设置自动测温装置，可以判定为风险。")["paragraphs"]


def test_unlabeled_continuation_does_not_assign_first_record_as_header():
    rows = [["10", "安装仪器", "7", "库房"], ["11", "机房仪器", "9", "库房"]]
    item = _entry(
        "x", "10 | 安装仪器 | 7 | 库房\n11 | 机房仪器 | 9 | 库房", table_rows=rows
    )
    for name, count in [("安装仪器", "7"), ("机房仪器", "9")]:
        text = compact_evidence(f"{name}有多少台？", [item])[0]["text"]
        assert f"{name} | {count}" in text
        assert "=" not in text


def test_exact_pdf_fields_from_different_pages_with_no_inferred_classification():
    chunks = [
        _entry("1", "部件颜色：橙色\n是否包装（是/否）：否", locator="page[1]"),
        _entry("2", "标识符号：AB", locator="page[2]"),
    ]
    result = _ask("部件颜色、是否包装和标识符号分别是如何填写的？", chunks)
    assert [p["evidence_ids"] for p in result["paragraphs"]] == [["1"], ["1"], ["2"]]
    assert "否" in result["paragraphs"][1]["text"]


def test_cn_staff_counts_and_year_ranges_do_not_change_amounts():
    evidence = [
        _entry("q", "机构2021-2023 年定期培训技术人员，专职人员不少于二十六人。")
    ]
    assert _supported_facts(
        "机构2021年至2023年定期培训，专职人员不少于26名。", evidence
    )
    assert not _supported_facts("专职人员不少于25名。", evidence)
    assert not _supported_facts("机构2021年至2024年定期培训。", evidence)


def test_cited_instruments_must_not_be_classified_as_incompatible_with_one_another():
    chunks = qa_context(
        [
            _entry("b", "第一条 测试企业有下列情形之一的，应当判定为隐患："),
            _entry(
                "c",
                "（一）仪器甲、仪器乙与禁用材料存放在一起，或者仪器甲未采取防潮措施的。",
            ),
        ]
    )
    result = _ask("测试企业涉及仪器甲的隐患有哪些？", chunks)
    text = result["paragraphs"][0]["text"]
    assert "仪器甲与禁用材料" in text and "仪器乙" not in text and "防潮" in text


def test_distinguish_ban_and_penalty_attached_to_the_same_conduct():
    chunks = qa_context(
        [
            _entry("1", "第三条 机构不得有下列行为："),
            _entry("2", "（三）使用其他单位的名称对外承接业务的。"),
            _entry(
                "3", "第四条 机构有下列情形之一，没有违法所得的，处二万元以下的罚款："
            ),
            _entry("4", "（一）使用其他单位的名称对外承接业务的。"),
        ]
    )
    answer = _ask(
        "机构使用其他单位的名称承接业务，哪条禁止？没有违法所得时罚款是多少？", chunks
    )
    assert len(answer["paragraphs"]) == 2
    assert "第三条第三项" in answer["paragraphs"][0]["text"]
    assert "第四条第一项" in answer["paragraphs"][1]["text"]


def test_field_units_code_and_temperature_keep_measurement_dimension():
    src = _entry(
        "u", "试验时间12小时，浓度45mg/L，温度-15℃。", source="原料_AB420_物性表.pdf"
    )
    assert _supported_facts("AB420试验时间12h，浓度45mg/L，温度-15℃。", [src])
    assert not _supported_facts("AB421试验时间12h。", [src])
    assert not _supported_facts("试验时间420小时。", [src])
    assert not _supported_facts("试验温度15℃。", [src])
    assert not _supported_facts("试验浓度45mg。", [src])
    assert _supported_facts("额定供汽量每小时3吨。", [_entry("v", "额定供汽量3t/h")])
    assert not _supported_facts("额定供汽量每小时3吨。", [_entry("v", "总供汽量3吨")])
    assert _supported_facts(
        "120T压机温度25℃。", [_entry("w", "120T 压机 | 温度（℃）=25")]
    )


def test_visible_pair_of_dates_requires_both_fields_and_original_locations():
    src = [
        _entry("1", "发布日期：2023-09-21", locator="page[1]"),
        _entry("2", "修订日期：2024-08-05", locator="page[3]"),
    ]
    assert _supported_facts("修订日期为2024年8月5日。", src)
    assert not _supported_facts("修订日期为2024年9月5日。", src)
    q = "首页“发布日期”和正文“修订日期”是否一致？"
    answer = _ask(q, src)
    (p,) = answer["paragraphs"]
    assert "不一致" in p["text"] and p["evidence_ids"] == ["1", "2"]
    from safety_report.qa_fields import named_pdf_fields

    assert (
        named_pdf_fields(q, {"1": src[0] | {"locator": "page[2]"}, "2": src[1]}) is None
    )
    assert (
        named_pdf_fields(q, {"1": src[0], "2": src[1] | {"document_id": "else"}})
        is None
    )


def test_short_pdf_field_and_conflicting_values():
    from safety_report.qa_fields import named_pdf_fields

    item = _entry("a", "物理状态：液体", locator="page[1]")
    q = "说明书中“物理状态”一栏怎么写？"
    (p,) = _ask(q, [item])["paragraphs"]
    assert "液体" in p["text"] and p["evidence_ids"] == ["a"]
    assert not named_pdf_fields(q, {"a": item, "b": item | {"text": "物理状态：固体"}})


def test_comparison_does_not_attach_measurement_from_a_different_clause():
    a = _entry("a", "一层冷却水泵流量10m3/h。")
    b = _entry("b", "一层冷却水泵流量5m3/h，循环泵流量10m3/h。", document_id="other")
    p = {"text": "一层冷却水泵流量一致，为10m3/h。", "evidence_ids": ["a"]}
    corroborate("两份资料一层冷却水泵流量是否一致？", p, {"a": a, "b": b})
    assert p["evidence_ids"] == ["a"]


def test_calendar_date_whitespace_field_labels_and_percentages():
    entry = _entry(
        "r", "2023 年 3 月14 日开始备案，比例不低于百分之四十，温度(℃)： 105"
    )
    assert _supported_facts("2023年3月14日开始备案，比例不低于40%，温度105℃。", [entry])
    assert not _supported_facts("比例不低于45%。", [entry])
    assert not _supported_facts("温度105℃。", [_entry("r", "温度(℃)：\n压力：105")])
    assert _supported_facts(
        "温度20.6~22.7℃。", [_entry("r", "温度 ( ℃ )=20.6~22.7 | 序号=1")]
    )


def test_concentration_and_noise_cannot_be_interchanged():
    from safety_report.qa_fields import conflicting_dimensions

    assert conflicting_dimensions("本次检测CTWA是多少？", "CTWA为85dB(A)。")
    assert not conflicting_dimensions("分列噪声和CTWA", "声级为85dB(A)，CTWA另列。")
    row = _entry("r", "岗位检测项目=原料甲 | CTWA(mg/m3)=<0.12 | PC-TWA(mg/m3)=5")
    assert _supported_facts("原料甲的CTWA小于0.12mg/m³。", [row])
    assert not _supported_facts("原料甲的CTWA为0.12mg/m³。", [row])
    assert not _supported_facts("原料甲的CTWA为0.12mg/L。", [row])


def test_lifecycle_status_is_not_a_date_of_inspection():
    from safety_report.qa_fields import event_gap

    row = _entry("r", "状态=已拆除 | 检验日期=2023.11.08")
    q = "这台设备的拆除日期是哪天？"
    assert "拆除" in event_gap(q, [row])["missing"][0]
    assert not event_gap(q, [row | {"text": row["text"] + " | 拆除日期=2023.12.09"}])


def test_explicit_exclusion_requires_connected_predicate():
    from safety_report.qa_fields import explicit_qualifier

    r = _entry("r", "第四条 除厂内记录外，不得要求补交表单。", article_label="第四条")
    a = explicit_qualifier("不得要求补交表单，例外是什么？", {"r": r})
    assert a["paragraphs"][0]["text"] == "该条明确排除的是“厂内记录”。"
    assert not explicit_qualifier("核对其他材料，例外是什么？", {"r": r})


def test_progress_requires_an_unambiguous_matching_row():
    from safety_report.qa_fields import explicit_qualifier

    row = _entry(
        "r",
        "整改落实情况=已列入计划更新设备标记。",
        table_rows=[["整改落实情况"], ["已列入计划更新设备标记。"]],
    )
    q = "更新设备标记的整改进度如何？"
    result = explicit_qualifier(q, {"r": row})
    assert "已列入计划" in result["paragraphs"][0]["text"]
    assert "未执行" not in result["paragraphs"][0]["text"]
    assert not explicit_qualifier(q, {"r": row, "r2": row})


def test_sheet_filing_prefix_does_not_allow_a_different_title():
    from safety_report.knowledge_qa import _matches_title

    row = _entry(
        "1",
        "",
        source="AB_2_1.4_0233仪器清单_2 .xlsx",
        locator="xl/worksheets/sheet2.xml:row[9]",
    )
    assert _matches_title(row, "仪器清单")
    assert not _matches_title(
        row | {"source": "AB_2_1.4_0233报废仪器清单_2 .xlsx"}, "仪器清单"
    )
    assert not _matches_title(row | {"source": "旧版仪器清单.xlsx"}, "仪器清单")


def test_sheet_dates_may_imply_year_but_not_a_report_code_from_another_row():
    entries = [
        _entry(
            "1",
            "检验日期=2022-01-15 | 报告编号=AB-11",
            locator="xl/worksheets/sheet2.xml:row[8]",
        ),
        _entry(
            "2",
            "检验日期=2024-01-14 | 报告编号=AB-21",
            locator="xl/worksheets/sheet2.xml:row[9]",
        ),
    ]
    assert _supported_facts("2022年的检验日期为2022-01-15，报告编号为AB-11。", entries)
    assert not _supported_facts(
        "2022年的检验日期为2022-01-15，报告编号为AB-21。", entries
    )


def test_blank_field_does_not_consume_next_key_or_wrapped_answer():
    from safety_report.qa_fields import event_gap

    row = _entry("1", "监测方法：\n工程控制：密闭操作。", locator="page[1]")
    q = "监测方法和对应标准编号是什么？"
    assert "栏为空" in event_gap(q, [row])["missing"][0]
    assert not event_gap(
        q, [row | {"text": "监测方法：\n按现场记录方法检测。\n工程控制：密闭操作。"}]
    )
    assert not event_gap(
        q, [row | {"text": "监测方法：手工测定\n工程控制：密闭操作。"}]
    )


def test_short_rule_must_not_infer_an_individual_compliance_finding():
    row = _entry(
        "r",
        "第六条第一项 企业有下列情形之一的，应当判定为资料缺项：\n（一）未填写报送记录的；",
        article_item="第一项",
    )
    assert _supported_facts("未填写报送记录属于资料缺项。", [row])
    assert not _supported_facts("该项目未填写报送记录属于资料缺项。", [row])


def test_comparison_citation_requires_binding_across_comma():
    a = _entry("1", "排气风机 | 风量=3000m3/h")
    b = _entry("2", "安装排气风机，设计风量为3000m3/h。", document_id="other")
    q = "对照两份资料排气风机的风量，是否一致？"
    for content in [b["text"], "安装排气风机，备用机风量为3000m3/h。"]:
        p = {"text": "排气风机风量一致，均为3000m3/h。", "evidence_ids": ["1"]}
        corroborate(q, p, {"1": a, "2": b | {"text": content}})
        assert p["evidence_ids"] == (["1", "2"] if content == b["text"] else ["1"])


def test_identified_gap_depends_on_actual_event_and_start_of_period():
    from safety_report.qa_fields import event_gap

    q = "从受理之日起几个工作日？"
    assert (
        "起算" in event_gap(q, [_entry("r", "从通知之日起五个工作日。")])["missing"][0]
    )
    assert not event_gap(q, [_entry("r", "从受理之日起五个工作日。")])
    assert (
        "签领"
        in event_gap("每人实际签领几件？", [_entry("r", "配备数量=3")])["missing"][0]
    )
    assert not event_gap("每人实际签领几件？", [_entry("r", "签领数量=2")])


def test_qualification_requirement_cannot_establish_an_actual_handover():
    from safety_report.qa_fields import event_gap

    q = "实际交给了哪家处置单位？许可证号是什么？"
    sentence = "废液交相应资质单位处理。"
    result = event_gap(q, [_entry("1", sentence)])
    assert "是否实际移交" in result["missing"][0] and "许可证号" in result["missing"][0]
    assert not event_gap(
        q, [_entry("1", sentence + "实际移交记录附后。接收方为甲厂。")]
    )


def test_individual_decision_scope_not_extended_to_other_departments():
    from safety_report.qa_fields import explicit_qualifier

    rule = _entry(
        "1",
        "第六条第二款 甲方部门、乙方部门以审查材料、备案记录为依据，作出备案、核准决定的，应当对其决定承担相应责任。",
        article_label="第六条",
    )
    q = "甲方部门以审查材料为依据作出备案决定，谁承担责任？"
    result = explicit_qualifier(q, {"1": rule})
    assert result["paragraphs"][0]["text"] == "甲方部门应当对其决定承担相应责任。"
    assert not explicit_qualifier(q.replace("甲方", "丙方"), {"1": rule})


def test_dimensions_follow_the_same_cell_and_unit():
    cells = [
        _entry("31", "标识规格（单位：cm）=35*70 大 | 备注=样牌\n规格(cm)=40*65 小")
    ]
    assert _supported_facts("标识规格35厘米×70厘米。", cells)
    assert _supported_facts("标识规格35*70cm。", cells)
    assert not _supported_facts("标识规格35×65厘米。", cells)
    assert not _supported_facts("标识规格70×35厘米。", cells)
    assert not _supported_facts("标识规格35×70毫米。", cells)
    assert not _supported_facts(
        "标识规格35×70厘米。", [_entry("7", "规格=35*70 | 说明=cm")]
    )
    assert not _supported_facts(
        "标识规格35×70厘米。", [_entry("8", "规格(cm)=35*70*6")]
    )


def test_outlet_measurement_is_not_the_inlet_estimate():
    from safety_report.qa_fields import event_gap

    feed = [_entry("1", "类比估算，废水进水浓度为34mg/L。经处理后外排。")]
    query = "出水的实测浓度是多少？"
    blocked = event_gap(query, feed)
    assert not blocked["paragraphs"] and "采样点" in blocked["missing"][0]
    assert event_gap("废水的进水浓度是多少？", feed) is None
    measured = _entry("2", "排放口采样实测浓度为1.7mg/L。")
    assert event_gap(query, feed + [measured]) is None


def test_prohibition_and_fine_are_bound_to_their_own_items_and_revision():
    from safety_report.qa_fields import paired_clause_lookup

    action = "在工作期间中断档案保存"
    q = f"{action}违反哪条，机构逾期未改正的罚款是多少？"
    ban = _entry("1", f"机构不得有下列行为：\n（一）{action}；", article_item="一")
    fine = _entry(
        "2",
        f"机构有下列情形之一的，给予警告；逾期未改正的，处二元罚款，对个人处一元罚款：\n（二）{action}的；",
        article_item="二",
    )
    result = paired_clause_lookup(q, {"1": ban, "2": fine})
    assert [p["evidence_ids"] for p in result["paragraphs"]] == [["1"], ["2"]]
    assert "处二元罚款" in result["paragraphs"][1]["text"]
    assert "一元" not in result["paragraphs"][1]["text"]
    for mismatch in (
        {"document_revision": 3},
        {"document_id": "another"},
        {"text": fine["text"].replace(action, "另一项行为")},
    ):
        assert paired_clause_lookup(q, {"1": ban, "2": fine | mismatch}) is None
    assert (
        paired_clause_lookup(
            "其他行为违反哪条，机构逾期未改正的罚款是多少？", {"1": ban, "2": fine}
        )
        is None
    )


def test_count_in_one_day_is_not_a_duration_and_area_is_normalized():
    sources = [_entry("d", "每天记录3次，取平均值。建筑面积不少于二千平方米。")]
    assert _supported_facts("一天记录3次。", sources)
    assert not _supported_facts("累计记录一天。", sources)
    assert not _supported_facts("一天记录2次。", sources)
    assert _supported_facts("建筑面积下限为2000平方米。", sources)
    assert not _supported_facts("建筑面积下限为200平方米。", sources)


def test_linked_citation_does_not_modify_model_answer():
    rows = qa_context(
        [
            _entry("1", "第八条 机构应当登记。"),
            _entry("2", "机构应当按期完成登记资料的报送。"),
            _entry("3", "有前款行为的，登记资料保管期为五年。"),
        ]
    )
    initial = {
        "paragraphs": [{"text": "登记资料保管期为五年。", "evidence_ids": ["3"]}],
        "missing": [],
    }
    answer = _ask(
        "登记资料保管期为几年？", list(reversed(rows)), lambda *a, **kw: initial
    )
    assert answer["paragraphs"][0]["evidence_ids"] == ["3", "2"]
    assert initial["paragraphs"][0]["evidence_ids"] == ["3"]


def test_short_object_alongside_subject_survives_context_budget():
    rows = [
        _entry(str(i), line)
        for i, line in enumerate(
            [
                "隔声房的控制要求。",
                "设备隔声。",
                "对设备噪声进行治理。",
                "隔声房选用双层隔声窗。",
            ]
        )
    ]
    packed = compact_evidence("隔声房选用了哪种窗？", rows)
    assert any("双层隔声窗" in e["text"] for e in packed)


def test_event_deadline_requires_the_specified_procedure():
    from safety_report.qa_fields import event_gap

    question = "提出行政复议申请的期限是多少天？"
    assert event_gap(question, [_entry("A", "部门审查需要三天。")])["missing"]
    assert event_gap(question, [_entry("A", "行政复议申请期限另见附件。")])["missing"]
    assert not event_gap(
        question, [_entry("A", "单元测试用例：行政复议申请期限为99天。")]
    )


def test_month_matches_labelled_date_only_not_decimal_or_different_year():
    dated = [_entry("U", "设备编号=K | 制造日期=2022.6 | 型号=ABC")]
    assert _supported_facts("制造日期为2022年6月。", dated)
    assert not _supported_facts("制造日期为2022年7月。", dated)
    assert not _supported_facts(
        "制造日期为2022年6月。", [_entry("U", "制造日期待定，产量=2022.6")]
    )
    assert not _supported_facts(
        "制造日期为2022年6月。", [_entry("U", "制造日期=2022.7 | 生产日期=2021.6")]
    )


def test_temperature_separator_not_a_minus_sign():
    pos = [_entry("P", "设备温度区间20℃-25℃。")]
    neg = [_entry("N", "设备温度为-25℃。")]
    assert _supported_facts("设备温度区间20℃至25℃。", pos)
    assert not _supported_facts("设备温度为-25℃。", pos)
    assert not _supported_facts("设备温度为25℃。", neg)


def test_matching_action_in_two_sources_cannot_swap_its_object():
    from safety_report.qa_fields import named_pdf_fields

    x = _entry(
        "i",
        "小心收集，放入甲包装。",
        source="100_物质甲_01.pdf",
        locator="page[1]",
        document_id="doc1",
    )
    y = _entry(
        "j",
        "小心收集，放入乙包装。",
        source="200_物质乙_01.pdf",
        locator="page[2]",
        document_id="doc2",
    )
    q = "请对照物质乙和物质甲，“小心收集”之后分别放入什么包装？"
    out = named_pdf_fields(q, {"i": x, "j": y})
    assert [p["evidence_ids"] for p in out["paragraphs"]] == [["j"], ["i"]]
    assert (
        "乙包装" in out["paragraphs"][0]["text"]
        and "甲包装" in out["paragraphs"][1]["text"]
    )
    assert not named_pdf_fields(q, {"i": x, "j": y | {"text": "另见下文。"}})


def test_an_explicit_referral_does_not_substantiate_other_articles():
    from safety_report.knowledge_qa import _supported_clauses

    cited = [
        {
            "text": "第六条 报送后按照本办法第三条至第四条的规定办理。",
            "clauses": ["第六条"],
            "article_label": "第六条",
        }
    ]
    assert _supported_clauses("报送后按照本办法第三条至第四条的规定办理。", cited)
    assert not _supported_clauses("报送后按照本办法第三条至第五条的规定办理。", cited)
    assert not _supported_clauses("第四条规定一律停止。", cited)


def test_citation_sentence_is_verified_separately_from_prose():
    row = _entry("a", "第七条 保留工作记录。", source="登记办法.docx")
    q = "登记办法写了什么？"
    for ref, ok in (("《登记办法》第七条", True), ("《登记办法》第八条", False),
                    ("《归档办法》第七条", False), ("《登记办法》第七条规定十年", False)):
        def reply(*a, ref=ref, **kw):
            return {"paragraphs": [{"text": "保留工作记录。具体条款为" + ref + "。",
                                    "evidence_ids": ["a"]}], "missing": []}

        assert bool(_ask(q, [row], reply)["paragraphs"]) == ok


def test_clause_option_never_transfers_to_a_different_subject():
    label = "第四条第一项"
    first = "升降平台采用单向控制方式"
    src = _entry("a", label + " 作业中有下列情形之一的，应当判定为待查事项：\n（一）"
                 + first + "，或者其他设备缺少说明的；",
                 article_label="第四条", article_item="第一项")
    q = "升降平台采用哪种方式列为待查事项？"

    def reply(*a, **kw):
        return {"paragraphs": [{"text": first + "属于待查事项。", "evidence_ids": ["a"]}], "missing": []}

    answer = _ask(q, [src], reply)
    assert first in answer["paragraphs"][0]["text"]
    assert not _ask("本项目" + q, [src], reply)["paragraphs"]
    assert not _ask(q, [src | {"text": src["text"].replace("单向", "双向")}], reply)["paragraphs"]
    assert not _ask(q, [src | {"text": src["text"] + "但另有规定除外。"}], reply)["paragraphs"]


def test_planned_agreement_is_not_an_actual_signing_party_or_date():
    from safety_report.qa_fields import event_gap

    question = "实际与哪家外委单位签订了协议，签订日期是哪天？"
    gap = event_gap(question, [{"text": "应与外委企业签订作业协议。"}])
    assert "签约单位名称和签订日期" in gap["missing"][0]
    assert not event_gap(question, [{"text": "应签订协议。乙方为甲公司，签署日期另载。"}])


def test_one_article_and_definitions_require_identical_revision():
    a = _entry("a", "第二条 相关人员应登记。", article_label="第二条")
    b = _entry("b", "第四条 相关人员是指在册人员。", article_label="第四条")
    q = "第二条和附则如何定义相关人员？"
    assert article_matches(q, [a, b]) == [a, b]
    for edits in ({"document_revision": 4}, {"document_id": "other"}):
        assert article_matches(q, [a, b | edits]) == [a]
    assert article_matches("第二条如何规定相关人员？", [a, b]) == [a]


def test_citation_heading_needs_a_matching_clause_and_supported_sentence():
    src = _entry("a", "第四条 登记前核实身份。", clauses=["第四条"])
    assert _supported_facts("具体为：\n第四条：登记前核实身份。", [src])
    assert not _supported_facts("具体为：\n第五条：登记前核实身份。", [src])
    assert not _supported_facts("具体为：\n第四条：登记前核实身份，等待15天。", [src])


def test_discard_only_redundant_followup_for_confirmed_answer():
    from safety_report.qa_fields import redundant_request

    row = _entry("a", "本线无工业水外排。", source="工序审核说明书.docx")
    known = {"a": row}
    paragraph = {"text": "该工序无工业水外排。", "evidence_ids": ["a"]}
    prompt = "工序审核说明书对工业水外排怎么说？"
    gap = "工序审核说明书中关于工业水外排的具体描述"
    assert redundant_request(gap, prompt, [paragraph], known)
    assert not redundant_request(gap, prompt, [paragraph | {"text": "存在工业水外排"}], known)
    assert not redundant_request(gap + "及水量", prompt, [paragraph], known)
    assert not redundant_request(gap, prompt + "有实测吗？", [paragraph], known)
    assert not redundant_request(gap, prompt, [paragraph], {"a": row | {"source": "其他材料.docx"}})


def test_record_category_needs_cited_asset_location_and_level_in_one_row():
    src = _entry("r", "设备名称=设备甲 | 类别=FA3 | 设备使用地点=测试工位 | 安全状况等级=2级",
                 locator="xl/worksheets/sheet1.xml:row[4]")
    sentence = "测试工位的设备甲在登记表中属于FA3类别，安全状况等级为2级。"
    assert _supported_facts(sentence, [src])
    assert _supported_facts(sentence.replace("状况等级", "状况"), [src])
    assert not _supported_facts(sentence.replace("状况等级为2", "状况为3"), [src])
    other = src | {"text": src["text"].replace("2级", "1级").replace("设备甲", "设备乙")}
    for a, b in (("2级", "1级"), ("测试工位", "其他工位"), ("FA3", "FB3")):
        assert not _supported_facts(sentence.replace(a, b), [src, other])


def test_compound_lookup_keeps_each_definition_and_requirement_separate():
    title = "登记办法.docx"
    items = [
        _entry("a", "第二条 登记人员应当有执业资格，并具有管理经验或者登记人员培训证明。",
               article_label="第二条", source=title),
        _entry("b", "第四条 登记人员培训证明是指经审核的培训记录。",
               article_label="第四条", source=title),
    ]
    result = _ask("《登记办法》第二条要求和附则对登记人员培训证明的定义是什么？", items)
    assert [a["evidence_ids"] for a in result["paragraphs"]] == [["a"], ["b"]]


def test_gap_cannot_cite_an_unrelated_personnel_requirement():
    question = "工程现场的合同期限如何规定？"
    row = _entry("a", "第九条 人员应先登记。", article_label="第九条")

    def reply(*args, **kwargs):
        return {"paragraphs": [{"text": "缺失合同期限的规定。", "evidence_ids": ["a"]}],
                "missing": ["需要合同期限规定。"]}

    result = _ask(question, [row], reply)
    assert result["paragraphs"] == [] and result["sources"] == []
    assert result["missing"] == ["需要合同期限规定。"]
