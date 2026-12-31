"""Synthetic answer sheets only. No model or private materials."""

import csv
import hashlib
import json
import sys

import pytest

from tools import qa_loss_diagnostics as tool

HIT = {
    "id": "A1",
    "source": "甲.pdf",
    "locator": "page[2]",
    "text": "甲区共有 5 台设备",
}
SHORT = {**HIT, "text": "甲区设备"}
OTHER = {**HIT, "id": "B1", "source": "乙.pdf"}
GRADE = {
    "id": "T",
    "type": "可答",
    "score": 0,
    "sha256": "mock",
    "gold_quotes": ["5台"],
    "gold_citations": ["甲.pdf page[2]"],
}
RAW = {"paragraphs": [{"text": "甲区有5台设备"}]}


def row(*, grade=None, **case):
    return tool.diagnose_case(
        GRADE if grade is None else grade,
        {"question": "模拟题", "hits": [HIT], "answer": {}, **case},
    )


def test_retrieval_source_and_no_record_distinct():
    assert row(hits=[OTHER])["首个核对点"] == "检索"
    assert (
        "未见标注块"
        in row(hits=[{**HIT, "locator": "page[3]", "text": "乙区"}])["记录标记"]
    )
    missing = tool.diagnose_case(GRADE, {"question": "模拟题", "answer": {}})
    assert "检索 无记录" in missing["证据轨迹"] and "检索" not in missing["记录标记"]


def test_recovered_in_repair_and_full_score_remains_full():
    case = {"attempts": [{"presented": [SHORT]}, {"presented": [HIT]}]}
    loss = row(**case)
    assert loss["首个核对点"] == "首轮证据"
    assert "同一片段缩短" in loss["记录标记"] and "后续调用已匹配" in loss["记录标记"]
    ok = row(grade={**GRADE, "score": 2}, **case)
    assert ok["首个核对点"] == "满分" and ok["记录标记"] == loss["记录标记"]
    reordered = row(attempts=[{"presented": [{**SHORT, "id": "different"}]}])
    assert (
        "同块未见完整引文" in reordered["记录标记"]
        and "缩短" not in reordered["记录标记"]
    )


def test_annotation_modes_and_conflicts():
    no_marks = {k: v for k, v in GRADE.items() if not k.startswith("gold_")}
    assert row(grade=no_marks)["证据标注"] == "未标注"
    assert (
        row(grade={**no_marks, "gold_citations": GRADE["gold_citations"]})["证据标注"]
        == "仅标位置"
    )
    gap = row(grade={**GRADE, "type": "缺证"}, hits=[])
    assert gap["证据标注"] == "缺证题，不适用" and not gap["证据轨迹"]
    with pytest.raises(ValueError, match="冲突"):
        row(presented=[OTHER], attempts=[{"presented": [HIT]}])
    with pytest.raises(ValueError, match="逐项对应"):
        row(grade={**GRADE, "gold_quotes": []})


def test_several_events_no_guessed_timeout():
    case = row(
        attempts=[{"presented": [OTHER], "error": "ValueError", "seconds": 120.02}],
        answer={"error": "ValueError"},
    )
    assert case["首个核对点"] == "首轮证据"
    assert "未见标注文件" in case["记录标记"] and "模型调用" in case["记录标记"]
    assert "120.02" in case["记录标记"] and "超时" not in case["记录标记"]
    assert (
        row(attempts=[{"presented": [HIT], "error": "E"}])["首个核对点"] == "模型调用"
    )
    assert row(answer={"error": "E"})["首个核对点"] == "调用前异常"
    assert row()["首个核对点"] == "程序直答"
    assert row(raw=RAW)["作答路径"] == "模型记录不完整"


def test_validation_only_when_explicit_and_keep_raw():
    calls = [{"presented": [HIT], "raw": RAW}]
    hidden = row(
        attempts=calls,
        answer={
            "missing": [
                "部分内容未能与引用原文的名称、数值或文字对应，已隐藏，请核对资料。"
            ]
        },
    )
    assert hidden["首个核对点"] == "输出校验" and "5台" in hidden["模型原始正文"]
    unknown = row(attempts=calls)
    assert unknown["首个核对点"] == "最终输出" and "校验" not in unknown["记录标记"]
    assert (
        row(attempts=calls, answer={**RAW, "sources": [HIT]})["首个核对点"]
        == "人工复核"
    )


def test_audited_cli_private_exports_and_verification(tmp_path, monkeypatch, capsys):
    q = {"id": "T", "question": "＝模拟<script>"}
    folder = tmp_path / "sample"
    folder.mkdir()
    dest = tmp_path / "sample-grades"
    dest.mkdir()
    file = folder / "case-0001.json"
    file.write_bytes(json.dumps({**q, "hits": [HIT], "answer": {}}).encode())
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    (folder / "plan.json").write_text(json.dumps({"questions": [q]}))
    (folder / "hashes.json").write_text(json.dumps({file.name: digest}))
    (dest / "grades.json").write_text(json.dumps([{**GRADE, **q, "sha256": digest}]))
    output = tmp_path / "out"
    argv = ["diagnose", str(folder), "--output", str(output)]
    monkeypatch.setattr(sys, "argv", argv)
    tool.main()
    printed = capsys.readouterr().out
    assert "模拟" not in printed and json.loads(printed)["sample"][
        "失分题首个核对点"
    ] == {"程序直答": 1}
    assert all(not p.stat().st_mode & 0o077 for p in output.iterdir())
    page = output / "失分复核.html"
    assert "&lt;script&gt;" in page.read_text()
    with (output / "逐题诊断.csv").open(encoding="utf-8-sig", newline="") as f:
        assert next(csv.DictReader(f))["问题"] == "'" + q["question"]
    with pytest.raises(FileExistsError):
        tool.main()
    monkeypatch.setattr(sys, "argv", [*argv, "--verify"])
    tool.main()
    page.write_text("改动")
    with pytest.raises(ValueError, match="不符"):
        tool.main()
    file.write_text("{}")
    with pytest.raises(ValueError, match="指纹"):
        tool.main()
