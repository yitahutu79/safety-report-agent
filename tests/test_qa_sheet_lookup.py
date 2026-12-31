"""Direct sheet answers must be traceable to the exact visible, authorized cells."""

from copy import deepcopy

import pytest

from safety_report.enterprise_ingest import qa_context
from safety_report.knowledge_qa import _supported_facts
from safety_report.qa_sheet_lookup import sheet_lookup


def _fixture(tab, identity, *records, headers=None):
    headers = headers or (
        "设备编号",
        "设备名称",
        "类别",
        "检验日期",
        "报告编号",
        "下次检验日期",
        "资料登记",
    )
    raw = []
    for n, record in enumerate((headers, *records), 1):
        raw.append(
            {
                "id": f"{identity}:{n}",
                "locator": f"xl/worksheets/sheet{identity}.xml:row[{n}]",
                "source": "甲区记录.xlsx",
                "document_id": "test",
                "sheet_index": identity,
                "sheet_name": tab,
                "text": " | ".join(
                    f"{chr(65 + i)}{n}={value}" for i, value in enumerate(record)
                ),
                "clauses": [],
            }
        )
    return {r["id"]: r for r in qa_context(raw)}


def _record(code, date, report, future, flag="无"):
    return (code, "起重设备", "移动式", date, report, future, flag)


def _check(question, known):
    copy = deepcopy(known)
    answer = sheet_lookup(question, known)
    assert answer and not answer["missing"]
    assert known == copy
    for paragraph in answer["paragraphs"]:
        (key,) = paragraph["evidence_ids"]
        assert _supported_facts(paragraph["text"], [known[key]])
    return answer["paragraphs"]


def test_actual_year_not_planned_and_no_unrelated_fields():
    known = _fixture(
        "设备内部检验",
        1,
        _record("3#", "2020-08-13", "AB19", "2024-06-20"),
        _record("3#", "2024-02-15", "AB23", "2027-06-20"),
    )
    question = "按《甲区记录》3号起重设备2024年的内检报告编号及下次检验日期？"
    (paragraph,) = _check(question, known)
    assert paragraph["evidence_ids"] == ["1:3"]
    assert "AB23" in paragraph["text"] and "2027-06-20" in paragraph["text"]
    assert "AB19" not in paragraph["text"] and "移动式" not in paragraph["text"]
    unresolved = sheet_lookup(question.replace("2024", "2027"), known)
    assert not unresolved["paragraphs"] and "实际检验" in unresolved["missing"][0]


def test_same_asset_independent_sheets_and_missing_counterpart():
    periodic = _fixture(
        "起重设备定期检验", 1, _record("KX-85", "2022-08-14", "PQ42", "2025-08-14")
    )
    annual = _fixture(
        "起重设备年检", 2, _record("KX-85", "2022-08-14", "AB42", "2023-08-14")
    )
    question = "KX-85的年检和定检各写了哪个报告编号？"
    a, b = _check(question, periodic | annual)
    assert a["evidence_ids"] == ["2:2"] and "AB42" in a["text"]
    assert b["evidence_ids"] == ["1:2"] and "PQ42" in b["text"]
    assert sheet_lookup(question, periodic) is None
    for row in annual.values():
        row["document_id"] = "other"
    assert sheet_lookup(question, annual | periodic) is None


def _vessel_checks(mode, sheet, name, code, due):
    return _fixture(
        "容器" + mode,
        sheet,
        ("85L储液罐", "Q42-0018", "Q42-0018", "2022-01-03", "2024-01-03"),
        (name, code, code, "2022-01-04", due),
        headers=("设备名称", "产品编号", "单位内部编号", "检验日期", "下次检验日期"),
    )


def test_capacity_is_part_of_name_when_comparing_inspection_sheets():
    from safety_report.knowledge_qa import answer_question

    annual = _vessel_checks("年检", 1, "85L储液罐", "Q42-001", "2023-01-04")
    periodic = _vessel_checks("定检 ", 2, "85L储液罐", "Q42-001", "2026-01-04")
    q = "查《甲区记录》的85L储液罐Q42-001。容器年检和定检两张表中的下次检验日期分别是哪天？"
    answer = answer_question(
        q,
        [r for r in (periodic | annual).values() if r.get("sheet_headers")],
        {"enterprise_fact_qa": True},
        complete=lambda *a, **kw: pytest.fail("Both exact rows are available"),
    )
    first, second = answer["paragraphs"]
    assert not answer["missing"]
    assert (
        first["evidence_ids"] == ["1:3"]
        and "年检" in first["text"]
        and "2023-01-04" in first["text"]
    )
    assert (
        second["evidence_ids"] == ["2:3"]
        and "定检" in second["text"]
        and "2026-01-04" in second["text"]
    )
    assert "2022" not in str(answer["paragraphs"]) and "0018" not in str(
        answer["paragraphs"]
    )


@pytest.mark.parametrize(
    ("name", "code", "due"),
    [
        ("50L储液罐", "Q42-001", "2026-01-04"),
        ("85L储液罐", "Q42-0019", "2026-01-04"),
        ("85L储液罐", "Q42-001", ""),
    ],
)
def test_cross_sheet_comparison_needs_same_asset_and_visible_dates(name, code, due):
    annual = _vessel_checks("年检", 1, "85L储液罐", "Q42-001", "2023-01-04")
    periodic = _vessel_checks("定检", 2, name, code, due)
    q = "85L储液罐Q42-001的年检和定检中下次检验日期各是什么？"
    assert sheet_lookup(q, annual | periodic) is None


def test_multiple_exact_codes_preserve_cardinality_and_question_order():
    known = _fixture(
        "物品清单",
        3,
        _record("XY451", "", "", "", "有"),
        _record("XY452", "", "", ""),
        _record("XY4510", "", "", ""),
    )
    question = "XY452 与 XY451 资料登记分别是什么？"
    a, b = _check(question, known)
    assert a["evidence_ids"] == ["3:3"] and "无" in a["text"]
    assert b["evidence_ids"] == ["3:2"] and "有" in b["text"]
    assert sheet_lookup(question.replace("XY451", "XY454"), known) is None
    gap = sheet_lookup("XY452 的资料登记后续是否补办，何时办理？", known)
    assert not gap["paragraphs"] and "后续记录" in gap["missing"][0]


@pytest.mark.parametrize(
    "question",
    [
        "《乙区记录》里K21的资料登记是什么？",
        "K21的资料登记说明是否符合要求？",
        "K21的资料登记编号是多少？",
        "K21的检验日期是什么？",
        "检验日期及报告编号是什么？",
        "K21的定检报告编号是什么？",
        "K21的最新报告编号是什么？",
    ],
)
def test_ambiguous_inferential_or_lost_dates_defer(question):
    known = _fixture("设备年检", 1, _record("K21", "43623", "AA22", ""))
    assert sheet_lookup(question, known) is None


def test_no_recovery_from_elided_columns_or_conflicting_rows():
    known = _fixture(
        "设备年检", 1, _record("X55", "", "HH1", ""), _record("X55", "", "HH2", "")
    )
    question = "X55 的报告编号是什么？"
    assert sheet_lookup(question, known) is None
    del known["1:3"]
    entry = known["1:2"]
    assert "HH1" in entry["raw_text"]
    entry["text"] = entry["text"].replace("报告编号=HH1", "")
    assert sheet_lookup(question, known) is None


def test_enterprise_answer_uses_projected_row_and_preserves_source():
    from safety_report.knowledge_qa import answer_question

    def no_model(*args, **kwargs):
        pytest.fail("Exact cell projection does not need model completion")

    rows = _fixture("设备年检", 4, _record("X55", "2023-06-05", "HH1", "2024-05-06"))
    answer = answer_question(
        "按《甲区记录》，X55的年检报告编号是什么？",
        list(rows.values()),
        {"enterprise_fact_qa": True},
        complete=no_model,
    )
    assert not answer["missing"]
    (p,) = answer["paragraphs"]
    assert "HH1" in p["text"] and p["evidence_ids"] == ["4:2"]
    (source,) = answer["sources"]
    assert source["locator"] == rows["4:2"]["locator"]


@pytest.mark.parametrize("suffix", ["证号", "的证号", "号", "编号", "的号码"])
@pytest.mark.parametrize("flag", ["有", "无"])
def test_credentials_distinguish_presence_from_number(suffix, flag):
    known = _fixture(
        "机具登记",
        3,
        ("Q82", flag, "G218"),
        ("Q83", "无", "B02"),
        headers=("设备编号", "操作许可证", "报告编号"),
    )
    answer = sheet_lookup(f"Q82的操作许可证{suffix}是多少？", known)
    assert not answer["paragraphs"] and "证号" in answer["missing"][0]
    assert "G218" not in str(answer)
    (row,) = _check("Q82的操作许可证一栏怎么登记的？", known)
    assert f"操作许可证为{flag}" in row["text"]


def test_number_column_wins_over_presence_and_aliases_are_unambiguous():
    known = _fixture(
        "机具登记",
        1,
        ("Q82", "有", "KT89", "AB9"),
        headers=("设备编号", "操作许可证", "操作许可证编号", "报告编号"),
    )
    (row,) = _check("Q82的操作许可证证号和报告号？", known)
    assert "操作许可证编号为KT89" in row["text"] and "报告编号为AB9" in row["text"]
    assert "操作许可证为有" not in row["text"]


def test_ambiguous_alias_and_duplicate_header_defer():
    known = _fixture(
        "机具登记",
        1,
        ("Q82", "KT89", "AB9", "旧", "新"),
        headers=("设备编号", "操作许可证编号", "操作许可证号码", "备注", "备注"),
    )
    assert sheet_lookup("Q82的操作许可证证号？", known) is None
    assert sheet_lookup("Q82的操作许可证编号和备注？", known) is None
    (row,) = _check("Q82的操作许可证编号？", known)
    assert "KT89" in row["text"] and "AB9" not in row["text"]


def test_unavailable_number_column_cannot_be_recovered_from_hidden_text():
    known = _fixture(
        "机具登记",
        1,
        ("Q82", "有", "KT89", "封存"),
        headers=("设备编号", "操作许可证", "操作许可证编号", "备注"),
    )
    row = known["1:2"]
    assert "KT89" in row["raw_text"]
    row["text"] = row["text"].replace("操作许可证编号=KT89 | ", "")
    answer = sheet_lookup("Q82的操作许可证证号和备注？", known)
    assert "KT89" not in str(answer) and "证号" in answer["missing"][0]
    assert "备注为封存" in answer["paragraphs"][0]["text"]


def _storage_rows():
    return _fixture(
        "压力设备 ",
        3,
        ("12A-657", "HY5号线", "2032.8", "封存", "2018.9"),
        ("12A-655", "HY5号线", "2030.1", "", "2018.6"),
        ("12A-657", "HY8号线", "2026.10", "运行", "2019.12"),
        headers=("产品编号", "所在位置", "寿命到期时间", "备注", "生产日期"),
    )


@pytest.mark.parametrize("suffix", ["时间", "日期", "年月"])
def test_location_code_and_product_number_match_same_row(suffix):
    known = _storage_rows()
    q = f"请查《甲区记录》压力设备表，HY5号线设备12A-657的寿命到期{suffix}是哪个年月？备注如何记录？"
    (row,) = _check(q, known)
    assert row["evidence_ids"] == ["3:2"]
    assert "寿命到期时间为2032.8" in row["text"] and "备注为封存" in row["text"]
    assert "2018" not in row["text"]
    assert sheet_lookup(q.replace("HY5", "HY8").replace("657", "655"), known) is None
    assert (
        sheet_lookup("HY5号线12A-657寿命到期时间是什么？现在是否已到期？", known)
        is None
    )


def test_partial_projection_reports_missing_field_without_borrowing_other_rows():
    known = _storage_rows()
    answer = sheet_lookup("HY5号线12A-655寿命到期时间和备注？", known)
    (row,) = answer["paragraphs"]
    assert row["evidence_ids"] == ["3:3"] and "2030.1" in row["text"]
    assert "备注" in answer["missing"][0] and "封存" not in str(answer)


def test_enterprise_multi_field_expiry_and_notes():
    from safety_report.knowledge_qa import answer_question

    known = _storage_rows()
    answer = answer_question(
        "HY5号线设备12A-657的寿命到期时间是哪个年月？备注中标明的状态是什么？",
        list(known.values()),
        {"enterprise_fact_qa": True},
        complete=lambda *a, **kw: pytest.fail("Direct lookup should resolve"),
    )
    (p,) = answer["paragraphs"]
    assert (
        p["evidence_ids"] == ["3:2"] and "2032.8" in p["text"] and "封存" in p["text"]
    )
    assert not answer["missing"]


def _vehicle_rows(*records):
    return _fixture(
        "车辆登记",
        2,
        *records,
        headers=("品牌", "型号", "车牌号／编号", "型号", "产品编号", "备注"),
    )


@pytest.mark.parametrize("query", ["星光8TC31叉车的车牌号？", "型号为8TC31的车牌号？"])
def test_composite_identifier_by_model_in_visible_repeated_column(query):
    from safety_report.knowledge_qa import answer_question

    known = _vehicle_rows(
        ("星光", "8TC310", "鲁XX2180", "57K23", "U87", "运货"),
        ("星光", "8TC31", "鲁XX2189", "", "H88", "卸货"),
    )
    answer = answer_question(
        query,
        list(known.values()),
        {"enterprise_fact_qa": True},
        complete=lambda *a, **kw: pytest.fail("Direct lookup should resolve"),
    )
    (row,) = answer["paragraphs"]
    assert row["evidence_ids"] == ["2:3"]
    assert "车牌号／编号为鲁XX2189" in row["text"] and "8TC31" in row["text"]
    assert "U87" not in row["text"] and "H88" not in row["text"]
    assert not answer["missing"]


def test_ambiguous_or_hidden_model_does_not_pick_nearest_plate():
    known = _vehicle_rows(
        ("星光", "8TC31", "鲁XX2180", "57K23", "U87", "运货"),
        ("星光", "8TC31", "鲁XX2189", "", "H88", "卸货"),
    )
    assert sheet_lookup("8TC31的车牌号？", known) is None
    assert sheet_lookup("型号为U87的车牌号？", known) is None
    assert sheet_lookup("8TC3的车牌号？", known) is None
    assert sheet_lookup("鲁XX2180的型号是什么？", known) is None
    assert sheet_lookup("8TC31的编号是什么？", known) is None
    del known["2:3"]
    row = known["2:2"]
    assert "8TC31" in row["raw_text"]
    row["text"] = row["text"].replace("型号=8TC31 | ", "")
    assert sheet_lookup("8TC31的车牌号？", known) is None


def test_numeric_identifier_constrains_location_and_preserves_leading_zeros():
    known = _fixture(
        "仪表记录",
        4,
        ("AB3号线", "007912", "B632"),
        ("AB3号线", "7912", "B631"),
        ("AB4号线", "007911", "B630"),
        headers=("使用地点", "出厂编号", "检定证书编号"),
    )
    q = "AB3号线仪表出厂编号为007912，检定证书编号是什么？"
    (row,) = _check(q, known)
    assert row["evidence_ids"] == ["4:2"] and "B632" in row["text"]
    assert "007912" in row["text"] and "B631" not in row["text"]
    assert sheet_lookup(q.replace("007912", "007911"), known) is None
    assert sheet_lookup(q.replace("007912", "00791"), known) is None


def _valves(a="YX21", b="YX22"):
    return _fixture(
        "阀门明细 ",
        3,
        (a, "X89", "甲区回流管", "2.4MPa", "备用"),
        (b, "X88", "乙区给水管", "1.2MPa", "在用"),
        ("YX220", "X87", "丙区回流管", "3.6MPa", "封存"),
        headers=(
            "场内编号",
            "出厂编号",
            "安装位置",
            "安装位置最高工作压力",
            "使用状态",
        ),
    )


@pytest.mark.parametrize(
    ("a", "b", "sep"),
    [("YX21", "YX22", "和"), ("0021", "0022", "、"), ("YX21", "YX210", "与")],
)
def test_identifier_list_binds_one_column_and_returns_installation_per_row(a, b, sep):
    known = _valves(a, b)
    q = f"场内编号{b}{sep}{a}分别安装在哪条管路上，各自的使用状态是什么？"
    first, second = _check(q, known)
    assert (
        first["evidence_ids"] == ["3:3"]
        and "乙区给水管" in first["text"]
        and "在用" in first["text"]
    )
    assert (
        second["evidence_ids"] == ["3:2"]
        and "甲区回流管" in second["text"]
        and "备用" in second["text"]
    )
    assert "MPa" not in str([first, second])
    assert sheet_lookup(q.replace(sep + a, sep + "X89"), known) is None


def test_missing_installation_never_uses_pressure_or_hidden_column():
    known = _valves()
    row = known["3:2"]
    row["text"] = row["text"].replace("安装位置=甲区回流管 | ", "")
    assert "甲区回流管" in row["raw_text"]
    answer = sheet_lookup("场内编号YX21与YX22分别安装在哪里、使用状态如何？", known)
    assert "甲区回流管" not in str(answer) and "MPa" not in str(answer)
    assert "安装位置" in answer["missing"][0] and "YX21" in answer["missing"][0]
    assert "乙区给水管" in answer["paragraphs"][1]["text"]


def test_enterprise_table_retains_implicit_installation_for_each_code():
    from safety_report.knowledge_qa import answer_question

    answer = answer_question(
        "《甲区记录》的阀门明细表中，场内编号YX21和YX22分别安装在哪条管路上，各自的使用状态是什么？",
        list(_valves().values()),
        {"enterprise_fact_qa": True},
        complete=lambda *a, **kw: pytest.fail("Direct lookup should resolve"),
    )
    first, second = answer["paragraphs"]
    assert not answer["missing"]
    assert (
        first["evidence_ids"] == ["3:2"]
        and "甲区回流管" in first["text"]
        and "备用" in first["text"]
    )
    assert (
        second["evidence_ids"] == ["3:3"]
        and "乙区给水管" in second["text"]
        and "在用" in second["text"]
    )


def test_project_conditional_instruction_only_when_unique():
    sheet = "记录要求"
    rule = "应将原件或副本上墙，无法上墙时放入档案。"
    rows = _fixture(sheet, 1, ("操作证", rule), headers=("分类", "管理规定"))
    q = "记录要求中操作证如何保管，无法上墙时放在哪里？"
    found = sheet_lookup(q, rows)
    assert found and found["paragraphs"][0]["text"] == rule
    assert sheet_lookup(q.replace("操作证", "说明书"), rows) is None
    second = _fixture(sheet, 2, ("操作证", rule), headers=("分类", "管理规定"))
    assert sheet_lookup(q, rows | second) is None


def test_inspection_actor_never_uses_manufacturer_or_another_rows_organization():
    headers = ("器具名称", "出厂编号", "生产厂家", "检定日期", "检定证书编号", "检定单位")
    rows = _fixture(
        "仪表记录", 3,
        ("压力表", "01723", "制造计量设备公司", "2024-07-09", "AJ330", ""),
        ("压力表", "01724", "制造计量设备公司", "2024-07-09", "AJ331", "其他测量中心"),
        ("压力表", "01723", "制造计量设备公司", "2023-07-09", "AJ328", "旧测量中心"),
        headers=headers,
    )
    q = "《甲区记录》出厂编号01723的压力表在2024年7月由哪一家计量机构检定？"
    result = sheet_lookup(q, rows)
    assert result and not result["paragraphs"] and "检定机构名称" in result["missing"][0]
    assert not any(name in str(result) for name in ("制造计量设备公司", "其他测量中心", "旧测量中心", "AJ330"))
    (answer,) = _check(q.replace("2024年", "2023年"), rows)
    assert answer["evidence_ids"] == ["3:4"] and "旧测量中心" in answer["text"]
    assert sheet_lookup(q.replace("2024年7月", "2024年8月"), rows) is None


def test_unresolved_question_in_another_sheet_defers_instead_of_answering_one_field():
    annual = _fixture("压力管道年检", 5, ("东区供气管路", "GC3", "2级"),
                      headers=("设备名称", "类别", "安全状况等级"))
    periodic = _fixture("压力管道定检", 6, ("东区供气管路", "GC3", "2级"),
                        headers=("设备名称", "类别", "安全状况等级"))
    rules = _fixture("管道检验要求", 1, ("GC3", "不超过八年检验一次，年度检验至少每年一次"),
                     headers=("类别", "管理规定"))
    q = "东区供气管路在年检表中属于什么类别、安全状况几级？对应“管道检验要求”表，定检最长间隔和年检最低频次怎么写？"
    assert sheet_lookup(q, annual | periodic | rules) is None
    (answer,) = _check("东区供气管路在年检表中属于什么类别？", annual)
    assert "GC3" in answer["text"]


def test_blank_requires_visible_empty_cell_not_just_a_header_or_raw_cell():
    rows = _fixture("设备资料登记", 4, ("TX901", "", "无"),
                    headers=("设备编号", "运行检验", "出厂检验"))
    q = "TX901的“运行检验”和“出厂检验”两栏分别填有、无，还是留空？"
    result = sheet_lookup(q, rows)
    assert "出厂检验为无" in result["paragraphs"][0]["text"]
    assert "留空" not in str(result) and "无法确认“运行检验”栏" in result["missing"][0]
    assert "B2=" in rows["4:2"]["raw_text"]
    rows["4:2"]["text"] += " | 运行检验="
    (answer,) = _check(q, rows)
    assert "运行检验栏留空" in answer["text"] and "出厂检验为无" in answer["text"]
    rows["4:2"]["raw_text"] = rows["4:2"]["raw_text"].replace("B2=", "B2=有")
    result = sheet_lookup(q, rows)
    assert "留空" not in str(result) and "无法确认“运行检验”栏" in result["missing"][0]
