import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from safety_report.enterprise_qa import answer_question
from safety_report.qa_adaptive import select_project
from safety_report.qa_execution import prepare, restore


def block(i, text, **kw):
    return {
        "id": str(i),
        "source": "记录.docx",
        "locator": f"body[{i}]",
        "text": text,
        "kind": "paragraph",
        "document_id": "d",
        "document_revision": 1,
        "sha256": "digest",
        "corpus": "project",
        "library": "internal",
        **kw,
    }


def table(i, *lines):
    return block(
        i,
        "\n".join(" | ".join(cells) for cells in lines),
        kind="table",
        table_simple=True,
        table_rows=list(lines),
        table_start_row=2,
    )


Q = "甲组扣除暂停后工作多久？按整段收费，须付多少钱？"


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    for k in (
        "STRUCTURED_REVIEW",
        "PLANNER",
        "ADAPTIVE",
        "EXECUTION",
        "TABLE_VIEW",
        "REWRITE",
    ):
        monkeypatch.setenv("ANSHE_QA_" + k, "1")
    return [
        table(
            0,
            ["班次编号", "班组", "工作分钟", "暂停分钟"],
            ["1001", "甲组", "71", "18"],
            ["1002", "乙组", "96", "3"],
        ),
        block(1, "实际工作需扣除暂停，每20分钟一段，不足一段按一整段收取。"),
        table(2, ["档位", "每段价格（元）"], ["甲组", "13"]),
        table(
            3,
            ["批号", "开始", "结束"],
            ["B14", "10:15", "10:53"],
            ["B17", "11:35", "11:49"],
        ),
    ]


def build(rows):
    return prepare({"question": Q, "evidence": rows}, {r["id"]: r for r in rows}, False)


def para(text, ids=("1",)):
    return {"text": text, "evidence_ids": list(ids)}


def expand(rows, text, refs=("1",)):
    idx, *_ = build(rows)
    p, nums = idx.expand(para(text, refs), {r["id"]: r for r in rows}, Q)
    return restore(p["text"], nums), set(p["evidence_ids"])


def ask(rows, fn):
    selected = select_project(Q, rows, rows[:1], ["d"], {})
    result = answer_question(
        Q, selected, {}, store=Mock(), user={"id": "u"}, complete=fn
    )
    return result, selected.trace


def test_original_cells_are_bound_and_cited(rows):
    original = deepcopy(rows)
    idx, payload, _ = build(rows)
    assert len(idx.fields) == 10
    annotated = payload["evidence"][0]["text"]
    assert "工作分钟=71[F1]" in annotated and "1001[F" not in annotated
    assert "每20分钟[F5]" in payload["evidence"][1]["text"]
    assert rows == original
    text, used = expand(
        rows,
        "甲组实际工作{{F1-F2}}分钟，按{{ceildiv(F1-F2,F5)}}段计费，共{{ceildiv(F1-F2,F5)*F6}}元。",
    )
    assert text == "甲组实际工作53分钟，按3段计费，共39元。"
    assert used == {"0", "1", "2"}
    assert expand(rows, "实际工作{{minutes(F7,F8)}}分钟。")[0] == "实际工作38分钟。"


@pytest.mark.parametrize(
    "expr",
    [
        "F1+F1",
        "F1-23",
        "F1-F6",
        "F99",
        "F0",
        "F1*F6",
        "F1 / F2",
        "minutes(F7,F10)",
        "minutes(F8,F7)",
        "minutes(F7,F1)",
        "os.getenv(F1)",
        "F1.__class__",
        "F1*1",
        "'F1'",
        "1e5",
        "minute(F1)",
        "F1 + (",
        "F1-F2}}1{{F1",
    ],
)
def test_forbid_missing_unsupported_or_unsourced_math(rows, expr):
    with pytest.raises(ValueError):
        expand(rows, "工作{{" + expr + "}}分钟。")


@pytest.mark.parametrize(
    "text",
    [
        "工作{{F1-F2}}万元。",
        "工作{{F1-F2}}分钟/次。",
        "工作-{{F1-F2}}分钟。",
        "工作{{F1-F2}}0分钟。",
        "工作{{F1-F2}}.50分钟。",
        "数量{{F1}}%",
        "工作{{F1+F2}分钟。",
        "倒计时※",
        "工作{{F1-F2}}{{F1}}。",
    ],
)
def test_invalid_context_is_not_a_result(rows, text):
    with pytest.raises(ValueError):
        expand(rows, text)


def test_rounding_requires_evidence(rows):
    rows[1]["text"] = "每20分钟一段。"
    with pytest.raises(ValueError):
        expand(rows, "按{{ceildiv(F1,F5)}}段计费。")


def test_cross_day_excluded(rows):
    rows[1]["text"] = "工作有跨日。"
    with pytest.raises(ValueError):
        expand(rows, "工作{{minutes(F7,F8)}}分钟。")


def test_end_to_end_proof_does_not_cover_neighboring_claims(rows):
    answer = {
        "paragraphs": [
            para(
                "甲组实际工作{{F1-F2}}分钟，计费{{ceildiv(F1-F2,F5)}}段，费用为{{ceildiv(F1-F2,F5)*F6}}元。"
            ),
            para("乙组实际工作{{F3-F4}}分钟，其他费用798元。"),
        ],
        "missing": [],
    }
    result, trace = ask(rows, Mock(return_value=answer))
    assert result["paragraphs"] == [
        para("甲组实际工作53分钟，计费3段，费用为39元。", ("1", "0", "2"))
    ]
    assert result["missing"] and trace["execution"][0]["computed"] == 4
    assert all("text" not in s for s in result["sources"])
    assert "{{" in answer["paragraphs"][0]["text"]


def test_registered_values_and_proof_cannot_be_supplied_as_metadata(rows):
    rows[0]["fields"] = {"F21": {"amount": 20}}
    result, trace = ask(
        rows,
        Mock(return_value={"paragraphs": [para("工作{{F21}}分钟。")], "missing": []}),
    )
    assert not result["paragraphs"]
    assert trace["execution"][0]["rejected"] == 1


def test_fallback_when_markers_conflict_or_disabled(rows, monkeypatch):
    assert build(rows)
    assert not build([*rows, block(4, "[F1] 其余记录")])
    monkeypatch.delenv("ANSHE_QA_EXECUTION")
    assert not build(rows)


def test_malformed_table_cannot_supply_fields(rows):
    rows[0]["table_rows"][1][2] = "92"
    index, payload, _ = build(rows)
    assert "[F" not in payload["evidence"][0]["text"]
    assert all("0" not in field.sources for field in index.fields.values())


def test_measures_are_whole_cells_or_explicit_headers(rows):
    rows[:] = [
        table(0, ["班次", "存量", "申请量（把）"], ["早班", "3 把", "9"]),
        block(1, "第3把钥匙已贴标签，3把手不是库存数量。"),
    ]
    index, payload, _ = build(rows)
    assert "3 把[F1]" in payload["evidence"][0]["text"]
    assert [x.unit for x in index.fields.values()] == ["把", "把"]
    assert expand(rows, "缺口{{max(F2-F1,0)}}把。", ("0",))[0] == "缺口6把。"
    assert expand(rows, "余量{{max(F1-F2,0)}}把。", ("0",))[0] == "余量0把。"
    with pytest.raises(ValueError):
        expand(rows, "缺口{{F2-F1}}卷。", ("0",))


@pytest.mark.parametrize(
    "expr",
    [
        "F1-F1",
        "min(F1,F1)",
        "F1+min(F1,F2)",
        "F1-min(F1+F1,F2)",
        "F1-min(F1,F2)*F1",
        "min(F1,F2)-min(F1,F2)",
        "F1-(F1+max(F2,0))",
        "max(F1-F1,0)",
        "F1-min(F1,F2)*F3/F4",
        "F1+0",
        "0*F1",
        "max(F1,1)",
    ],
)
def test_guarded_difference_does_not_legalize_double_counting(rows, expr):
    with pytest.raises(ValueError):
        expand(rows, "实际工作{{" + expr + "}}分钟。")


def test_bounded_difference_and_citations(rows):
    assert expand(rows, "实际工作{{F1-min(F1,F2)}}分钟。")[0] == "实际工作53分钟。"
    result, ids = expand(rows, "实际工作{{min(F1,F3)-min(F1,F2)}}分钟。")
    assert result == "实际工作53分钟。"
    assert ids == {"0", "1"}


def test_companion_is_unambiguous_and_cannot_validate_a_new_claim(rows):
    from safety_report.qa_execution import companion_tables

    a = table(0, ["工单号", "退回"], ["AB1", "3"], ["AB2", "9"])
    b = table(
        1, ["工单号", "品种", "成本"], ["AB2", "红茶", "170"], ["AB1", "绿茶", "123"]
    )
    rows[:] = [a, b]
    known = {x["id"]: x for x in rows}
    assert companion_tables("绿茶退回3件", ["0"], known) == ["1"]
    assert not companion_tables("退回3件", ["0"], known)
    assert not companion_tables("绿茶退回3件", ["0", "1"], known)
    assert not companion_tables("绿茶退回3件", ["0"], {**known, "2": {**b, "id": "2"}})
    false = {"paragraphs": [para("绿茶退回123件。", ("0",))], "missing": []}
    answer, _ = ask(rows, Mock(return_value=false))
    assert not answer["paragraphs"]
    valid = {"paragraphs": [para("绿茶退回3件。", ("0",))], "missing": []}
    answer, _ = ask(rows, Mock(return_value=valid))
    assert answer["paragraphs"][0]["evidence_ids"] == ["0", "1"]


@pytest.mark.parametrize("code", ["AB1", "AB9", "4", ""])
def test_no_table_shortcut_on_partial_or_duplicate_key(rows, code):
    from safety_report.qa_execution import companion_tables

    a = table(0, ["单号", "结果"], ["AB1", "8"], ["AB2", "9"])
    b = table(1, ["单号", "品种"], ["AB1", "红茶"], [code, "绿茶"])
    assert not companion_tables("红茶结果", ["0"], {"0": a, "1": b})


@pytest.mark.parametrize(
    "text",
    [
        "甲组实际工作{{F3-F4}}分钟。",
        "实际工作{{F3-F4}}分钟。",
        "甲组工作{{F3}}分钟。",
    ],
)
def test_wrong_row_cannot_supply_work_time(rows, text):
    with pytest.raises(ValueError):
        expand(rows, text, ("0",))


def test_companion_only_binds_name_to_rows_in_the_formula(rows):
    rows[:] = [
        table(0, ["单号", "寄出数"], ["AB1", "9 枝"], ["AB2", "5 枝"], ["AB3", "8 枝"]),
        table(1, ["单号", "品种"], ["AB2", "月季"], ["AB1", "月季"], ["AB3", "琼花"]),
    ]
    index, *_ = build(rows)

    def operate(p):
        return index.expand(
            para(p, ("0",)), {r["id"]: r for r in rows}, "月季合计多少枝？"
        )

    operate("月季共{{F1+F2}}枝。")
    assert index.labels == [("1", "月季")]
    operate("琼花共{{F1+F2}}枝。")
    assert not index.labels
    operate("月季共{{F2+F3}}枝。")
    assert not index.labels


def test_source_columns_only_for_exact_quantity_question(rows):
    rows[:] = [table(0, ["序号", "总量", "用量"], ["AB1", "17 份", "9 份"])]
    index, *_ = build(rows)

    def render(text):
        p, values = index.expand(
            para(text, ("0",)), {"0": rows[0]}, "总量中，还剩多少份？"
        )
        return restore(p["text"], values)

    assert render("还剩{{F1-F2}}份。") == "还剩8份（按总量、用量计算）。"
    assert render("合规{{F1-F2}}份。") == "合规8份。"
    assert render("已批准{{F1-F2}}份。") == "已批准8份。"


def test_literal_hits_are_not_joins_and_aliases_stay_local(rows):
    from safety_report.qa_field_binding import lookup_paths
    from tools.qa_online_reader import _payload

    rows[:] = [
        table(0, ["批号", "组别", "计划"], ["P12", "甲组", "1"], ["P1", "甲组", "2"]),
        table(1, ["批号", "实收"], ["P1", "2"], ["P12", "1"]),
    ]
    _, message, _ = build(rows)
    assert message["reading_links"] == [
        ["组别=甲组", "E1第1行", "批号=P12 见E2第2行"],
        ["组别=甲组", "E1第2行", "批号=P1 见E2第1行"],
    ]
    _payload(message, [Q], ["记录.docx"], full_context=True)
    assert lookup_paths("P12", message["evidence"]) == [
        ["批号=P12", "E1第1行", "批号=P12 见E2第2行"],
        ["批号=P12", "E2第2行", "批号=P12 见E1第1行"],
    ]
    message["reading_links"][0][1] = "E1第3行"
    with pytest.raises(ValueError):
        _payload(message, [Q], ["记录.docx"], full_context=True)
    rows[1] = table(1, ["批号", "实收"], ["P1", "2"], ["P1", "1"])
    assert build(rows)[1]["reading_links"] == [
        ["组别=甲组", "E1第1行"],
        ["组别=甲组", "E1第2行"],
    ]


def test_private_adapter_keeps_aliases_and_review_local(rows, monkeypatch):
    from safety_report import provider
    from safety_report.enterprise_server import local_completion

    calls = []
    draft = {
        "paragraphs": [
            para(
                "甲组实际工作{{F1-F2}}分钟，共{{ceildiv(F1-F2,F5)*F6}}元。",
                ("E1", "E2", "E3"),
            )
        ],
        "missing": [],
    }

    def send(cfg, route, body, **kwargs):
        assert cfg["base_url"].startswith("http://127.0.0.1:11434")
        assert not cfg["api_key"] and kwargs["trust_environment"] is False
        assert route == "/chat/completions"
        data = json.loads(body["messages"][1]["content"])
        assert data["evidence"][0]["id"] == "E1"
        assert "71[F1]" in data["evidence"][0]["text"]
        if not calls:
            assert "review" not in data
        else:
            assert data["review"]["draft"] == draft
            assert data["review"]["checks"] == [{"ok": True, "values": ["53", "39"]}]
        calls.append(data)
        return {"choices": [{"message": {"content": json.dumps(draft)}}]}

    monkeypatch.setattr(provider, "request_json", send)
    answer, trace = ask(rows, local_completion("http://127.0.0.1:11434/v1", "test"))
    assert len(calls) == 2 and trace["repair"] == "accepted"
    assert answer["paragraphs"] == [
        para("甲组实际工作53分钟，共39元。", ("0", "1", "2"))
    ]
    assert "review" not in answer and "execution" not in answer


def test_opt_out_leaves_simple_private_reading_unchanged(rows, monkeypatch):
    monkeypatch.delenv("ANSHE_QA_EXECUTION")
    original = {"paragraphs": [para("甲组工作分钟为71分钟。", ("0",))], "missing": []}

    def read(system, payload, config, **kwargs):
        assert "review" not in payload
        assert "[F1]" not in payload["evidence"][0]["text"]
        assert "ceildiv(" not in system
        return deepcopy(original)

    result, trace = ask(rows, read)
    assert "execution" not in trace
    assert result["paragraphs"] == original["paragraphs"]


def test_review_is_bounded_and_exposes_only_derived_numbers(rows):
    def reader(system, payload, config, **kwargs):
        if config["qa_repair"]:
            assert payload["review"]["checks"] == [{"ok": True, "values": ["53"]}]
            assert payload["review"]["draft"]["paragraphs"][0]["evidence_ids"] == [
                "E1",
                "E2",
            ]
            assert "review" in system
            return {
                "paragraphs": [
                    para(
                        "实际工作{{F1-F2}}分钟，共{{ceildiv(F1-F2,F5)*F6}}元。",
                        ("0", "1", "2"),
                    )
                ],
                "missing": [],
            }
        assert "review" not in payload
        return {
            "paragraphs": [para("实际工作{{F1-F2}}分钟。", ("0", "1"))],
            "missing": [],
        }

    answer, trace = ask(rows, reader)
    assert answer["paragraphs"][0]["text"] == "实际工作53分钟，共39元。"
    assert trace["retry"] == "review" and trace["repair"] == "accepted"
    assert len(trace["execution"]) == 2


def test_review_rejects_bad_replacement(rows):
    reader = Mock(
        side_effect=[
            {
                "paragraphs": [para("实际工作{{F1-F2}}分钟。", ("0", "1"))],
                "missing": [],
            },
            {
                "paragraphs": [para("实际工作{{F100-F2}}分钟。", ("0", "1"))],
                "missing": [],
            },
        ]
    )
    answer, trace = ask(rows, reader)
    assert answer["paragraphs"][0]["text"] == "实际工作53分钟。"
    assert trace["retry"] == "review" and "repair" not in trace


def test_review_cannot_bind_a_direct_value_to_a_different_source(rows):
    with pytest.raises(ValueError):
        expand(rows, "实际工作{{F1}}分钟。", ("2",))
    for sign in "−－﹣＋":
        with pytest.raises(ValueError):
            expand(rows, sign + "{{F1-F2}}分钟。")


def test_draft_must_be_previous_response_and_typed_numbers_only(rows):
    from safety_report.qa_execution_review import check_review, draft

    question = {"paragraphs": [para("工作{{F1-F2}}分钟。")], "missing": []}
    previous = draft(question, rows)
    assert previous["paragraphs"][0]["evidence_ids"] == ["E2"]
    valid = {"draft": previous, "checks": [{"ok": True, "values": ["53"]}]}
    check_review(valid, previous)
    for item in [
        {**valid, "extra": "no"},
        {**valid, "draft": question},
        {**valid, "checks": []},
        {**valid, "checks": [{"ok": True, "values": ["other"]}]},
    ]:
        with pytest.raises(ValueError):
            check_review(item, previous)
