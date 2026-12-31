"""Lookup by whole cells in two separately authorized, dated ledgers."""

from copy import deepcopy

import pytest

from safety_report.qa_links import linked_rows
from safety_report.qa_packing import compact_evidence

Q = "零件号 QD-207 关联的工单是哪一张，谁是责任人？"


@pytest.fixture
def batch():
    def item(doc, n, rows=None):
        h = {
            "id": f"{doc}:{n}",
            "library": "internal",
            "corpus": "project",
            "document_id": doc,
            "document_revision": 1,
            "source": doc + ".docx",
            "sha256": doc,
            "locator": f"body[{n}]",
            "kind": "paragraph",
            "text": "深溪零件厂  仓储部  2026年5月6日",
        }
        if rows:
            h.update(
                kind="table",
                table_rows=rows,
                text="\n".join(" | ".join(r) for r in rows),
            )
        return h

    a = item(
        "部件记录",
        5,
        [["零件编号", "关联工单号"], ["QD-207", "WP-0001"], ["QD-270", "WP-0009"]],
    )
    b = item(
        "维修登记", 2, [["工单号", "责任人"], ["WP-0009", "郭某"], ["WP-0001", "周某"]]
    )
    return [item("部件记录", 1), item("维修登记", 1), a, b]


def test_linked_key_and_compact_evidence(batch):
    original = deepcopy(batch)
    trace = {}
    hits = linked_rows(Q, batch, [batch[2]], 8, trace)
    assert trace["linked_table"]
    assert batch == original and len(hits) == 2
    assert hits[1]["qa_link_code"] == "wp-0001"
    compact = compact_evidence(Q, hits)
    assert len(compact) == 2
    assert "周某" in compact[-1]["text"]
    assert "郭某" not in compact[-1]["text"]
    assert "WP-0001" in compact[0]["text"]


@pytest.mark.parametrize(
    "case",
    [
        "header",
        "owner",
        "date",
        "missing",
        "revision",
        "id",
        "type",
        "dup",
        "restricted",
        "scope",
        "wrongkey",
        "wrongaction",
        "multi",
        "limit",
        "tie",
        "version",
        "project",
    ],
)
def test_do_not_link_on_partial_keys_or_ambiguous_scope(batch, case):
    q = Q
    _a, b, x, y = batch
    limit = 8
    if case == "header":
        b["text"] = "维修单位和时间未知"
    if case == "owner":
        b["text"] = b["text"].replace("深溪", "高山")
    if case == "date":
        b["text"] = b["text"].replace("5月", "8月")
    if case == "missing":
        batch.remove(b)
    if case == "revision":
        b["document_revision"] = 3
    if case == "id":
        y["table_rows"][2][0] = "WP-001"
    if case == "type":
        y["table_rows"][0][0] = "合同号"
    if case == "dup":
        y["table_rows"].append(["WP-0001", "孙某"])
    if case == "restricted":
        y["library"] = "public"
    if case == "scope":
        q += "只看部件清单。"
    if case == "wrongkey":
        q = q.replace("QD-207", "QD-20")
    if case == "wrongaction":
        q = q.replace("责任人", "审核员")
    if case == "multi":
        q += "以及 QD-270。"
    if case == "limit":
        limit = 1
    if case == "tie":
        batch.append(dict(y, id="d", locator="body[3]"))
    if case == "version":
        batch.append(dict(y, document_revision=2))
    if case == "project":
        y["corpus"] = "approved_knowledge"
    assert linked_rows(q, batch, [x], limit, {}) == [x]


@pytest.fixture
def attendance(batch):
    _, note, _, table = batch
    note.update(text="补课人员均为当日缺席者，每人只计一次。")
    table.update(
        qa_link_code="px-013",
        qa_count_note=note["id"],
        table_rows=[
            ["场次", "应到人数", "当日实到", "补课人数"],
            ["PX-013", "20", "16", "4"],
        ],
        text="场次=PX-013 | 应到人数=20 | 当日实到=16 | 补课人数=4",
    )
    known = {x["id"]: x for x in [table, note]}

    def fact(text):
        return {"text": text, "evidence_ids": [table["id"]]}

    prior = [fact("PX-013 应到人数为20。"), fact("PX-013 当日实到为16。")]
    return (
        "补课后共多少人？",
        prior,
        fact("PX-013 补课人数为4，合计20，人数已齐。"),
        known,
    )


def test_combined_attendance_requires_unique_persons_and_exact_counts(attendance):
    from safety_report.qa_links import attendance_support

    q, facts, p, known = attendance
    note_id = list(known)[1]
    assert attendance_support(*attendance) == (True, note_id)
    assert attendance_support(q, [], facts[0], known) == (True, None)
    assert attendance_support(
        q, [], dict(facts[0], text="PX-013 应到人数为16。"), known
    ) == (False, None)
    for old, new in [("4，", "3，"), ("20", "21"), ("已齐", "未齐")]:
        assert (
            attendance_support(
                q, facts, dict(p, text=p["text"].replace(old, new)), known
            )[0]
            is False
        )


@pytest.mark.parametrize(
    "reason",
    [
        "missing",
        "duplicate",
        "mixed",
        "not_verified",
        "source",
        "id",
        "partial",
        "different_code",
        "more_than_total",
    ],
)
def test_unsupported_attendance_never_approved(attendance, reason):
    from safety_report.qa_links import attendance_support

    _, facts, p, known = attendance
    table, note = known.values()
    if reason == "missing":
        known.pop(note["id"])
    if reason == "duplicate":
        note["text"] = "人员可能重复。"
    if reason == "mixed":
        note["document_revision"] = 5
    if reason == "not_verified":
        facts.pop()
    if reason == "source":
        table["library"] = "public"
    if reason == "id":
        p["evidence_ids"] = [note["id"]]
    if reason == "partial":
        table["text"] = table["text"][:-1]
    if reason == "different_code":
        p["text"] = p["text"].replace("PX-013", "PX-031")
    if reason == "more_than_total":
        table["table_rows"][1][2] = "18"
        table["text"] = table["text"].replace("16", "18")
    assert attendance_support(*attendance) == (None, None)
