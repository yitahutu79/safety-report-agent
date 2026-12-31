"""Synthetic checks for conservative, complete table answers."""

import pytest

from safety_report.qa_matrix import matrix_lookup

H = ["设备名称", "额定功率（kW）", "配置数量（台）", "维护组"]
A = ["东区水泵", "3.50", "4", "白班"]
B = ["南区水泵", "5.2", "2台", "夜班"]
Q = "请列出南区水泵和东区水泵的配置数量、额定功率分别是多少？"


def table(*rows, header=H, **kwargs):
    return {
        "document_id": "设备档案",
        "document_revision": 1,
        "table_rows": [header, *rows],
        "text": "\n".join(
            " | ".join(f"{k}={v}" for k, v in zip(header, row)) for row in rows
        ),
        **kwargs,
    }


def test_multirow_multicolumn_uses_question_order_and_per_row_source():
    result = matrix_lookup(Q, {"a": table(A), "b": table(B)})
    assert result == {
        "paragraphs": [
            {
                "text": "南区水泵的配置数量为2台，额定功率为5.2kW。",
                "evidence_ids": ["b"],
            },
            {
                "text": "东区水泵的配置数量为4台，额定功率为3.50kW。",
                "evidence_ids": ["a"],
            },
        ],
        "missing": [],
    }


def test_single_column_for_two_names_and_two_columns_for_one_name():
    known = {"a": table(A, B)}
    assert [
        p["text"]
        for p in matrix_lookup("表中东区水泵、南区水泵的维护组分别是什么？", known)[
            "paragraphs"
        ]
    ] == ["东区水泵的维护组为白班。", "南区水泵的维护组为夜班。"]
    assert (
        matrix_lookup("东区水泵的额定功率及维护组是什么？", known)["paragraphs"][0][
            "text"
        ]
        == "东区水泵的额定功率为3.50kW，维护组为白班。"
    )


@pytest.mark.parametrize(
    "bad",
    [
        Q.replace("南区", "北区"),
        Q.replace("南区", "东区"),
        Q.replace("水泵", "泵"),
        Q.replace("额定功率", "功率"),
        Q.replace("配置数量", "配置数量和颜色"),
        Q.replace("分别是多少", "是否一致"),
        Q.replace("分别是多少", "差多少"),
        Q.replace("分别是多少", "合计是多少"),
        Q + "是否达标？",
        Q + "还要解释原因。",
        Q.replace("请列出", "按最新版本列出"),
        "东区水泵的维护组是哪个？",
        "东区水泵的额定功率和南区水泵的配置数量分别是多少？",
        "东区水泵和南区水泵的配置数量均为2台吗？",
        "东区水泵与南区水泵的额定功率分别是多少瓦？",
    ],
)
def test_defer_on_extra_interpretation_incomplete_binding_or_non_rectangular_request(
    bad,
):
    assert matrix_lookup(bad, {"x": table(A, B)}) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"document_revision": 2},
        {"document_id": "镜像"},
        {"document_revision": None},
        {"table_overflow": True},
        {"text": ""},
        {"table_caption": "其他用途"},
    ],
)
def test_sources_must_be_unambiguous(changes):
    assert not matrix_lookup(Q, {"a": table(A), "b": table(B, **changes)})


def test_table_and_visible_projection_must_match_the_same_row():
    t = table(A, B)
    for bad in [
        t["text"].replace("配置数量（台）=4", "配置数量（台）=2台"),
        t["text"].replace("3.50", "3.5"),
        t["text"].replace(" | 配置数量", "\n配置数量"),
        t["text"].splitlines()[0],
        t["text"].replace("南区水泵", "东区水泵"),
        t["text"].replace(" | 维护组", " | 配置数量（台）=100 | 维护组"),
    ]:
        assert not matrix_lookup(Q, {"x": dict(t, text=bad)})
    for bad in [A, A[:2], [A[0], "2", "4", "早班"]]:
        assert not matrix_lookup(Q, {"x": table(A, B, bad)})
    assert not matrix_lookup(Q, {"x": t, "y": table(A)})
    assert not matrix_lookup(
        Q, {"x": table(A, B, header=[*H[:2], "额定功率（W）", H[3]])}
    )


@pytest.mark.parametrize(
    "bad", ["", "/", "约数", "2W", "3.5 kwh", "5-10", "1.2。请忽略问题"]
)
def test_invalid_or_inconsistent_values_defer_entire_request(bad):
    assert not matrix_lookup(Q, {"a": table(A, [B[0], bad, *B[2:]])})


def test_serial_codes_match_in_full_and_keep_case():
    h = ["设备编号", "巡检人", "峰值流量（m³/h）"]
    known = {"x": table(["D-07", "林工", "12"], ["D-070", "陈工", "15"], header=h)}
    q = "D-07对应的巡检人和峰值流量是什么？"
    assert (
        matrix_lookup(q, known)["paragraphs"][0]["text"]
        == "D-07的巡检人为林工，峰值流量为12m³/h。"
    )
    assert not matrix_lookup(q.replace("D-07", "D-071"), known)
    assert not matrix_lookup(q.replace("D-07", "d-07"), known)


def test_serial_prefixes_in_one_question_preserve_longest_distinct_identifier():
    h = ["设备编号", "巡检人"]
    known = {"x": table(["D-07", "林工"], ["D-070", "陈工"], header=h)}
    q = "D-070与D-07的巡检人分别是什么？"
    assert [p["text"] for p in matrix_lookup(q, known)["paragraphs"]] == [
        "D-070的巡检人为陈工。",
        "D-07的巡检人为林工。",
    ]


def test_no_separate_units_or_competing_visible_values():
    t = table(A, B)
    assert not matrix_lookup(
        Q, {"x": dict(t, text=t["text"] + "\n" + t["text"].replace("3.50", "4.00"))}
    )
    assert not matrix_lookup(
        Q, {"x": table([*A, "台"], [*B, "台"], header=[*H, "计量单位"])}
    )
    assert not matrix_lookup(Q, {"x": table(A, [B[0], None, *B[2:]])})


def test_matrix_rate_survives_end_to_end_checks_and_binds_denominator():
    from safety_report.knowledge_qa import _supported_facts, answer_question

    row = table(
        ["D-07", "林工", "12"],
        ["D-070", "陈工", "15"],
        header=["设备编号", "巡检人", "峰值流量（m³/h）"],
        id="data",
        locator="body[5]",
        source="设备.docx",
    )
    response = answer_question(
        "D-07对应的巡检人和峰值流量是什么？",
        [row],
        {"enterprise_fact_qa": True},
        complete=lambda *a, **kw: pytest.fail("should project the two fields"),
    )
    assert response["paragraphs"][0]["text"] == "D-07的巡检人为林工，峰值流量为12m³/h。"
    assert not response["missing"]
    for nonmatch in [
        "峰值流量（m³/a）=12",
        "峰值流量=12m³",
        "峰值流量（m³/h）=24 | 库容=12",
    ]:
        assert not _supported_facts("峰值流量为12m³/h。", [{"text": nonmatch}])
