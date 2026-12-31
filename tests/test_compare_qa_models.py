import csv
import hashlib
import json
import sys
from copy import deepcopy

import pytest

from tools import compare_qa_models as paired


def _case(doc="one"):
    hits = [
        {
            "id": f"{doc}:1:{idx}",
            "source": "测试表",
            "text": f"数量{idx}",
            "locator": f"row[{idx}]",
        }
        for idx in (1, 2)
    ]
    return {
        "hits": hits,
        "attempts": [
            {"repair": False, "system_sha256": "sample", "presented": deepcopy(hits)}
        ],
        "answer": {"paragraphs": [{"text": "模拟回答"}]},
        "seconds": 4.5,
        "retrieval_seconds": 1.0,
    }


@pytest.mark.parametrize(
    "key", ["text", "index", "doc", "order", "system", "empty", "repair", "hit"]
)
def test_reader_must_receive_identical_input(key):
    case = _case("other")
    first = case["attempts"][0]
    item = first["presented"][0]
    if key == "text":
        item["text"] = "changed"
    if key == "index":
        item["id"] = "other:2:1"
    if key == "doc":
        item["source"] = "别的资料"
    if key == "order":
        first["presented"].reverse()
    if key == "system":
        first["system_sha256"] = "changed"
    if key == "empty":
        case["attempts"].clear()
    if key == "repair":
        first["repair"] = True
    if key == "hit":
        case["hits"].pop()
    with pytest.raises(ValueError):
        paired.check_inputs(_case(), case)


def test_skip_index_time_keep_errors_and_partial_and_audit_rubric(
    tmp_path, monkeypatch
):
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "hashes.json").write_bytes(b"hashes")
    other = tmp_path / "candidate"
    plans = {
        ref: {"model": "small"},
        other: {
            "model": "bigger",
            "reference_model": "small",
            "fixed_evidence": True,
            "reference_hashes_sha256": hashlib.sha256(b"hashes").hexdigest(),
        },
    }
    records = {ref: {}, other: {}}
    for i, (a, b) in enumerate(((2, 1), (1, 2), (0, 0)), 1):
        uid = str(i)
        grade = {
            "id": uid,
            "question": "题目",
            "kind": "示例",
            "type": "可答" if i != 3 else "缺证",
            "expected": ["结果"],
            "gold_citations": [],
            "reason": "示例",
        }
        case = _case("two")
        case["retrieval_seconds"] = 0
        if i == 3:
            case["answer"] = {"error": "TimeoutError"}
            case["attempts"][0]["error"] = "TimeoutError"
        records[ref][uid] = (dict(grade, score=a), _case())
        records[other][uid] = (dict(grade, score=b), case)
    monkeypatch.setattr(
        paired, "audited_run", lambda path: (plans[path], records[path])
    )
    result, rows = paired.compare(ref, other)
    assert result["gained"] == ["2"] and result["lost"] == ["1"]
    assert result["candidate"]["全部"] == {
        "total": 3,
        "correct": 1,
        "partial": 1,
        "errors": 1,
    }
    assert result["candidate"]["call_errors"] == 1
    assert result["reference"]["median_reader_seconds"] == 3.5
    paired.export(tmp_path / "out", result, rows)
    with (tmp_path / "out" / "逐题对照.csv").open(encoding="utf-8-sig") as f:
        assert len(list(csv.DictReader(f))) == 6
    records[other]["3"][0]["type"] = "其他"
    with pytest.raises(ValueError, match="口径"):
        paired.compare(ref, other)
    plans[other]["reference_hashes_sha256"] = "no"
    with pytest.raises(ValueError, match="指纹"):
        paired.compare(ref, other)


def _write_run(path, cases, *, plan=None, grade=None):
    path.mkdir()
    scores = path.with_name(path.name + "-grades")
    scores.mkdir()
    questions, grades, checks = [], [], {}
    for i, (case, score) in enumerate(cases, 1):
        q = {"id": f"T{i}", "question": f"模拟题 {i}"}
        questions.append(q)
        name = f"case-{i:04d}.json"
        raw = json.dumps({**case, **q}).encode()
        (path / name).write_bytes(raw)
        checks[name] = hashlib.sha256(raw).hexdigest()
        grades.append(
            {
                **q,
                "sha256": checks[name],
                "score": score,
                "reason": "模拟",
                "type": "可答",
                "kind": "示例",
                "expected": ["数量"],
                "facts": ["数量"],
                "gold_citations": ["测试表 body[1]"],
                "gold_quotes": ["原始标注"],
                "boundary": "限本期",
                **(grade or {}),
            }
        )
    settings = {
        "questions": questions,
        "documents": [{"file": "测试表", "sha256": "mock"}],
        "model": path.name,
        "stage_retrieval": True,
        "engine": "open",
        "structured_review": True,
        "rerank_enabled": True,
        "model_timeout": 300,
        "code_sha256": {"example.py": "same"},
        **(plan or {}),
    }
    (path / "plan.json").write_text(json.dumps(settings))
    (path / "hashes.json").write_text(json.dumps(checks))
    (scores / "grades.json").write_text(json.dumps(grades))
    return path


def test_end_to_end_distinguishes_retrieval_prompt_and_routes(
    tmp_path, monkeypatch, capsys
):
    left = [_case("doc-a") for _ in range(8)]
    right = [_case("doc-b") for _ in range(8)]
    right[0][
        "hits"
    ].reverse()  # Same first evidence despite a different retrieval order.
    right[1]["hits"].pop()
    right[1]["attempts"][0]["presented"].pop()
    right[1]["attempts"][0]["system_sha256"] = "different"
    right[2]["attempts"][0]["presented"].reverse()
    right[3]["attempts"].append({"repair": True, "presented": []})
    for case in (left[4], right[4], right[5], right[6]):
        case.pop("attempts")
    right[5]["answer"] = {"error": "SearchError"}
    right[5].pop("retrieval_seconds")
    right[6]["presented"] = right[6]["hits"]
    right[7]["attempts"][0]["error"] = "TimeoutError"
    right[7]["answer"] = {"error": "TimeoutError"}
    ref = _write_run(tmp_path / "A", zip(left, [0, 2, 2, 2, 2, 2, 2, 2], strict=True))
    other = _write_run(
        tmp_path / "B", zip(right, [2, 1, 0, 2, 2, 0, 2, 0], strict=True)
    )
    output = tmp_path / "export"
    monkeypatch.setattr(
        sys,
        "argv",
        ["compare", str(ref), str(other), "--end-to-end", "--output", str(output)],
    )
    paired.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary == json.loads((output / "汇总.json").read_bytes())
    assert summary["differences"] == {
        "检索顺序不同": ["T1"],
        "检索内容不同": ["T2"],
        "系统提示不同": ["T2"],
        "首轮证据内容不同": ["T2"],
        "首轮证据顺序不同": ["T3"],
    }
    same = summary["same_first_input"]
    assert same["ids"] == ["T1", "T4", "T8"]
    assert same["gained"] == ["T1"] and same["lost"] == ["T8"]
    assert same["candidate"]["calls"] == 4 and same["candidate"]["call_errors"] == 1
    assert same["candidate"]["全部"] == {
        "total": 3,
        "correct": 2,
        "partial": 0,
        "errors": 1,
    }
    assert summary["candidate"]["全部"] == {
        "total": 8,
        "correct": 4,
        "partial": 1,
        "errors": 2,
    }
    assert summary["candidate"]["median_seconds"] == 4.5
    assert summary["candidate"]["median_reader_seconds"] is None
    assert summary["candidate"]["routes"]["程序直答"]["ids"] == ["T5"]
    assert summary["candidate"]["routes"]["调用前异常"]["ids"] == ["T6"]
    assert summary["candidate"]["routes"]["调用记录不完整"]["ids"] == ["T7"]
    assert summary["unpaired"]["程序直答 / 程序直答"] == ["T5"]
    with (output / "逐题对照.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert (
        len(rows) == 16
        and rows[1]["检索对照"] == "顺序不同"
        and rows[1]["首轮输入对照"] == "相同"
    )
    assert rows[11]["生成与校验秒数"] == "" and rows[11]["作答路径"] == "调用前异常"
    assert rows[-1]["调用失败次数"] == "1"
    with pytest.raises(ValueError, match="指纹"):
        paired.compare(ref, other)
    (other / "case-0001.json").write_text("{}")
    with pytest.raises(ValueError, match="指纹"):
        paired.compare(ref, other, end_to_end=True)


def test_empty_model_subset_and_conflicting_trace(tmp_path):
    case = _case()
    case.pop("attempts")
    ref = _write_run(tmp_path / "ref", [(case, 2)])
    new = _write_run(tmp_path / "new", [(case, 1)])
    result, _ = paired.compare(ref, new, end_to_end=True)
    assert result["same_first_input"]["ids"] == []
    assert result["same_first_input"]["reference"]["median_reader_seconds"] is None
    assert result["candidate"]["routes"]["程序直答"]["partial"] == 1
    with pytest.raises(ValueError, match="目录"):
        paired.compare(ref, ref, end_to_end=True)
    case = _case()
    case["presented"] = []
    conflict = _write_run(tmp_path / "bad", [(case, 0)])
    with pytest.raises(ValueError, match="首轮"):
        paired.compare(ref, conflict, end_to_end=True)


@pytest.mark.parametrize(
    ("plan", "grade"),
    [
        ({"model_timeout": 120}, {}),
        ({"model_timeout": None}, {}),
        ({"fixed_evidence": True}, {}),
        ({"code_sha256": {"a": "b"}}, {}),
        ({"engine": "native"}, {}),
        ({"retrieval_config": {"k": 3}}, {}),
        ({"documents": [{"file": "不同原件"}]}, {}),
        ({"stage_retrieval": False}, {}),
        ({}, {"facts": ["差异"]}),
        ({}, {"gold_quotes": ["不同标注"]}),
        ({}, {"boundary": "不同口径"}),
    ],
)
def test_end_to_end_requires_matching_settings_and_standards(tmp_path, plan, grade):
    rows = [(_case(), 2)]
    ref = _write_run(tmp_path / "A", rows)
    other = _write_run(tmp_path / "B", rows, plan=plan, grade=grade)
    with pytest.raises(ValueError):
        paired.compare(ref, other, end_to_end=True)


@pytest.mark.parametrize(
    "total,gains,losses,p",
    [
        (0, 0, 0, None),
        (8, 0, 0, 1.0),
        (12, 3, 0, 0.25),
        (21, 3, 1, 0.625),
        (12, 1, 3, 0.625),
        (7, 3, 2, 1.0),
        (7, 2, 2, 1.0),
    ],
)
def test_exact_question_pairs(total, gains, losses, p):
    result = paired.paired_result(total, gains, losses)
    assert result["unchanged"] == total - gains - losses
    assert result["mcnemar_exact_two_sided"] == p


def test_impossible_pairs():
    with pytest.raises(ValueError):
        paired.paired_result(10, 6, 5)
