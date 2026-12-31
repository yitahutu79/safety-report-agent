import csv
import hashlib
import json

import pytest

from tools.compare_open_rag import ENGINES, evaluate, export, select


def _save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _make(root, stage, group, score, *, review=False):
    name = "review" if review else f"{stage}-{group.lower()}"
    run = root / name
    run.mkdir()
    grades = root / (name + "-grades")
    grades.mkdir()
    q = {"id": stage, "question": "=1+" + stage}
    _save(
        run / "plan.json",
        {
            "stage_retrieval": True,
            "structured_review": review,
            "engine": ENGINES[group],
            "rerank_enabled": group != "A",
            "model": "local",
            "questions": [q],
            "code_sha256": {"engine.py": group},
            "documents": [{"file": "测试.docx", "sha256": stage}],
        },
    )
    case = run / "case-0001.json"
    _save(
        case,
        {
            **q,
            "mode": "hybrid",
            "retrieval_trace": {
                "engine": ENGINES[group],
                "docling_records": int(group == "C"),
            },
            "seconds": 4,
            "retrieval_seconds": 1.5,
            "answer": {"paragraphs": [{"text": "实际正文"}], "sources": []},
        },
    )
    digest = hashlib.sha256(case.read_bytes()).hexdigest()
    _save(run / "hashes.json", {case.name: digest})
    _save(
        grades / "grades.json",
        [
            {
                **q,
                "type": "可答",
                "kind": "短题",
                "expected": ["事实"],
                "gold_citations": ["测试.docx body[1]"],
                "reason": "复核",
                "score": score,
                "sha256": digest,
                "text": ["不用评分文件中的答案"],
            }
        ],
    )


@pytest.fixture
def runs(tmp_path):
    for g, score in zip("ABC", [2, 0, 1]):
        _make(tmp_path, "dev", g, score)
    _make(tmp_path, "blind", "A", 1)
    _make(tmp_path, "blind", "B", 2)
    return tmp_path


def test_original_wins_choose_simpler_challenger_and_export(runs):
    result, rows = evaluate(runs)
    assert result["selected"] == "B" and result["best_development"] == "A"
    assert result["blind"]["B"]["gained"] == ["blind"]
    assert result["development"]["B"]["lost"] == ["dev"]
    assert result["blind"]["A"]["locations"]["presented_targets"] == 0
    out = runs / "report"
    export(out, result, rows)
    with (out / "逐题对照.csv").open(encoding="utf-8-sig") as stream:
        data = list(csv.DictReader(stream))
    assert len(data) == 5 and data[0]["问题"].startswith("'=")
    assert data[0]["原答"] == "实际正文"
    assert "实际正文" in (out / "开源RAG对照报告.html").read_text()
    with pytest.raises(FileExistsError):
        export(out, result, rows)


def test_selection_order():
    def counts(a, b):
        return {"可答": {"correct": a}, "缺证": {"correct": b}}

    assert select({"B": counts(1, 3), "C": counts(2, 0)}) == "C"
    assert select({"B": counts(1, 2), "C": counts(1, 3)}) == "C"
    assert select({"B": counts(1, 2), "C": counts(1, 2)}) == "B"


@pytest.mark.parametrize(
    "filename,key",
    [
        ("dev-c/plan.json", "documents"),
        ("blind-b/plan.json", "code_sha256"),
        ("dev-b/plan.json", "engine"),
        ("blind-a/plan.json", "model"),
        ("dev-c-grades/grades.json", "gold_citations"),
        ("blind-b-grades/grades.json", "expected"),
        ("blind-b/case-0001.json", "answer"),
    ],
)
def test_mismatches_rejected(runs, filename, key):
    file = runs / filename
    data = json.loads(file.read_text())
    row = data[0] if isinstance(data, list) else data
    row[key] = ["changed"]
    _save(file, data)
    with pytest.raises(ValueError):
        evaluate(runs)


def test_review_kept_out_of_blind_score_and_requires_same_rubric(tmp_path):
    for g, score in zip("ABC", [0, 1, 2]):
        _make(tmp_path, "dev", g, score)
    _make(tmp_path, "blind", "A", 1)
    _make(tmp_path, "blind", "C", 2)
    _make(tmp_path, "blind", "C", 0, review=True)
    result, rows = evaluate(tmp_path, review=True)
    assert result["regression"]["lost"] == ["blind"]
    assert result["blind"]["C"]["全部"]["correct"] == 1
    assert set(result["blind"]) == {"A", "C"}
    out = tmp_path / "after"
    export(out, result, rows)
    assert "修复回归" in (out / "开源RAG对照报告.html").read_text()
    assert "修后回归" in (out / "逐题对照.csv").read_text()
    grades = tmp_path / "review-grades/grades.json"
    rubric = json.loads(grades.read_text())
    rubric[0]["type"] = "缺证"
    _save(grades, rubric)
    with pytest.raises(ValueError, match="回归评分标准"):
        evaluate(tmp_path, review=True)
    path = tmp_path / "review/plan.json"
    _save(path, dict(json.loads(path.read_text()), engine="bge"))
    with pytest.raises(ValueError, match="回归配置"):
        evaluate(tmp_path, review=True)
