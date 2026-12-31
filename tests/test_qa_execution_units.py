"""Test the whole template path, including question-scoped rounding."""

import pytest
from test_qa_execution import block, build, para, table

from safety_report.qa_execution import prepare, restore
from safety_report.qa_execution_review import make_review


@pytest.fixture(autouse=True)
def live(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_EXECUTION", "1")
    monkeypatch.setenv("ANSHE_QA_PACK_FIELDS", "1")


def test_pack_fields_separate_opt_in(monkeypatch):
    rows = [
        block(0, "下表整箱交付，每箱装17件。"),
        table(1, ["产品", "交付量（箱）"], ["组件", "8"]),
    ]
    index, msg, _ = build(rows)
    assert "〔折合136件[F3]〕" in msg["evidence"][1]["text"]
    monkeypatch.delenv("ANSHE_QA_PACK_FIELDS")
    original, msg, guide = build(rows)
    assert not original.derived and "〔折合" not in str(msg) + guide
    assert original.fields == {k: v for k, v in index.fields.items() if k != "F3"}


def compute(rows, q, text):
    known = {r["id"]: r for r in rows}
    index, payload, _ = prepare({"question": q, "evidence": rows}, known, False)
    p = para(text, (rows[-1]["id"],))
    skeleton, values = index.expand(p, known, q)
    review = make_review(index, payload, {"paragraphs": [p], "missing": []}, {0})
    return (
        restore(skeleton["text"], values),
        set(skeleton["evidence_ids"]),
        review["checks"][0]["values"],
    )


def test_shared_unit_is_a_cited_input_and_preserves_header_exceptions():
    rows = [
        block(0, "下表是已完成抽检的记录，数量单位均为册。"),
        block(1, "验收结果"),
        table(
            2,
            ["编号", "交付", "留档", "单价（元）", "用时（小时）"],
            ["X1", "72", "11", "8", "7"],
        ),
    ]
    i, *_ = build(rows)
    assert [x.unit for x in i.fields.values()] == ["册", "册", "元", "小时"]
    text, refs, _ = compute(
        rows, "交付扣除留档后有几册？", "交付扣除留档后有{{F1-F2}}册。"
    )
    assert text == "交付扣除留档后有61册。" and refs == {"0", "2"}


@pytest.mark.parametrize(
    "problem", ["wrong_doc", "rev", "conflict", "gap", "unrelated", "clipped"]
)
def test_unit_note_rejects_ambiguity(problem):
    note = block(0, "本表数量单位为页。")
    title = block(1, "工单")
    if problem == "wrong_doc":
        note["source"] = "其他.docx"
    if problem == "rev":
        note["document_revision"] = 2
    if problem == "conflict":
        note["text"] += "但核对列另计。"
    if problem == "gap":
        title["text"] = "首轮核对已经完成。"
    if problem == "unrelated":
        note["text"] = "上表数量单位为页。"
    if problem == "clipped":
        note["offset"] = 5
    rows = [note, title, table(2, ["已印", "核对"], ["91", "17"])]
    if problem == "clipped":
        assert build(rows) is None
        return
    with pytest.raises(ValueError):
        compute(rows, "合计？", "合计{{F1+F2}}页。")


def test_quantity_role_and_price_basis_must_match():
    rows = [
        table(
            0,
            ["类别", "单价（元）", "计价单位"],
            ["校对", "0.25", "页"],
            ["装订", "3", "册"],
        ),
        table(1, ["内容", "总量（页）", "撤销（页）"], ["文稿", "357", "49"]),
    ]
    assert compute(rows, "校对费？", "校对费为{{F1*(F3-F4)}}元。")[:2] == (
        "校对费为77元。",
        {"0", "1"},
    )
    with pytest.raises(ValueError):
        compute(rows, "费用？", "费用为{{F2*(F3-F4)}}元。")


def test_full_load_header_supplies_both_dimensions():
    rows = [table(0, ["品名", "每箱满装本数", "合格（本）"], ["画册", "28", "302"])]
    assert (
        compute(rows, "能装满几箱？", "画册能装满{{floordiv(F2,F1)}}箱。")[0]
        == "画册能装满10箱。"
    )


def test_derived_packing_count_keeps_original_labels_and_scope():
    rows = [
        block(0, "仓库按下表整箱配送，每箱装13只。请收货后清点。"),
        table(1, ["门店", "计划量（箱）"], ["城南店", "6"], ["城北店", "7"]),
        table(2, ["门店", "计划量（箱）"], ["城北店", "3"]),
    ]
    index, msg, guide = build(rows)
    assert "计划量（箱）=6[F2]〔折合78只[F5]〕" in msg["evidence"][1]["text"]
    assert "〔折合" not in msg["evidence"][2]["text"]
    assert "〔折合" in guide and set(index.derived) == {"F5", "F6"}
    known = {r["id"]: r for r in rows}
    q = "城南店计划配送多少只？"
    p, values = index.expand(para("城南店计划配送{{F5}}只。"), known, q)
    assert restore(p["text"], values).startswith("城南店计划配送78只")
    assert set(p["evidence_ids"]) == {"0", "1"}
    assert values == ["78"]
    for expr in ("F6", "F2-F1", "F2*F1", "F5+F1"):
        with pytest.raises(ValueError):
            index.expand(para("城南店计划配送{{" + expr + "}}只。"), known, q)


def test_same_row_quantity_supports_different_products_without_reuse():
    rows = [
        table(
            1,
            ["产品", "整箱数", "每箱实装件数", "退回（件）"],
            ["短尺", "5", "14", "3"],
            ["长尺", "4", "10", "1"],
        )
    ]
    _index, msg, _ = build(rows)
    assert "〔折合70件[F7]〕" in msg["evidence"][0]["text"]
    q = "扣除退回后长尺还有多少件？"
    assert compute(rows, q, "长尺扣除退回后为{{F8-F6}}件。")[2] == ["39"]
    for expr in ("F8+F5", "F7-F3", "F8+F8"):
        with pytest.raises(ValueError):
            compute(rows, q, "长尺为{{" + expr + "}}件。")


@pytest.mark.parametrize(
    "note",
    [
        "下表整箱配送，每箱装10只。但尾箱另计。",
        "下表整箱配送，每箱装10只。每箱装12只。",
        "下表整箱配送，每包装10只。",
        "下表整箱配送，每箱装10只以上。",
        "上表整箱配送，每箱装10只。",
        "禁止按下表整箱配送，每箱装10只。",
        "下表整箱配送，每箱装10只，末箱除外。",
        "下表整箱配送，每箱装0只。",
    ],
)
def test_uncertain_packages_are_not_projected(note):
    rows = [block(0, note), table(1, ["产品", "交付量（箱）"], ["长沙发", "5"])]
    assert not build(rows)[0].derived


@pytest.mark.parametrize(
    "change",
    [
        {"document_id": "other"},
        {"document_revision": 2},
        {"source": "另表.docx"},
        {"raw_text": "原段含有其他条件。"},
        {"locator": "body[2]"},
    ],
)
def test_unrelated_packing_notes_never_transfer(change):
    rows = [
        block(0, "下表整箱交付，每箱装17件。", **change),
        table(1, ["产品", "交付量（箱）"], ["组件", "8"]),
    ]
    assert not build(rows)[0].derived


@pytest.mark.parametrize("name", ["每箱最多装件数", "每箱满装件数", "每箱容量（件）"])
def test_capacity_is_not_a_pack_count(name):
    rows = [table(0, ["产品", "整箱数", name], ["螺丝", "4", "16"])]
    assert not build(rows)[0].derived


def test_percent_only_on_final_value_with_source_quantities_and_question_precision():
    rows = [table(0, ["组别", "保留（页）", "撤销（页）"], ["初校", "12", "1"])]
    q = "撤销的占比是多少？百分比保留两位小数。"
    result = compute(rows, q, "撤销的占比为{{percent(F2,F1+F2)}}%。")
    assert result == ("撤销的占比为7.69%。", {"0"}, ["7.69"])
    for wrong in (
        "{{percent(F2,F1+F2)}}页",
        "{{percent(F2,F1+F2)}}",
        "{{percent(F2,F1+F2)+F1}}%",
        "{{F2/(F1+F2)*100}}%",
    ):
        with pytest.raises(ValueError):
            compute(rows, q, "占比" + wrong + "。")
