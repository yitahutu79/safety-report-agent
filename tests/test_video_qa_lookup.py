"""Time-specific quotations must use the requested track from one authorized video."""
from types import SimpleNamespace

import pytest

from safety_report.knowledge_qa import answer_question


FRAME = dict(id="frame", source="clip.mov", locator="video[19.0s]/frame-ocr", text="退回去")
CUE = dict(id="cue", source="clip.mov", locator="video[19.000s-20.000s]/subtitle[1]", text="退回去")
VOICE = dict(id="voice", source="clip.mov", locator="video[18.9s-20.1s]/asr", text="退回家")


def no_model(*a, **kw):
    pytest.fail("A text lookup should not ask the model to guess.")


def ask(q, rows):
    return answer_question(q, rows, {}, complete=no_model, splitter=SimpleNamespace())


@pytest.mark.parametrize("q,answer,refs", [
    ("第19秒的画面字幕是什么？仅回答字幕原文。", "退回去", ["frame"]),
    ("视频00:19的独立字幕是什么？", "退回去", ["cue"]),
    ("视频第19秒的语音转写是什么？", "退回家", ["voice"]),
    ("00:19 的字幕是什么？", "退回去", ["frame", "cue"]),
    ("第19.5秒的字幕轨写了什么？", "退回去", ["cue"]),
])
def test_exact_time_lookup(q, answer, refs):
    result = ask(q, [FRAME, CUE, VOICE])
    assert result["paragraphs"] == [{"text": answer, "evidence_ids": refs}]
    assert [s["id"] for s in result["sources"]] == refs
    assert result["missing"] == []


@pytest.mark.parametrize("q,rows", [
    ("第19秒的画面字幕是什么？", [CUE, VOICE]),
    ("第19秒的独立字幕是什么？", [FRAME, VOICE]),
    ("第19秒的语音转写是什么？", [FRAME, CUE]),
    ("第20秒的独立字幕是什么？", [CUE]),
    ("视频第18秒的字幕是什么？", [FRAME]),
    ("视频第19秒的字幕是什么？", [FRAME, dict(CUE, text="其他文字")]),
    ("第19秒的画面文字是什么？", [FRAME, dict(FRAME, source="other.mov", id="other")]),
    ("第19秒的字幕是什么？", [dict(FRAME, video_match="同音候选")]),
    ("第19秒的画面文字是什么？", [dict(FRAME, text="标题\n退回去")]),
])
def test_no_cross_track_fallback_or_ambiguous_quotation(q, rows):
    result = ask(q, rows)
    assert result["paragraphs"] == result["sources"] == []
    assert result["missing"]


def test_interpretation_stays_on_normal_answer_path():
    result = answer_question("第19秒的字幕是什么意思？", [FRAME], {}, splitter=SimpleNamespace(),
                             complete=lambda *a, **k: {"paragraphs": [], "missing": ["语境不足"]})
    assert result["missing"] == ["语境不足"]


def test_question_only_user_cannot_get_literal_transcript(tmp_path):
    from safety_report.enterprise_qa import answer_question as enterprise_answer
    from safety_report.enterprise_store import EnterpriseStore

    store = EnterpriseStore(tmp_path / "test", "internal", b"x" * 32)
    admin = store.auth(store.bootstrap()["token"])
    staff = store.auth(store.create_user(admin, name="复核", role="employee")["token"])
    did = store.ingest(admin, "clip.mov", b"fixture", [FRAME])["id"]
    store.approve(admin, did)
    store.grant(admin, did, staff["id"], "qa")
    q = "第19秒的画面字幕是什么？仅回答字幕原文。"
    rows = store.search(staff, q, qa=True, semantic=False)["results"]
    assert rows
    result = enterprise_answer(q, rows, {}, store=store, user=staff, complete=no_model)
    assert result["paragraphs"] == result["sources"] == []
    assert "受限资料原文" in result["missing"][0]
