"""Run unseen questions against a mixed, isolated copy of authorized enterprise documents.

Inputs are separate JSON files. The documents array contains file (relative to root),
sha256 and optionally classification. Each question may contain ONLY id and question.
This tool never reads the answer key. Do not publish the private output directory.
"""

import argparse
import hashlib
import json
import multiprocessing
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def validate(root, documents, questions):
    if not documents or not questions:
        raise ValueError("需要原件清单和题面")
    ids = set()
    for row in questions:
        if not isinstance(row, dict) or set(row) != {"id", "question"}:
            raise ValueError("题面只能包含 id 和 question，请单独保管答案和来源")
        if not isinstance(row["id"], str) or not re.fullmatch(
            "[A-Za-z0-9_-]{1,60}", row["id"]
        ):
            raise ValueError("请使用字母数字、横线或下划线作为题号")
        if (
            row["id"].casefold() in ids
            or not isinstance(row["question"], str)
            or not row["question"].strip()
        ):
            raise ValueError("重复题号或空问题")
        ids.add(row["id"].casefold())
    paths = []
    for doc in documents:
        path = (root / doc["file"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("资料必须位于授权样本目录内")
        if doc.get("classification", "internal") not in {
            "internal",
            "public_regulation",
        }:
            raise ValueError("资料类型无效")
        if len(doc.get("sha256", "")) != 64:
            raise ValueError("请提前封存每份原件的 SHA-256 指纹")
        paths.append(path)
    return paths


_ATTEMPT_ERRORS = (ValueError, RuntimeError, OSError, KeyError, IndexError, TypeError)


def _ingest(store, user, documents, paths, tmp):
    from safety_report.enterprise_ingest import parse

    ids = []
    for doc, path in zip(documents, paths):
        original = path.read_bytes()
        if hashlib.sha256(original).hexdigest() != doc["sha256"]:
            raise ValueError("原件与封存指纹不符")
        # Parse the exact verified bytes, including in the event of concurrent file edits.
        with tempfile.TemporaryDirectory(dir=tmp) as sample:
            target = Path(sample) / path.name
            target.write_bytes(original)
            chunks = parse(target)
        if not chunks:
            raise ValueError("存在未成功解析的原件")
        did = store.ingest(
            user,
            path.name,
            original,
            chunks,
            classification=doc.get("classification", "internal"),
        )["id"]
        store.approve(user, did)
        ids.append(did)
    return ids


def _staged_search(tmp, key, user, documents, paths, questions, project_scope=False):
    """Exit the worker holding the embedding model before loading the reader."""
    from safety_report.enterprise_store import EnterpriseStore

    store = EnterpriseStore(Path(tmp) / "kb", "internal", key)
    ids = _ingest(store, user, documents, paths, tmp)
    filters = {"ids": ids} if project_scope else None
    attempts = []
    for i, q in enumerate(questions, 1):
        start = time.monotonic()
        try:
            result = store.search(user, q["question"], qa=True, filters=filters)
        except _ATTEMPT_ERRORS as exc:
            result = {"error": type(exc).__name__}
        attempts.append((result, time.monotonic() - start))
        print("retrieved", i, "/", len(questions), flush=True)
    return attempts


def _model_url(port):
    """Use only the local service or a loopback SSH forward."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("本机推理端口必须是 1 到 65535 的整数")
    return f"http://127.0.0.1:{port}/v1"


def run(
    root,
    documents,
    questions,
    output,
    model,
    *,
    stage_retrieval=False,
    port=11434,
    model_timeout=120,
    reader=None,
    project_scope=False,
):
    from safety_report.enterprise_qa import answer_question
    from safety_report.enterprise_server import local_completion
    from safety_report.enterprise_store import EnterpriseStore
    from safety_report.provider import CALL_STATS

    paths = validate(root.resolve(), documents, questions)
    # Only a separate, allowlisted synthetic evaluation runner supplies a reader.
    # The CLI always uses the original private, loopback-only model path.
    complete = reader if reader is not None else local_completion(_model_url(port), model, timeout=model_timeout)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # A comparison runner can load a different checkout in the same process.
    # Record the Python package in use, independent of this tool's location.
    from safety_report import enterprise_qa
    source = Path(enterprise_qa.__file__).resolve().parent
    code = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(source.glob("*.py"))
    }
    digests = {}
    with tempfile.TemporaryDirectory() as tmp:
        key = os.urandom(32)
        store = EnterpriseStore(Path(tmp) / "kb", "internal", key)
        user = store.auth(store.bootstrap()["token"])
        staged = None
        if stage_retrieval:
            # A single short-lived process uses the same approved library, QA
            # code and filters. No retrieval data is reused between versions.
            with multiprocessing.get_context("spawn").Pool(1) as worker:
                staged = worker.apply(
                    _staged_search, (tmp, key, user, documents, paths, questions, project_scope)
                )
        else:
            ids = _ingest(store, user, documents, paths, tmp)
            filters = {"ids": ids} if project_scope else None
        _write(
            output / "plan.json",
            {
                "stage_retrieval": stage_retrieval,
                "project_scope": project_scope,
                "adaptive": os.environ.get("ANSHE_QA_ADAPTIVE") == "1",
                "execution": os.environ.get("ANSHE_QA_EXECUTION") == "1",
                "pack_fields": os.environ.get("ANSHE_QA_PACK_FIELDS") == "1",
                "compact_project": os.environ.get("ANSHE_QA_COMPACT_PROJECT") == "1",
                "rewrite": os.environ.get("ANSHE_QA_REWRITE") == "1",
                "table_view": os.environ.get("ANSHE_QA_TABLE_VIEW") == "1",
                "model": model,
                "local_port": port if reader is None else None,
                **({"reader": "synthetic-api"} if reader is not None else {}),
                "model_timeout": model_timeout,
                "documents": documents,
                "questions": questions,
                "code_sha256": code,
                "rerank_enabled": bool(os.environ.get("ANSHE_QA_RERANK_DIR"))
                or os.environ.get("ANSHE_QA_ENGINE") in ("open", "bge"),
                "engine": os.environ.get("ANSHE_QA_ENGINE", "native"),
                "structured_review": os.environ.get("ANSHE_QA_ENGINE") == "open"
                and os.environ.get("ANSHE_QA_STRUCTURED_REVIEW") == "1",
                "planner_enabled": os.environ.get("ANSHE_QA_ENGINE") == "open"
                and os.environ.get("ANSHE_QA_STRUCTURED_REVIEW") == "1"
                and os.environ.get("ANSHE_QA_PLANNER", "0") == "1",
            },
        )
        for i, q in enumerate(questions, 1):
            start = time.monotonic()
            result = {**q, "mode": "", "hits": []}
            try:
                if staged is None:
                    search = store.search(user, q["question"], qa=True, filters=filters)
                else:
                    search, elapsed = staged[i - 1]
                    result["retrieval_seconds"] = round(elapsed, 3)
                    start -= elapsed
                if "error" in search:
                    result["answer"] = {"error": search["error"]}
                    raise ValueError("staged search failed")
                result["mode"] = search["mode"]
                if "retrieval_trace" in search:
                    result["retrieval_trace"] = search["retrieval_trace"]
                result["warning"] = search.get("warning", "")
                result["hits"] = [
                    {k: hit.get(k) for k in ("id", "source", "locator", "text")}
                    for hit in search["results"]
                ]

                def trace(system, payload, config, *, result=result, **kwargs):
                    # Record every internal model call, including failed repairs.
                    # Keep the first reply for compatibility with single-pass readers.
                    # "stage" distinguishes a proposed program from final answer text.
                    attempt = {
                        "stage": "plan" if config.get("qa_plan_cells") else "answer",
                        "repair": bool(config.get("qa_repair")),
                        "presented": payload["evidence"],
                        **({"reading_task": payload["reading_task"]} if "reading_task" in payload else {}),
                        **({"reading_links": payload["reading_links"]} if "reading_links" in payload else {}),
                        **({"review": payload["review"]} if "review" in payload else {}),
                        "system_sha256": hashlib.sha256(system.encode()).hexdigest(),
                    }
                    result.setdefault("attempts", []).append(attempt)
                    result.setdefault("presented", payload["evidence"])
                    stats = []
                    token = CALL_STATS.set(stats)
                    started = time.monotonic()
                    try:
                        response = complete(system, payload, config, **kwargs)
                    except _ATTEMPT_ERRORS as exc:
                        attempt["error"] = type(exc).__name__
                        raise
                    finally:
                        attempt["seconds"] = round(time.monotonic() - started, 3)
                        CALL_STATS.reset(token)
                        if stats:
                            # Do not store server messages or arbitrary response metadata.
                            attempt["usage"] = [
                                {
                                    key: v for key, v in row.items()
                                    if key in ("prompt_tokens", "completion_tokens", "total_tokens")
                                    and type(v) is int and v >= 0
                                }
                                for row in stats
                            ]
                    attempt["raw"] = response
                    result.setdefault("raw", response)
                    return response

                trace.qa_planning = getattr(complete, "qa_planning", False)
                answer = answer_question(
                    q["question"],
                    search["results"],
                    {},
                    store=store,
                    user=user,
                    complete=trace,
                )
                result["answer"] = {
                    k: answer[k]
                    for k in ("paragraphs", "sources", "missing", "validity_warnings")
                }
            except _ATTEMPT_ERRORS as exc:
                # Retain failed questions in the denominator. No evaluator retries.
                result.setdefault("answer", {"error": type(exc).__name__})
            result["seconds"] = round(time.monotonic() - start, 3)
            path = output / f"case-{i:04d}.json"
            _write(path, result)
            digests[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            print(i, "/", len(questions), result["mode"], result["seconds"], flush=True)
        _write(output / "hashes.json", digests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("root", "documents", "questions", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--port",
        type=int,
        default=11434,
        help="Local model port on 127.0.0.1, including a private SSH forward",
    )
    parser.add_argument(
        "--model-timeout",
        type=int,
        default=120,
        help="Per model call in seconds (1-900), including each repair",
    )
    parser.add_argument(
        "--stage-retrieval",
        action="store_true",
        help="Release the retrieval worker before generation",
    )
    parser.add_argument("--project-scope", action="store_true", help="Select all sealed files as the explicit project")
    args = parser.parse_args()
    os.environ.update(SAFETY_LOCAL_EMBEDDINGS_ONLY="1", HF_HUB_OFFLINE="1")
    run(
        args.root,
        json.loads(args.documents.read_text(encoding="utf-8-sig")),
        json.loads(args.questions.read_text(encoding="utf-8-sig")),
        args.output,
        args.model,
        stage_retrieval=args.stage_retrieval,
        project_scope=args.project_scope,
        port=args.port,
        model_timeout=args.model_timeout,
    )
