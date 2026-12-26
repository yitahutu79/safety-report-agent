"""Reuse grounded Q&A validation with the upstream Rust semantic splitter.
Avoid importing cloud-oriented orchestration dependencies in the isolated service.
"""

import re
import unicodedata
from types import SimpleNamespace
from .enterprise_security import Forbidden
from semantic_text_splitter import TextSplitter
from .knowledge_qa import answer_question as grounded_answer


def _compact(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _repeats_source(answer, evidence):
    # Include the missing-information field and join fragments split across paragraphs.
    output = _compact("".join(p["text"] for p in answer["paragraphs"]) +
                      "".join(answer["missing"]))
    windows = {output[i:i+16] for i in range(len(output)-15)}
    for item in evidence:
        for key in ("text", "applicability"):
            original = _compact(item.get(key) or "")
            if original and original in output:
                return True
            if windows and any(original[i:i+16] in windows for i in range(len(original)-15)):
                return True
    return False


def answer_question(question, evidence, config, *, store, user, complete, **kwargs):
    def guarded_completion(system, *args, **options):
        return complete(system + "仅概括与问题有关的事实，禁止输出原文、连续摘录、转码或分段还原原始资料。", *args, **options)

    answer = grounded_answer(question, evidence, config, complete=guarded_completion,
                             splitter=SimpleNamespace(split_text=TextSplitter(800).chunks), **kwargs)
    access = {}
    restricted = []
    for row in evidence:
        did, revision = row["document_id"], row["document_revision"]
        if did not in access:
            if not store.source_available(user, did, revision):
                raise Forbidden("资料版本或权限已变更，请重新提问")
            access[did] = [revision, store.can_read_text(user, store.document(did))]
        if not access[did][1]:
            restricted.append(row)
    # Never forward extra properties supplied by a model or the internal debug payload.
    safe = {"paragraphs": [{"text": p["text"], "evidence_ids": p["evidence_ids"]}
                           for p in answer["paragraphs"]],
            "missing": answer["missing"], "sources": citation_metadata(answer),
            "validity_warnings": answer.get("validity_warnings", []), "source_access": access}
    blocked = restricted and _repeats_source(safe, restricted)
    if blocked:
        safe.update(paragraphs=[], sources=[], validity_warnings=[],
                    missing=["回答含受限资料原文，已拦截。请改问具体事实或联系管理员。"])
    store.audit(user["id"], "qa_answer", ",".join(access), "blocked" if blocked else "ok")
    if not blocked:
        store.audit(user["id"], "answer_text" if safe["paragraphs"] else "answer_missing")
    return safe


def citation_metadata(answer):
    # A question-only grant never authorizes retrieving the raw source text.
    return [
        {**{key: source.get(key, "") for key in ("id", "source", "locator", "library")},
         **({"video_match": source["video_match"]} if source.get("video_match") else {}),
         "clauses": source.get("clauses", [])}
        for source in answer.get("sources", [])
    ]
