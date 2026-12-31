"""Tests use only placeholders and the local filesystem."""

import hashlib
import json

import pytest

from tools.benchmark_synthetic_api import inputs
from tools.synthetic_full_context import all_evidence


def build(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    docs = []
    for i in range(4):
        name = f"doc{i}.docx"
        raw = str(i).encode()
        (corpus / name).write_bytes(raw)
        docs.append({"file": name, "sha256": hashlib.sha256(raw).hexdigest()})
    qs = [{"id": f"N{i}", "question": f"仿真问题 {i}"} for i in range(12)]
    (tmp_path / "documents.json").write_text(json.dumps(docs))
    (tmp_path / "questions.json").write_text(json.dumps(qs))
    manifest = "".join(
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(tmp_path)}\n"
        for f in tmp_path.rglob("*")
        if f.is_file()
    )
    (tmp_path / "SHA256SUMS").write_text(manifest)
    return hashlib.sha256(manifest.encode()).hexdigest()


def test_manifest_is_pinned_and_questions_bound(tmp_path):
    pin = build(tmp_path)
    with pytest.raises(ValueError):
        inputs(tmp_path, "0" * 64)
    root, docs, qs = inputs(tmp_path, pin)
    assert len(docs) == 4 and len(qs) == 12 and root == tmp_path / "corpus"
    (tmp_path / "questions.json").write_text("[]")
    with pytest.raises(ValueError):
        inputs(tmp_path, pin)


def test_document_tampering_stops_before_parse(tmp_path):
    pin = build(tmp_path)
    root, docs, _ = inputs(tmp_path, pin)
    (root / docs[0]["file"]).write_bytes(b"substituted")
    with pytest.raises(ValueError, match="原件摘要"):
        all_evidence(root, docs)


def test_linked_file_rejected_even_if_same_bytes(tmp_path):
    pin = build(tmp_path)
    doc = tmp_path / "corpus/doc0.docx"
    saved = tmp_path / "other"
    doc.rename(saved)
    doc.symlink_to(saved)
    with pytest.raises(ValueError):
        inputs(tmp_path, pin)
