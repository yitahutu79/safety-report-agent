import hashlib
import json

import pytest

from tools.compare_blind_qa import compare, location_coverage


def _save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def _run(path, scores=(2, 0, 1), model="local"):
    path.mkdir()
    grades_dir = path.with_name(path.name + "-grades")
    grades_dir.mkdir()
    grades = []
    digests = {}
    plan = {
        "questions": [],
        "documents": ["d"],
        "model": model,
        "rerank_enabled": False,
    }
    for i, score in enumerate(scores, 1):
        q = {"id": str(i), "question": f"question {i}"}
        plan["questions"].append(q)
        case = path / f"case-{i:04d}.json"
        _save(
            case,
            dict(**q, answer={"error": "timeout"} if i == 3 and score == 0 else {}),
        )
        digest = hashlib.sha256(case.read_bytes()).hexdigest()
        digests[case.name] = digest
        grades.append(
            dict(
                **q,
                score=score,
                type="缺证" if i == 3 else "可答",
                kind="test",
                expected=["a"],
                sha256=digest,
            )
        )
    _save(path / "plan.json", plan)
    _save(path / "hashes.json", digests)
    _save(grades_dir / "grades.json", grades)
    return path


def test_score_full_only_and_preserve_failures(tmp_path):
    current = _run(tmp_path / "new", (1, 2, 0))
    old = _run(tmp_path / "old")
    result = compare(current, old)
    assert result["可答"] == {
        "total": 2,
        "correct": 1,
        "previous_correct": 1,
        "gained": ["2"],
        "lost": ["1"],
        "partial": 1,
        "errors": 0,
    }
    assert result["缺证"]["errors"] == 1
    assert compare(current)["全部"] == {
        "total": 3,
        "correct": 1,
        "errors": 1,
        "partial": 1,
    }


@pytest.mark.parametrize("change", ["case", "missing", "score", "key", "model", "type"])
def test_refuse_noncomparable_pairs(tmp_path, change):
    current = _run(tmp_path / "new")
    old = _run(tmp_path / "old", model="other" if change == "model" else "local")
    file = tmp_path / "new-grades/grades.json"
    rows = json.loads(file.read_text())
    if change == "case":
        _save(current / "case-0001.json", {})
    elif change == "missing":
        rows.pop()
    elif change == "key":
        rows[1]["expected"] = ["b"]
    elif change == "score":
        rows[2]["score"] = True
    elif change == "type":
        rows[2]["type"] = "可答"
    _save(file, rows)
    with pytest.raises(ValueError):
        compare(current, old)


def test_location_coverage_keeps_source_identity_and_skips_direct_reader():
    grade = {
        "type": "可答",
        "gold_citations": [
            "a 1.pdf page[7]",
            "b.docx body[12]/tr[1]",
            "b.docx body[12]/tr[2]",
        ],
    }
    wrong = {"source": "a 2.pdf", "locator": "page[7]"}
    first = {"source": "a 1.pdf", "locator": "page[7]"}
    second = {"source": "b.docx", "locator": "body[12]"}
    case = {"hits": [first, second], "answer": {"sources": [wrong]}}
    assert location_coverage(grade, case) == {
        "targets": 2,
        "retrieved": 2,
        "presented": None,
        "cited": 0,
    }
    case["presented"] = [first]
    assert location_coverage(grade, case)["presented"] == 1
    assert location_coverage({**grade, "type": "缺证"}, case) is None
    assert location_coverage({**grade, "gold_citations": ["unparsed"]}, case) is None


def test_reference_location_preserves_sheet_and_row():
    grade = {
        "type": "可答",
        "gold_citations": ["工厂 A.xlsx xl/worksheets/sheet2.xml:row[9]"],
    }
    case = {
        "hits": [
            {"source": "工厂 A.xlsx", "locator": "xl/worksheets/sheet1.xml:row[9]"}
        ],
        "presented": [
            {"source": "工厂 A.xlsx", "locator": "xl/worksheets/sheet2.xml:row[8]"}
        ],
        "answer": {
            "sources": [
                {"source": "工厂 A.xlsx", "locator": "xl/worksheets/sheet2.xml:row[9]"}
            ]
        },
    }
    assert location_coverage(grade, case) == {
        "targets": 1,
        "retrieved": 0,
        "presented": 0,
        "cited": 1,
    }
