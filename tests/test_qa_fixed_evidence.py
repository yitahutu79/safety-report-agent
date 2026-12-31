"""Synthetic offline tests for comparisons using immutable retrieval results."""

import json
from copy import deepcopy

import pytest

from tools import qa_fixed_evidence as runner

SYSTEM = "核对清单"


def _hit(doc, key):
    return {
        "id": key * 32 + ":1:0",
        "source": doc,
        "locator": "body[5]",
        "text": f"{doc} 已备案。",
    }


def _case():
    hits = [_hit("甲.docx", "a"), _hit("乙.docx", "b")]
    return {
        "id": "Q1",
        "question": "两份清单分别做了什么？",
        "hits": hits,
        "balanced": 2,
        "attempts": [
            {
                "repair": False,
                "system_sha256": runner._digest(SYSTEM.encode()),
                "presented": deepcopy(hits),
            }
        ],
    }


def _remapped(case):
    chunks = [
        dict(row, id=key + ":1:0", document_id=key)
        for row, key in zip(case["hits"], ("n1", "n2"), strict=True)
    ]
    runner._map_ids([case], chunks)
    return case


@pytest.fixture
def sample(tmp_path):
    engine = tmp_path / "engine"
    (engine / "safety_report").mkdir(parents=True)
    code = engine / "safety_report" / "frozen.py"
    code.write_bytes(b"# code")
    data = tmp_path / "data"
    data.mkdir()
    first = _case()
    first.update(
        presented=first["attempts"][0]["presented"],
        raw={"paragraphs": ["旧答案"]},
        answer={"paragraphs": ["旧答案"]},
        retrieval_trace={"balanced_sources": 2},
    )
    first["attempts"][0]["raw"] = first["raw"]
    fingerprint = runner._write(data / "case-0001.json", first)
    runner._write(data / "hashes.json", {"case-0001.json": fingerprint})
    runner._write(
        data / "plan.json",
        {
            "engine": "open",
            "code_sha256": {code.name: runner._digest(code.read_bytes())},
            "questions": [{k: first[k] for k in ("id", "question")}],
            "documents": [
                {"file": h["source"], "classification": "internal"}
                for h in first["hits"]
            ],
        },
    )
    return data, engine


def test_reference_never_forwards_old_answers_or_depends_on_grades(sample):
    plan, cases = runner._reference(*sample)
    assert len(plan["questions"]) == 1
    assert cases == [_case()]
    assert "旧答案" not in json.dumps(cases, ensure_ascii=False)


@pytest.mark.parametrize(
    "target", ["changed", "extra", "engine", "missing", "structured", "public"]
)
def test_reference_rejects_mismatches(sample, target):
    data, engine = sample
    if target == "changed":
        (data / "case-0001.json").write_text("{}")
    if target == "extra":
        (data / "case-0002.json").write_text("{}")
    if target == "engine":
        (engine / "safety_report" / "frozen.py").write_text("# other")
    if target == "missing":
        (data / "hashes.json").write_text("{}")
    if target in ("structured", "public"):
        p = data / "plan.json"
        plan = json.loads(p.read_bytes())
        if target == "structured":
            plan["structured_review"] = True
        else:
            plan["documents"][0]["classification"] = "public_regulation"
        p.write_text(json.dumps(plan))
    with pytest.raises(ValueError):
        runner._reference(data, engine)


def test_approved_new_ids_and_frozen_wire_order_only():
    case = _remapped(_case())
    presented = case["attempts"][0]["presented"]
    assert [r["id"] for r in presented] == ["n1:1:0", "n2:1:0"]
    actual = {"question": case["question"], "evidence": deepcopy(presented[::-1])}
    payload = runner._assert_payload(case, SYSTEM, actual, False)
    assert payload["evidence"] == presented
    assert payload["evidence"][0] is actual["evidence"][1]
    case["balanced"] = 0
    with pytest.raises(ValueError):
        runner._assert_payload(case, SYSTEM, actual, False)


@pytest.mark.parametrize(
    "target", ["role", "message", "prompt", "order", "add", "delete", "duplicate"]
)
def test_no_extra_or_changed_fields_at_inference(target):
    case = _remapped(_case())
    rows = deepcopy(case["attempts"][0]["presented"])
    payload = {"question": case["question"], "evidence": rows}
    if target == "role":
        payload["role"] = "user"
    if target == "message":
        rows[0]["text"] = "其他正文"
    if target == "order":
        rows[0] = dict(reversed(list(rows[0].items())))
    if target == "add":
        rows.append(_hit("丙.docx", "c"))
    if target == "delete":
        rows.pop()
    if target == "duplicate":
        rows.append(rows[0])
    with pytest.raises(ValueError):
        runner._assert_payload(
            case, "新提示" if target == "prompt" else SYSTEM, payload, False
        )


@pytest.mark.parametrize("key", ["id", "locator", "text", "source"])
def test_hit_must_match_actual_document(key):
    case = _case()
    chunks = [dict(r, document_id=r["id"].split(":")[0]) for r in case["hits"]]
    case["hits"][1][key] = "unexpected"
    with pytest.raises(ValueError):
        runner._map_ids([case], chunks)


def test_generate_preserves_new_failure_in_denominator(monkeypatch):
    case = _remapped(_case())

    def ask(case, store, user, callback):
        return callback(
            SYSTEM,
            {
                "question": case["question"],
                "evidence": case["attempts"][0]["presented"],
            },
            {},
        )

    def fail(*_):
        raise TimeoutError

    monkeypatch.setattr(runner, "_ask", ask)
    runner._verify(case, None, None)
    result = runner._generate(case, None, None, fail)
    assert result["answer"] == {"error": "TimeoutError"}
    assert result["attempts"][0]["error"] == "TimeoutError"
    assert "raw" not in result


def test_port_restricted_to_valid_loopback_range(monkeypatch):
    monkeypatch.setattr(
        "sys.argv",
        [
            "qa_fixed_evidence.py",
            "--reference",
            "data",
            "--engine-root",
            "engine",
            "--corpus",
            "docs",
            "--port",
            "65536",
            "--model",
            "local",
            "--output",
            "new",
        ],
    )
    with pytest.raises(SystemExit):
        runner.main()
