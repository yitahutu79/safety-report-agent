"""Only synthetic, isolated run directories enter these checks."""

import csv
import hashlib
import json
import sys

import pytest

from tools import qa_evidence_audit as tool


def _sample(tmp_path, *entries):
    path = tmp_path / "sample"
    path.mkdir()
    dest = tmp_path / "sample-grades"
    dest.mkdir()
    checks = {}
    questions = []
    grades = []
    for n, (case, grade) in enumerate(entries, 1):
        q = {"id": f"T{n}", "question": f"虚构练习题 {n}"}
        questions.append(q)
        raw = json.dumps({"answer": {}, **case, **q}).encode()
        name = f"case-{n:04d}.json"
        (path / name).write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        checks[name] = digest
        grades.append({**q, "sha256": digest, "type": "可答", "score": 0, **grade})
    (path / "hashes.json").write_text(json.dumps(checks))
    (path / "plan.json").write_text(json.dumps({"questions": questions}))
    (dest / "grades.json").write_text(json.dumps(grades))
    return path


def _entry(text, locator="body[4]", source="设备 A.docx"):
    return {"source": source, "locator": locator, "text": text}


def test_same_table_different_rows_and_repair(tmp_path):
    first = _entry("设备甲 | 3台", "body[4]/tr[1]")
    second = _entry("设备 乙 | 2\n台", "body[4]/tr[2]")
    grade = {
        "gold_citations": ["设备 A.docx body[4]/tr[1]", "设备 A.docx body[4]/tr[2]"],
        "gold_quotes": ["甲|3台", "乙|2台"],
    }
    case = {
        "hits": [_entry("设备甲 | 3台\n设备乙 | 2台")],
        "presented": [first],
        "attempts": [{"presented": [first]}, {"presented": [second]}],
        "answer": {"sources": [{"source": "设备 A.docx", "locator": "body[4]/tr[1]"}]},
    }
    s, rows = tool.audit(_sample(tmp_path, (case, grade)))
    assert len(rows) == s["targets"] == 2
    assert s["hits"] == {
        "targets": 2,
        "quote_targets": 2,
        "quote": 2,
        "block_quote": 2,
        "block": 2,
        "exact": 0,
    }
    assert s["first"]["quote"] == 1 and s["any"]["quote"] == 2
    assert s["retrieved_but_not_first"] == 1
    assert s["cited"] == {"targets": 2, "block": 2, "exact": 1}
    assert rows[0]["first_exact"] and rows[1]["first_block"]
    assert not rows[1]["first_exact"] and not rows[1]["first_quote"]


def test_no_join_across_files_records_or_attempts(tmp_path):
    left = _entry("左")
    right = _entry("右")
    other = _entry("左右", source="设备 B.docx")
    moved = _entry("左右", "body[9]")
    grade = {"gold_citations": ["设备 A.docx body[4]"], "gold_quotes": ["左右"]}
    case = {
        "hits": [left, right, other, moved],
        "attempts": [{"presented": [left, other]}, {"presented": [right]}],
        "answer": {"sources": [other]},
    }
    _, (row,) = tool.audit(_sample(tmp_path, (case, grade)))
    assert row["hits_quote"] and row["hits_exact"] and not row["hits_block_quote"]
    assert not row["first_quote"] and not row["any_quote"] and not row["cited_block"]


def test_no_call_error_and_legacy_without_quoted_text(tmp_path):
    grade = {"gold_citations": ["设备 A.docx body[4]"], "gold_quotes": ["设备"]}
    direct = {"hits": [_entry("设备")], "answer": {"sources": [_entry("设备")]}}
    failed = {"answer": {"error": "before-call"}}
    sent = {"presented": [_entry("设备")], "answer": {"error": "after-call"}}
    path = _sample(
        tmp_path,
        (direct, grade),
        (failed, grade),
        (sent, grade),
        (direct, {"gold_citations": grade["gold_citations"]}),
        (direct, {}),
        (direct, {"type": "缺证"}),
    )
    s, rows = tool.audit(path)
    assert s["routes"] == {"程序直答": 3, "模型调用": 1, "调用前异常": 1}
    assert s["answerable"] == 5 and s["unannotated_questions"] == 1
    assert s["hits"]["targets"] == 4 and s["hits"]["quote_targets"] == 3
    assert s["first"]["targets"] == 1 and s["any"]["quote_targets"] == 1
    assert "first_quote" not in rows[0] and "hits_quote" not in rows[-1]
    assert rows[1]["route"] == "调用前异常" and rows[2]["first_quote"]
    assert s["retrieved_but_not_first"] == 0


@pytest.mark.parametrize("wrong", ["sheet2.xml:row[1]", "sheet1.xml:row[2]"])
def test_workbook_scope_keeps_full_sheet_and_row(tmp_path, wrong):
    loc = "xl/worksheets/sheet1.xml:row[1]"
    grade = {"gold_citations": ["设备 A.xlsx " + loc], "gold_quotes": ["测试甲"]}
    case = {"hits": [_entry("测试甲", "xl/worksheets/" + wrong, "设备 A.xlsx")]}
    _, (row,) = tool.audit(_sample(tmp_path, (case, grade)))
    assert row["hits_quote"] and not row["hits_block"] and not row["hits_block_quote"]


@pytest.mark.parametrize("quotes", [[""], [" "], ["一", "二"], [], [None], "单独文本"])
def test_malformed_quotes_rejected(tmp_path, quotes):
    grade = {"gold_citations": ["文件 A.pdf page[4]"], "gold_quotes": quotes}
    with pytest.raises(ValueError):
        tool.audit(_sample(tmp_path, ({}, grade)))


def test_conflicting_attempts_and_changed_hash_rejected(tmp_path):
    path = _sample(
        tmp_path,
        (
            {"presented": [_entry("一")], "attempts": [{"presented": [_entry("二")]}]},
            {},
        ),
    )
    with pytest.raises(ValueError, match="冲突"):
        tool.audit(path)
    (path / "case-0001.json").write_text("{}")
    with pytest.raises(ValueError, match="指纹"):
        tool.audit(path)


def test_cli_summary_private_and_csv_safe(tmp_path, monkeypatch, capsys):
    sensitive = "\t@虚构内部记录"
    grade = {"gold_citations": ["=估算 A.pdf page[4]"], "gold_quotes": [sensitive]}
    path = _sample(tmp_path, ({}, grade))
    out = tmp_path / "local.csv"
    monkeypatch.setattr(sys, "argv", ["audit", str(path), "--csv", str(out)])
    tool.main()
    body = capsys.readouterr().out
    assert "虚构内部记录" not in body and "估算" not in body
    assert json.loads(body)["targets"] == 1 and not out.stat().st_mode & 0o077
    with out.open(encoding="utf-8-sig", newline="") as f:
        row = next(csv.DictReader(f))
    assert row["文件"] == "'=估算 A.pdf" and row["标注原文"] == "'" + sensitive
    assert row["首次送模同文件原文"] == "" and row["检索同文件原文"] == "0"
    original = out.read_bytes()
    with pytest.raises(FileExistsError):
        tool.main()
    assert out.read_bytes() == original
