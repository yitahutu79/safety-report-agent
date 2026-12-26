"""Regression tests for per-project intake, with local Qdrant and no model network."""
import hashlib
from unittest.mock import patch

import pytest
from qdrant_client import QdrantClient
from safety_report import documents, pipeline, server
from safety_report.project_intake import automatic_candidates


@pytest.fixture
def project(tmp_path, monkeypatch):
    original_upload = QdrantClient.upload_collection
    monkeypatch.setattr(QdrantClient, "get_embedding_size", lambda *args: 2)
    def upload(self, collection, vectors, ids, payload):
        return original_upload(self, collection, vectors=[[1., 0.] for v in vectors], ids=ids, payload=payload)
    monkeypatch.setattr(QdrantClient, "upload_collection", upload)
    (tmp_path / "uploads").mkdir()
    server.save(tmp_path / "state.json", {"files": [], "fields": []})
    return tmp_path


def add(project, name, text, role="source"):
    state = server.load(project / "state.json")
    ident = f"{len(state['files'])+1:016x}"
    stored = ident + "_" + name
    (project / "uploads" / stored).write_text(text, encoding="utf8")
    record = dict(id=ident, name=name, stored=stored, role=role, sha256=hashlib.sha256(text.encode()).hexdigest())
    server.state_update(project, files=state["files"] + [record], analysis_dirty=True)
    return record


def test_unchanged_and_one_added(project):
    add(project, "one.txt", "建设单位：测试单位一；生产规模：项目技术测试资料。")
    add(project, "ref.txt", "项目名称：参考资料不得作为项目事实。", "reference")
    first = server.analyze_project(project)
    assert first["intake_update"]["parsed"] == 2
    records = server.load(project / "structured-data.json")
    records[0].update(revision=2, status="checked", title="人工标题")
    # Existing reviewed records from a previous grouping must not trigger repeated extraction.
    records.append(dict(records[0], id="historic", signature="historic"))
    server.save(project / "structured-data.json", records)
    server.state_update(project, report_version="saved", report_outdated=False)
    with patch.object(server, "parse_file", wraps=documents.parse_file) as parser, \
         patch("safety_report.project_intake.automatic_candidates", wraps=automatic_candidates) as extract, \
         patch("hashlib.file_digest", side_effect=AssertionError("read unchanged upload")):
        second = server.analyze_project(project)
        assert not parser.called and not extract.called
        assert second["intake_update"]["reused"] == 2
        assert not server.load(project / "state.json")["report_outdated"]
        add(project, "two.txt", "建设单位：测试单位二；生产规模：本项目增补资料。")
        with patch.object(server, "state_update", wraps=server.state_update) as state_update:
            third = server.analyze_project(project)
        assert [f["name"] for f in extract.call_args.args[1]] == ["two.txt"]
        assert parser.call_count == extract.call_count == 1
        assert third["intake_update"]["vectors"] == {"written":1, "removed":0, "reused":1}
        assert third["fields"][0]["conflict"]
        progress = [call.kwargs.get("message","") for call in state_update.call_args_list]
        assert [p for p in progress if "正在解析" in p] == ["复用 2 份 · 正在解析 1/1：two.txt"]
    assert server.load(project / "structured-data.json")[:len(records)] == records


def test_model_delta_and_stale_field_removal(project, monkeypatch):
    calls = []
    def respond(system, payload, model):
        calls.append([c["source"] for c in payload["evidence"]])
        return {"facts":[{"key":"address","value":"地址候选","evidence_ids":[payload["evidence"][0]["id"]]}]}
    monkeypatch.setattr(pipeline, "complete_json", respond)
    model = {"model":"test", "api_key":"not-persisted"}
    old = add(project,"a.txt","建设单位：原始建设单位；生产工艺流程。")
    server.analyze_project(project, model)
    server.analyze_project(project)
    server.analyze_project(project, model)
    add(project,"b.txt","项目名称：新增项目名称。")
    server.analyze_project(project, model)
    assert calls == [["a.txt"], ["b.txt"]]
    state = server.load(project / "state.json")
    state["fields"][0]["confirmed"] = True
    state["fields"][3].update(value="手动输入",manual=True,confirmed=True)
    state["files"][0]["active"] = False
    server.save(project / "state.json", state)
    result = server.analyze_project(project, model)
    assert not result["fields"][0]["value"] and not result["fields"][0]["confirmed"]
    assert result["fields"][3]["value"] == "手动输入" and result["fields"][3]["confirmed"]
    assert all(c["source"] != old["name"] for f in result["fields"] for c in f["candidates"])
    assert result["intake_update"]["vectors"]["removed"] == 1
    assert len(calls) == 2
    server.analyze_project(project, dict(model, model="next"))
    assert calls[2:] == [["b.txt"]]
    assert "not-persisted" not in (project / "analysis.json").read_text()


def test_model_failure_is_retryable(project, monkeypatch):
    add(project,"a.txt","建设单位：原始建设单位；生产工艺流程。")
    with patch.object(pipeline,"complete_json",side_effect=[ValueError("test"),{"facts":[]}]) as call:
        for _ in range(3):
            server.analyze_project(project, {"model":"demo"})
        assert call.call_count == 2


def test_vector_equal_size_replacement_and_changed_text(project):
    def sync(chunks, previous):
        index = documents.HybridEvidenceIndex(chunks, project / "qdrant", previous_chunks=previous)
        try:
            assert index.client, index.semantic_error
            assert index.client.get_collection(index.collection).points_count == len(chunks)
            return index.changes
        finally:
            index.close()
    a = [{"id":"1","text":"原文"},{"id":"2","text":"不变"}]
    b = [dict(a[0],text="同一位置识别结果有变化"),a[1]]
    c = [dict(b[0],id="3"),a[1]]
    assert sync(a, [])["written"] == 2
    assert sync(b,a) == {"written":1,"removed":0,"reused":1}
    assert sync(c,b) == {"written":1,"removed":1,"reused":1}
    assert sync([],c)["removed"] == 2


def test_delete_preserves_other_cached_documents(project):
    a = add(project, "a.txt", "项目名称：原始项目。")
    b = add(project, "b.txt", "建设单位：已保留单位。")
    server.analyze_project(project)
    server.delete_project_file(project, {"id":a["id"],"confirm_name":a["name"]})
    assert "原始项目" not in (project / "analysis.json").read_text()
    with patch.object(server,"parse_file",side_effect=AssertionError("unexpected parse")):
        result = server.analyze_project(project)
    assert result["intake_update"]["vectors"] == {"written":0,"removed":0,"reused":1}
    server.remove_uploads(project,server.load(project / "state.json"),[b["id"]])
    result = server.analyze_project(project)
    assert result["intake_update"]["vectors"]["removed"] == 1
    assert not result["chunks"] and not result["fields"][0]["value"]


def test_low_memory_vector_options_keep_offline_and_reuse(project, monkeypatch):
    monkeypatch.setenv("SAFETY_LOCAL_EMBEDDINGS_ONLY", "1")
    monkeypatch.setenv("ANSHE_LOW_MEMORY", "1")
    data = [{"id": "a", "text": "已有原件"}]
    for i in range(2):
        ix = documents.HybridEvidenceIndex(data, project / "small", previous_chunks=data if i else [])
        assert ix.client and ix.client.local_inference_batch_size == 1
        assert ix.embedding_options == {"local_files_only": True, "threads": 1, "enable_cpu_mem_arena": False}
        assert ix.changes["reused"] == i
        ix.close()
        assert ix.client is None
