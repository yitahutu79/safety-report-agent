"""Run one local reader on a frozen internal Office QA retrieval set.

Use the isolated enterprise interpreter. This is a model comparison on known
questions, not a blind evaluation. No scores or prior replies enter inference.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2).encode()
    with path.open("xb") as stream:
        stream.write(raw)
    return _digest(raw)


def _reference(folder, engine):
    plan = _read(folder / "plan.json")
    expected = _read(folder / "hashes.json")
    names = [f"case-{i:04}.json" for i in range(1, len(plan["questions"]) + 1)]
    if (
        not names
        or not plan["documents"]
        or not plan["code_sha256"]
        or len({q["id"] for q in plan["questions"]}) != len(names)
        or set(names) != set(expected)
        or set(names) != {p.name for p in folder.glob("case-*.json")}
    ):
        raise ValueError("原答卷不完整")
    if (
        plan.get("engine") != "open"
        or plan.get("structured_review")
        or any(
            d.get("classification", "internal") != "internal" for d in plan["documents"]
        )
    ):
        raise ValueError("只接受已冻结的内部 open 检索组")
    if len({Path(d["file"]).name for d in plan["documents"]}) != len(plan["documents"]):
        raise ValueError("同名原件无法区分")
    if plan["code_sha256"] != {
        p.name: _digest(p.read_bytes()) for p in (engine / "safety_report").glob("*.py")
    }:
        raise ValueError("程序快照指纹不符")
    cases = []
    for question, name in zip(plan["questions"], names, strict=True):
        raw = (folder / name).read_bytes()
        if _digest(raw) != expected[name]:
            raise ValueError(f"{name} 答卷指纹不符")
        data = json.loads(raw)
        if (
            set(question) != {"id", "question"}
            or any(data[k] != v for k, v in question.items())
            or not data.get("attempts")
            or data["attempts"][0]["repair"]
            or not data["hits"]
            or data["presented"] != data["attempts"][0]["presented"]
        ):
            raise ValueError(f"{name} 没有完整的首轮问答记录")
        cases.append(
            {
                **question,
                "hits": data["hits"],
                "attempts": [
                    {k: a[k] for k in ("repair", "system_sha256", "presented")}
                    for a in data["attempts"]
                ],
                "balanced": data.get("retrieval_trace", {}).get("balanced_sources", 0),
            }
        )
    return plan, cases


def _load_library(corpus, plan, store, user, tmp):
    from safety_report.enterprise_ingest import parse, qa_context
    from safety_report.qa_docling import apply_docling_context

    chunks = []
    root = corpus.resolve()
    for doc in plan["documents"]:
        path = (root / doc["file"]).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() not in (
            ".docx",
            ".xlsx",
        ):
            raise ValueError("仅支持范围内的 Office 原件")
        blob = path.read_bytes()
        if _digest(blob) != doc["sha256"]:
            raise ValueError("原件指纹不符")
        local = tmp / path.name
        with local.open("xb") as f:
            f.write(blob)
        did = store.ingest(
            user, path.name, blob, parse(local), classification="internal"
        )["id"]
        store.approve(user, did)
        if not store.source_available(user, did, 1):
            raise ValueError("原件未通过审批")
        native = store.revision(user, did, 1)
        shaped = qa_context([dict(c, id=f"{did}:1:{i}") for i, c in enumerate(native)])
        for row in shaped:
            chunks.append(
                dict(
                    row,
                    source=path.name,
                    sha256=doc["sha256"],
                    document_revision=1,
                    document_id=did,
                    library="internal",
                    source_url="",
                    validity_status="unknown",
                    applicability="",
                    corpus="project",
                )
            )
    return apply_docling_context(chunks)


def _map_ids(cases, chunks):
    by_position = {(row["source"], row["id"].split(":")[-1]): row for row in chunks}
    if len(by_position) != len(chunks):
        raise ValueError("原文定位重复")
    mapping = {}
    old_docs = {}
    for case in cases:
        rows = []
        for hit in case["hits"]:
            old = hit["id"]
            m = re.fullmatch(r"([a-f0-9]{32}):1:(0|[1-9][0-9]*)", old)
            item = by_position.get((hit["source"], m[2])) if m else None
            if (
                not item
                or item["locator"] != hit["locator"]
                or item["text"] != hit["text"]
                or old_docs.setdefault(m[1], item["document_id"]) != item["document_id"]
                or mapping.setdefault(old, item["id"]) != item["id"]
            ):
                raise ValueError(f"{case['id']} 命中位置或原文不一致")
            rows.append(item)
        allowed = {r["id"] for r in rows}
        if len(allowed) != len(rows):
            raise ValueError("重复检索记录")
        for a in case["attempts"]:
            for item in a["presented"]:
                if mapping.get(item["id"]) not in allowed:
                    raise ValueError("送入模型的资料超出命中范围")
                item["id"] = mapping[item["id"]]
        case["rows"] = rows
    if len(set(old_docs.values())) != len(old_docs):
        raise ValueError("多版本冲突")


class _Captured(Exception):
    """Abort before invoking any inference provider."""


def _assert_payload(case, system, payload, repair):
    if payload.get("question") != case["question"] or set(payload) != {
        "question",
        "evidence",
    }:
        raise ValueError("题面不符")
    attempts = case["attempts"]
    target = next((a for a in attempts if a["repair"] == repair), None)
    if target is None and not repair:
        raise ValueError("首轮记录缺失")
    if target is not None and target["system_sha256"] != _digest(system.encode()):
        raise ValueError(f"{case['id']} 提示词指纹不一致")
    expected = (target or attempts[0])["presented"]
    # Named-file anchors are ephemeral retrieval metadata. They can change
    # the order of packed records without changing any of their contents.
    # Recover only that order, never insert missing or previously unseen text.
    if case["balanced"]:
        new = {item["id"]: item for item in payload["evidence"]}
        order = [item["id"] for item in expected]
        if (
            set(new) != set(order)
            or len(new) != len(order)
            or len(new) != len(payload["evidence"])
        ):
            raise ValueError(f"{case['id']} 送入证据集合不一致")
        payload = {**payload, "evidence": [new[uid] for uid in order]}
    if json.dumps(payload["evidence"], ensure_ascii=False) != json.dumps(
        expected, ensure_ascii=False
    ):
        raise ValueError(f"{case['id']} 送入证据不一致")
    return payload


def _ask(case, store, user, complete):
    from safety_report.enterprise_qa import answer_question

    return answer_question(
        case["question"], case["rows"], {}, store=store, user=user, complete=complete
    )


def _verify(case, store, user):
    def check(system, payload, config, **_):
        _assert_payload(case, system, payload, False)
        raise _Captured

    try:
        _ask(case, store, user, check)
    except _Captured:
        return
    raise ValueError("原题未进入推理")


def _generate(case, store, user, complete):
    result = {
        "id": case["id"],
        "question": case["question"],
        "mode": "fixed_evidence",
        "hits": [
            {k: r[k] for k in ("id", "source", "locator", "text")} for r in case["rows"]
        ],
        "retrieval_seconds": 0,
        "retrieval_trace": {"engine": "open", "fixed_evidence": True},
        "attempts": [],
    }

    def trace(system, payload, config, **kwargs):
        repair = bool(config.get("qa_repair"))
        payload = _assert_payload(case, system, payload, repair)
        attempt = {
            "repair": repair,
            "system_sha256": _digest(system.encode()),
            "presented": payload["evidence"],
        }
        result["attempts"].append(attempt)
        result.setdefault("presented", payload["evidence"])
        start = time.monotonic()
        try:
            answer = complete(system, payload, config, **kwargs)
        except (
            ValueError,
            RuntimeError,
            OSError,
            KeyError,
            IndexError,
            TypeError,
        ) as exc:
            attempt["error"] = type(exc).__name__
            raise
        finally:
            attempt["seconds"] = round(time.monotonic() - start, 3)
        attempt["raw"] = answer
        result.setdefault("raw", answer)
        return answer

    begin = time.monotonic()
    try:
        answer = _ask(case, store, user, trace)
        result["answer"] = {
            k: answer[k]
            for k in ("paragraphs", "sources", "missing", "validity_warnings")
        }
    except (ValueError, RuntimeError, OSError, KeyError, IndexError, TypeError) as exc:
        result["answer"] = {"error": type(exc).__name__}
    result["seconds"] = round(time.monotonic() - begin, 3)
    return result


def run(args):
    engine = args.engine_root.resolve()
    plan, cases = _reference(args.reference, engine)
    os.environ.update(
        ANSHE_QA_ENGINE="open",
        HF_HUB_OFFLINE="1",
        HAYSTACK_TELEMETRY_ENABLED="false",
        SAFETY_LOCAL_EMBEDDINGS_ONLY="1",
    )
    os.environ.pop("ANSHE_QA_RERANK_DIR", None)
    os.environ.pop("ANSHE_QA_STRUCTURED_REVIEW", None)
    sys.path.insert(0, str(engine))
    from safety_report.enterprise_server import local_completion
    from safety_report.enterprise_store import EnterpriseStore

    if not Path(sys.modules["safety_report"].__file__).resolve().is_relative_to(engine):
        raise ValueError("程序快照未生效，请使用新进程")
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        store = EnterpriseStore(tmp / "kb", "internal", os.urandom(32))
        user = store.auth(store.bootstrap()["token"])
        chunks = _load_library(args.corpus, plan, store, user, tmp)
        _map_ids(cases, chunks)
        for case in cases:
            _verify(case, store, user)
        print("verified", len(cases), flush=True)
        if args.verify_only:
            return
        complete = local_completion(f"http://127.0.0.1:{args.port}/v1", args.model)
        out = args.output
        out.mkdir(parents=True, mode=0o700, exist_ok=False)
        _write(
            out / "plan.json",
            dict(
                plan,
                model=args.model,
                fixed_evidence=True,
                reference_model=plan["model"],
                reference_hashes_sha256=_digest(
                    (args.reference / "hashes.json").read_bytes()
                ),
            ),
        )
        checks = {}
        for i, case in enumerate(cases, 1):
            record = _generate(case, store, user, complete)
            filename = f"case-{i:04d}.json"
            checks[filename] = _write(out / filename, record)
            print(
                i,
                "/",
                len(cases),
                record["answer"].get("error", "ok"),
                record["seconds"],
                flush=True,
            )
        _write(out / "hashes.json", checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("reference", "engine-root", "corpus"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--model")
    args = parser.parse_args()
    if not args.verify_only and (
        not args.output
        or not args.model
        or not args.port
        or not 1 <= args.port <= 65535
    ):
        parser.error("推理需要 --output --model --port")
    os.umask(0o077)
    run(args)


if __name__ == "__main__":
    main()
