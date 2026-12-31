from unittest.mock import Mock

from safety_report.enterprise_qa import answer_question
from safety_report.qa_datasheet import pack_datasheets
from safety_report.qa_sds_window import cover_topics, topical_lines


def row(key, product, text):
    return {
        "id": key,
        "document_id": product,
        "document_revision": 2,
        "source": product + ".pdf",
        "text": text,
        "locator": "page[2]",
        "qa_datasheet": True,
        "qa_product": product,
        "library": "internal",
    }


def test_rare_topic_gets_its_own_slot_without_displacing_the_lead():
    lead = row("x", "q31", "货号 AB 版次 2")
    same = row("y", "q31", "货号 BC 版次 2")
    contact = row("z", "q31", "进口商紧急联络电话 00000")
    pool = [lead, same, contact]
    picked = cover_topics("货号及进口商紧急联络电话", pool, [lead, same])
    assert picked[:2] == [lead, contact]


def test_repeated_headers_do_not_displace_condition_and_following_unit():
    text = "\n".join(
        ["制造商信息"] * 40 + ["燃烧速率", "5 mg/s", "温度为50℃"] + ["制造商信息"] * 8
    )
    window = topical_lines("燃烧速率是多少", text, 65)
    assert "燃烧速率\n5 mg/s\n温度为50℃" in window
    assert len(window) <= 65


def test_revision_log_keeps_only_requested_section_with_decimal_prefix():
    text = "部分 03: 通讯方式发生变更\n部分 13: 条件已修改\n部分 3: 增加成分标识"
    assert topical_lines("第3部分变更了哪些信息", text, 300).splitlines() == [
        text.splitlines()[0],
        text.splitlines()[2],
    ]


def test_four_sources_keep_at_least_one_window_each():
    docs = [
        row(f"{n}{i}", f"X{i}", "试验方法：" + "说明材料。" * 50 + "\n检验数据：编号 A")
        for n in range(2)
        for i in range(4)
    ]
    result = pack_datasheets("试验方法和检验数据分别是什么", docs)
    assert {h["document_id"] for h in result} == {"X0", "X1", "X2", "X3"}
    assert sum(len(h["text"]) for h in result) < 2048


def pair(complete, store):
    records = [
        row("id1", "z82", "标注部门为材料部。"),
        row("id2", "a28", "标注部门为采购部。"),
    ]
    store.can_read_text.return_value = True
    store.source_available.return_value = True
    return answer_question(
        "两份资料标注部门分别是什么？",
        records,
        {},
        complete=complete,
        store=store,
        user={"id": "u"},
    )


def test_incomplete_comparison_retries_once_and_requires_complete_citations():
    first = {
        "paragraphs": [{"text": "标注部门为材料部。", "evidence_ids": ["id1"]}],
        "missing": [],
    }
    other = {"text": "标注部门为采购部。", "evidence_ids": ["id2"]}
    complete = Mock(
        side_effect=[
            first,
            {"paragraphs": [*first["paragraphs"], other], "missing": []},
        ]
    )
    store = Mock()
    answer = pair(complete, store)
    assert complete.call_count == 2
    assert store.source_available.call_count == 4
    assert len(answer["sources"]) == 2 and not answer["missing"]
    assert complete.call_args_list[1].args[2]["qa_repair"]
    assert complete.call_args_list[1].args[1]["evidence"][0]["product_key"] == "a28"


def test_incomplete_second_attempt_cannot_overwrite_first_verified_fact():
    rows = [
        {"text": "标注部门为材料部。", "evidence_ids": ["id1"]},
        {"text": "标注部门为采购部。", "evidence_ids": ["id2"]},
    ]
    complete = Mock(side_effect=[{"paragraphs": [r], "missing": []} for r in rows])
    answer = pair(complete, Mock())
    assert complete.call_count == 2
    assert answer["paragraphs"] == rows[:1] and answer["missing"]


def test_reported_missing_evidence_is_not_a_request_to_guess():
    complete = Mock(
        return_value={
            "paragraphs": [{"text": "标注部门为材料部。", "evidence_ids": ["id1"]}],
            "missing": ["第二份资料标注部门缺少证据"],
        }
    )
    answer = pair(complete, Mock())
    assert complete.call_count == 1
    assert answer["missing"]


def test_chinese_name_and_quoted_list_within_sheet_versus_external_article():
    from safety_report.qa_datasheet import datasheet_hits
    from safety_report.qa_ranking import rerank

    h = row(
        "head",
        "RA",
        "CSDS\n1.化学品及企业标识\n中文名：试验品甲\n中文别名：物料甲；白色分散剂",
    )
    h["locator"] = "page[1]"
    b = row("a", "RA", "产品目录：按使用场所分类")
    for hit in (h, b):
        del hit["qa_datasheet"], hit["qa_product"]
    assert (
        rerank("试验品甲说明书内引用的《产品目录》怎么写的？", [h, b], [])[0]["id"]
        == "a"
    )
    assert datasheet_hits("白色分散剂的颜色", [h, b], 8)
    assert not datasheet_hits(
        "根据《产品目录》第十条，试验品甲说明书是否合规？", [h, b], 8
    )
    assert not datasheet_hits("三份文件中试验品甲和试验品乙的颜色", [h, b], 8)


def test_transport_status_on_same_line_keeps_exception_but_not_other_modes():
    from safety_report.qa_transport import transport_hits

    x = row("item", "XY", "IATA     未作规定\n其他信息：组合情形须单列。")
    assert (
        transport_hits("请说明 IATA 单独列项的 UN 编号和例外", [x])[0]["text"]
        == x["text"]
    )
    assert not transport_hits("请说明 IMDG 单独列项的 UN 编号和例外", [x])
    assert not transport_hits("IATA 的 UN 编号", [x])


def test_named_reports_each_retain_a_window():
    from safety_report.qa_packing import compact_evidence

    collection = []
    for n in range(3):
        h = row(str(n), str(n), ("产品甲额定功率在说明表列为2kW。\n" * 26))
        h.pop("qa_datasheet")
        h.pop("qa_product")
        h["qa_named_source"] = True
        collection.append(h)
    picks = compact_evidence("三份文件中产品甲的额定功率分别是多少", collection)
    assert {h["id"] for h in picks} == {"0", "1", "2"}


def test_identifier_mismatch_surfaces_specific_gap_instead_of_unrelated_value():
    store = Mock()
    store.source_available.return_value = True
    store.can_read_text.return_value = True
    model = Mock(
        return_value={
            "paragraphs": [{"text": "检验证书编号为AB100。", "evidence_ids": ["c"]}],
            "missing": [],
        }
    )
    answer = answer_question(
        "检验证书编号是什么？",
        [row("c", "X03", "产品说明书编号为AB100。")],
        {},
        complete=model,
        store=store,
        user={"id": "u"},
    )
    assert not answer["paragraphs"]
    assert any("证书" in gap and "编号" in gap for gap in answer["missing"])


def test_prior_values_are_not_proved_by_revision_notices():
    from safety_report.qa_sds_validation import prior_revision_gap

    known = {
        "a": row(
            "a",
            "B-22",
            "版本：3.0 前次修订日期：2019-09-20\n沸点：70 ℃\n沸点数据已修改。",
        )
    }
    assert "原始数值" in prior_revision_gap("更改版前的沸点是多少？", known)
    assert "版本号" in prior_revision_gap("上一版的版本号是多少？", known)
    assert not prior_revision_gap("上一版修订日期是什么？", known)
    assert not prior_revision_gap("沸点是多少？", known)
    known["a"]["text"] += "\n原值为69 ℃，现值为70 ℃"
    assert not prior_revision_gap("修订前的沸点是多少？", known)


def test_revision_guard_runs_before_model_generation():
    store = Mock()
    store.source_available.return_value = True
    store.can_read_text.return_value = True
    complete = Mock(side_effect=AssertionError("Do not guess historical values."))
    answer = answer_question(
        "修订前的凝固点是多少？",
        [row("x", "A-10", "凝固点：-31 ℃")],
        {},
        complete=complete,
        store=store,
        user={"id": "u"},
    )
    assert not answer["paragraphs"] and "修订前" in answer["missing"][0]
