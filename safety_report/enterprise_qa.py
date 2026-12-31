"""Reuse grounded Q&A validation with the upstream Rust semantic splitter.
Avoid importing cloud-oriented orchestration dependencies in the isolated service.
"""

import re
import unicodedata
from types import SimpleNamespace

from semantic_text_splitter import TextSplitter

from .enterprise_security import Forbidden
from .knowledge_qa import answer_question as grounded_answer
from .qa_openrag import ComputedRows, echo_gap, reviewed_gap, structured_review
from .qa_followup import conflicting_obligation, omitted_identifier, unsupported_substitution
from .qa_temperature import temperature_answer
from .qa_period import period_answer
from .qa_plan_rows import PlanRows, enabled as planner_enabled
from .qa_adaptive import ProjectEvidence, enabled as adaptive_enabled, read_project
from .qa_linked_evidence import LinkedEvidence, enabled as linked_enabled
from .qa_identity_gap import identity_gap
from .qa_timeline import event_interval_answer


def _compact(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _absence_notice(question, answer):
    """A sole disclaimer about retrieved evidence is not a fact from a cited file."""
    parts = answer["paragraphs"]
    if len(parts) != 1 or re.search(r"是否|有无|有没有|记载|提及|列出|包含|提供|出现|哪些|缺少", question):
        return None
    scope = r"(?:本次|当前|现有|所提供|提供|已提供|检索到|所给|给出)(?:的)?(?:证据|材料|资料|片段|信息)"
    field = r"([一-龥A-Za-z0-9]{2,50}?)"
    text = parts[0]["text"].strip().rstrip("。.")
    match = re.fullmatch(
        rf"{field}(?:并|尚)?未在{scope}(?:中|里)(?:出现|提及|体现|给出|列明|找到|明确)", text
    ) or re.fullmatch(
        rf"{scope}(?:中|里)?(?:并|尚)?(?:未|没有)(?:明确)?(?:提供|提及|给出|列明|记录){field}", text
    )
    if not match:
        return None
    topic = match[1]
    # Only repeat an explicit subject from the question. Never drop other gaps.
    def key(value):
        return _compact(value).replace("的", "")

    if len(key(topic)) < 2 or key(topic) not in key(question):
        return None
    gaps = [f"本次证据不足以确认「{topic}」，请补充或核对相关记录。"]
    duplicates = {key(topic) + tail for tail in ("", "记录", "信息", "材料", "资料", "证据")}
    for gap in answer["missing"]:
        if key(gap) not in duplicates:
            gaps.append(gap)
    return {**answer, "paragraphs": [], "sources": [], "missing": gaps}


def _repeats_source(answer, evidence):
    # Include the missing-information field and join fragments split across paragraphs.
    output = _compact("".join(p["text"] for p in answer["paragraphs"]) +
                      "".join(answer["missing"]))
    windows = {output[i:i+16] for i in range(len(output)-15)}
    for item in evidence:
        for key in ("text", "applicability", "raw_text", "section"):
            original = _compact(item.get(key) or "")
            if original and original in output:
                return True
            if windows and any(original[i:i+16] in windows for i in range(len(original)-15)):
                return True
    return False


def _uncovered_sources(question, evidence, answer):
    """Require coverage only for identified products or explicit document comparisons."""
    if not evidence or not all(row.get("library") == "internal" for row in evidence):
        return set()
    if all(row.get("qa_datasheet") and row.get("qa_product") for row in evidence):
        required_rows = evidence
    elif structured_review() and re.search("一致|相同|异同|差异|相符|对照|核对", question):
        required_rows = [row for row in evidence if row.get("qa_named_source")]
    else:
        return set()
    if len(required_rows) < 2:
        return set()
    by_id = {row["id"]: (row["document_id"], row["document_revision"]) for row in evidence}
    required = {by_id[row["id"]] for row in required_rows}
    if len(required) < 2:
        return set()
    cited = {by_id.get(uid) for p in answer["paragraphs"] for uid in p["evidence_ids"]}
    return required - cited


def answer_question(question, evidence, config, *, store, user, complete, **kwargs):
    called = False
    reviewed = list(evidence)
    cancel = kwargs.get("cancel_event")
    project = evidence if isinstance(evidence, ProjectEvidence) else None
    if project is not None:
        if project.query != question or not adaptive_enabled():
            raise ValueError("所选项目与本次提问不匹配")
        project.check(store, user, cancel)
        reviewed.extend(project.scope)
        evidence = project.ranked
    linked = isinstance(evidence, LinkedEvidence)
    if linked and (evidence.query != question or not linked_enabled()):
        raise ValueError("关联资料与本次提问不匹配")

    def planned():
        if (not isinstance(evidence, PlanRows) or not planner_enabled()
                or getattr(complete, "qa_planning", False) is not True):
            return None
        from .provider import GenerationCancelled
        from .qa_program import plan_answer

        if evidence.query != question:
            raise ValueError("结构化查询与本次提问不匹配")
        if cancel and cancel.is_set():
            raise GenerationCancelled()
        extra = list(evidence.sources.values())
        # Only readers with text access can receive verbatim table values.
        for did, rev in {(r["document_id"], r["document_revision"]) for r in extra}:
            if not store.source_available(user, did, rev):
                raise Forbidden("资料版本或权限已变更，请重新提问")
            if not store.can_read_text(user, store.document(did)):
                evidence.trace.update(status="restricted")
                return None
        reviewed.extend(extra)
        if gap := identity_gap(question, evidence):
            evidence.trace.update(status="insufficient_evidence")
            return {"paragraphs": [], "missing": [gap], "sources": []}
        result = plan_answer(question, evidence, complete, config, cancel)
        if cancel and cancel.is_set():
            raise GenerationCancelled()
        if (project is not None and project.window.full and result
                and not result.get("paragraphs") and result.get("missing")
                and evidence.trace.get("status") == "insufficient_evidence"):
            from .qa_reader_view import compound_request
            # Absence in a row projection is not absence in the whole project.
            # Let the grounded reader inspect the authorized original records.
            if compound_request(question):
                project.trace["partial_plan"] = True
                return None
        return result

    def guarded_completion(system, *args, **options):
        nonlocal called
        if project is not None:
            project.check(store, user, cancel)
        if linked and not evidence.readable(store, user):
            raise Forbidden("资料版本或权限已变更，请重新提问")
        called = True
        return complete(system + "仅概括与问题有关的事实，禁止输出原文、连续摘录、转码或分段还原原始资料。", *args, **options)

    # Compose and retrieval-only paths retain their own evidence budgets.
    if not question.startswith(("归纳以下", "解释以下", "编制以下")):
        config = {**config, "enterprise_fact_qa": True, "qa_evidence_review": True}
    if isinstance(evidence, ComputedRows):
        if (not structured_review() or evidence.query != question or not evidence
                or evidence != evidence.answer["sources"] or not config.get("qa_evidence_review")):
            raise ValueError("结构化查询与本次提问不匹配")
        answer = evidence.answer
    elif (project is None and config.get("qa_evidence_review") and planner_enabled()
          and not isinstance(evidence, PlanRows)
          and (gap := identity_gap(question, evidence))):
        answer = {"paragraphs": [], "missing": [gap], "sources": []}
    elif (config.get("qa_evidence_review") and structured_review()
          and (computed := temperature_answer(question, evidence)
               or event_interval_answer(question, evidence)
               or period_answer(question, evidence)
               or planned())):
        answer = computed
    elif project is not None:
        execution_log = []
        route_log = []
        review = {}
        def read(window, repair):
            return grounded_answer(question, window, {**config, "qa_repair": repair,
                                   "qa_full_project": window.full,
                                   "qa_execution_log": execution_log, "qa_execution_review": review,
                                   "qa_route_log": route_log},
                                   complete=guarded_completion, **kwargs)
        answer = read_project(project, read)
        if route_log:
            project.trace["routing"] = route_log
        if execution_log:
            project.trace["execution"] = execution_log
    else:
        answer = grounded_answer(question, evidence, config, complete=guarded_completion,
                                 splitter=SimpleNamespace(split_text=TextSplitter(800).chunks), **kwargs)
    # A rejected model answer can be repaired once. Never promote an unchecked
    # draft or turn an explicit lack of evidence into a request to guess.
    incomplete = _uncovered_sources(question, evidence, answer)
    retry = (answer.get("verification_failed") and not answer["paragraphs"]) or (
        incomplete and answer["paragraphs"] and
        (answer.get("verification_failed") or not answer["missing"])
    )
    if (project is None and called and retry
            and config.get("qa_evidence_review") and not (cancel and cancel.is_set())
            and all(row.get("library") != "public" and not row.get("article_label") for row in evidence)):
        for doc, rev in {(row["document_id"], row["document_revision"]) for row in evidence}:
            if not store.source_available(user, doc, rev):
                raise Forbidden("资料版本或权限已变更，请重新提问")
        try:
            alternative = grounded_answer(
                question, evidence, {**config, "qa_repair": True},
                complete=guarded_completion, splitter=SimpleNamespace(split_text=TextSplitter(800).chunks),
                **kwargs,
            )
        except (ValueError, RuntimeError, OSError):
            alternative = None
        if (alternative and alternative["paragraphs"] and not alternative.get("verification_failed")
                and not _uncovered_sources(question, evidence, alternative)):
            answer = alternative
        elif (structured_review() and all(row.get("library") == "internal" for row in evidence)
              and (gap := reviewed_gap(question, answer, alternative))):
            answer = {"paragraphs": [], "sources": [], "missing": [gap]}
    if (answer["paragraphs"] and not answer["missing"]
            and _uncovered_sources(question, evidence, answer)):
        if all(row.get("qa_datasheet") for row in evidence):
            answer["missing"] = ["部分所问产品缺少可核对的引文，尚无法完成全部产品的对照。"]
        else:
            answer["missing"] = ["未能逐份引用所问文件，尚无法完成跨文件核对。"]
    if (called and structured_review() and config.get("qa_evidence_review")
            and all(row.get("library") == "internal" for row in evidence)):
        if conflicting_obligation(answer["paragraphs"]):
            answer = {"paragraphs": [], "sources": [], "missing": [
                "对同一事项是否需要办理，生成的结论前后矛盾，已隐藏。请核实引用条款的适用条件。"
            ]}
        elif notice := _absence_notice(question, answer):
            answer = notice
        elif gap := echo_gap(question, answer) or unsupported_substitution(question, answer):
            answer = {"paragraphs": [], "sources": [], "missing": [gap]}
        elif gap := omitted_identifier(question, answer):
            answer = {**answer, "missing": [gap]}
    access = {}
    restricted = []
    for row in reviewed:
        did, revision = row["document_id"], row["document_revision"]
        if did in access and access[did][0] != revision:
            raise Forbidden("资料版本或权限已变更，请重新提问")
        if did not in access:
            if not store.source_available(user, did, revision):
                raise Forbidden("资料版本或权限已变更，请重新提问")
            access[did] = [revision, store.can_read_text(user, store.document(did))]
        if not access[did][1]:
            if linked or project is not None:
                raise Forbidden("资料版本或权限已变更，请重新提问")
            if isinstance(evidence, PlanRows) and row["id"] in evidence.sources and len(reviewed) > len(evidence):
                raise Forbidden("资料版本或权限已变更，请重新提问")
            restricted.append(row)
    if project is not None:
        project.check(store, user, cancel)
    # Never forward extra properties supplied by a model or the internal debug payload.
    safe = {"paragraphs": [{"text": p["text"], "evidence_ids": p["evidence_ids"]}
                           for p in answer["paragraphs"]],
            "missing": answer["missing"], "sources": citation_metadata(answer),
            "validity_warnings": answer.get("validity_warnings", []), "source_access": access}
    if restricted:
        restricted_ids = {item["id"] for item in restricted}
        restricted.extend(item for item in answer.get("sent_evidence", [])
                          if item.get("id") in restricted_ids)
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
