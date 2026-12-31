"""The private reader's wire budget must not change any fact or citation."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from safety_report import provider
from safety_report.enterprise_server import local_completion
from safety_report.qa_compact_project import compact


def payload():
    return {
        "question": "谁签字？",
        "evidence": [
            {
                "source": name + ".docx",
                "id": f"E{i}",
                "locator": f"body[{i}]",
                "validity_status": "unknown" if i < 6 else "valid",
                "text": '【原文】"E1" | \\n' + str(i),
            }
            for i, name in enumerate(("甲", "甲", "甲", "乙", "乙", "乙", "甲"), 1)
        ],
        "reading_task": [{"原句": "谁签字？"}],
        "review": {"draft": {"paragraphs": [], "missing": []}, "checks": []},
    }


def test_groups_only_adjacent_and_identical_metadata():
    data = payload()
    old = deepcopy(data)
    wire = compact(data)
    assert wire is not data and data == old
    assert [len(group["blocks"]) for group in wire["evidence"]] == [3, 2, 1, 1]
    restored = [
        {
            **{k: v for k, v in group.items() if k != "blocks"},
            "id": uid,
            "locator": loc,
            "text": text,
        }
        for group in wire["evidence"]
        for uid, loc, text in group["blocks"]
    ]
    assert {**wire, "evidence": restored} == old


@pytest.mark.parametrize(
    "extra",
    [
        {"article_label": "第八条"},
        {"offset": 1},
        {"source": "甲.pdf"},
        {"locator": "body[2]/tr[0]"},
        {"id": "E2"},
        {"section": "附录"},
        {"table_note": {}},
    ],
)
def test_unsupported_metadata_preserves_original(extra):
    item = payload()
    item["evidence"][0].update(extra)
    assert compact(item) is item


@pytest.mark.parametrize("enabled,full", [(False, True), (True, False), (True, True)])
def test_private_wire_still_has_original_citation_schema(enabled, full, monkeypatch):
    monkeypatch.setenv("ANSHE_QA_COMPACT_PROJECT", str(int(enabled)))
    data = payload()
    for i, r in enumerate(data["evidence"]):
        r["id"] = f"local-{i}"
    result = {"paragraphs": [{"text": "答", "evidence_ids": ["E6"]}], "missing": []}
    request = Mock(
        return_value={"choices": [{"message": {"content": json.dumps(result)}}]}
    )
    monkeypatch.setattr(provider, "request_json", request)
    read = local_completion("http://127.0.0.1:11434/v1", "test")
    answer = read("私有问答", data, {"qa_full_project": full})
    assert answer["paragraphs"][0]["evidence_ids"] == ["local-5"]
    body = request.call_args.args[2]
    props = body["response_format"]["json_schema"]["schema"]["properties"]
    assert props["paragraphs"]["items"]["properties"]["evidence_ids"]["items"][
        "enum"
    ] == [f"E{i}" for i in range(1, 8)]
    sent = json.loads(body["messages"][1]["content"])
    assert ("blocks" in sent["evidence"][0]) == (enabled and full)
    assert sent["review"] == data["review"]
