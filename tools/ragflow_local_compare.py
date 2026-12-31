"""离线检查环境，或显式对比本机隔离 RAGFlow 与已封存基线的检索来源。"""

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import unicodedata
from contextlib import closing
from functools import partial
from pathlib import Path


class InvalidComparison(Exception):
    """Only fixed, non-sensitive diagnostics may reach the console."""


def require(ok, message):
    if not ok:
        raise InvalidComparison(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def name(value):
    return unicodedata.normalize("NFC", value)


def identifier(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
        "标识无效",
    )
    return value


def baseline(path, limit):
    plan = json.loads((path / "plan.json").read_bytes())
    raw = (path / "hashes.json").read_bytes()
    checks = json.loads(raw)
    docs = {}
    for doc in plan["documents"]:
        key = name(Path(doc["file"]).name)
        require(
            key and key not in docs and re.fullmatch("[a-f0-9]{64}", doc["sha256"]),
            "基线存在同名原件或无有效指纹",
        )
        docs[key] = doc["sha256"]
    requests = {}
    for i, q in enumerate(plan["questions"], 1):
        uid = identifier(q["id"])
        question = q["question"]
        require(
            set(q) == {"id", "question"}
            and isinstance(question, str)
            and question.strip()
            and uid not in requests,
            "基线题面无效",
        )
        file = f"case-{i:04d}.json"
        data = (path / file).read_bytes()
        case = json.loads(data)
        require(
            digest(data) == checks[file] and all(case[k] == q[k] for k in q),
            "基线答卷与题面或指纹不符",
        )
        require(
            all(name(h["source"]) in docs for h in case["hits"]), "基线引用超出清单"
        )
        hits = [
            {"source": name(h["source"]), "locator": h["locator"]}
            for h in case["hits"][:limit]
        ]
        requests[uid] = (question, hits, "error" in case.get("answer", {}))
    require(docs and requests and len(checks) == len(requests), "基线不完整")
    return docs, requests, digest(raw)


def api(port, key, path, query=None, *, original=False):
    # A literal loopback IP with no user-controlled URL, proxies or redirects.
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=60)) as conn:
        conn.request(
            "GET" if query is None else "POST",
            "/api/v1" + path,
            body=None if query is None else json.dumps(query).encode(),
            headers=headers,
        )
        with conn.getresponse() as response:
            require(response.status == 200, "HTTP 返回失败，已拒绝重定向或错误响应")
            if original:
                return hashlib.file_digest(response, "sha256").hexdigest()
            data = json.load(response)
            require(
                data.get("code") == 0 and isinstance(data.get("data"), dict),
                "RAGFlow 未返回成功数据",
            )
            return data["data"]


def inventory(call, dataset, docs):
    prefix = f"/datasets/{identifier(dataset)}/documents"
    result = call(f"{prefix}?page=1&page_size={len(docs) + 1}")
    require(
        len(result["docs"]) == result["total"] == len(docs),
        "专库文件数量不符或列表截断",
    )
    indexed = {}
    for row in result["docs"]:
        uid, title = identifier(row["id"]), name(row["name"])
        require(
            row["dataset_id"] == dataset
            and title in docs
            and uid not in indexed
            and title not in indexed.values(),
            "专库文件名、ID 或归属不一致",
        )
        status = row.get("ingestion_status", row.get("run"))
        require(
            str(status) in ("DONE", "3") and row["chunk_count"] > 0,
            "文档尚未完成解析或没有分片",
        )
        indexed[uid] = title
    for uid, title in indexed.items():
        require(
            call(f"{prefix}/{uid}", original=True) == docs[title],
            "专库原件 SHA-256 不匹配",
        )
    return indexed


def source_hit(hit, dataset, indexed):
    uid = hit["document_id"]
    require(
        hit["dataset_id"] == dataset and uid in indexed, "检索结果超出专库或原件范围"
    )
    title = indexed[uid]
    for field in ("document_keyword", "document_name"):
        if field in hit:
            require(name(hit[field]) == title, "结果文档名称与 ID 不符")
    # Retain numeric coordinates exactly, without assuming a page numbering convention.
    positions = [
        p
        for p in hit.get("positions") or []
        if isinstance(p, list) and all(type(n) in (int, float) for n in p)
    ]
    return {"source": title, "chunk_id": identifier(hit["id"]), "positions": positions}


def compare(path, limit, dataset, call):
    docs, requests, fingerprint = baseline(path, limit)
    indexed = inventory(call, dataset, docs)
    rows = []
    for uid, (question, base, error) in requests.items():
        data = call(
            "/retrieval",
            {
                "question": question,
                "dataset_ids": [dataset],
                "document_ids": list(indexed),
                "page": 1,
                "page_size": limit,
                "include_knowledge_compilation": False,
            },
        )
        require(isinstance(data["chunks"], list), "检索返回格式错误")
        hits = [source_hit(c, dataset, indexed) for c in data["chunks"]][:limit]
        shared = {h["source"] for h in base} & {h["source"] for h in hits}
        rows.append(
            {
                "id": uid,
                "baseline": base,
                "baseline_answer_error": error,
                "ragflow": hits,
                "common_sources": sorted(shared),
            }
        )
    return {
        "mode": "retrieval_only",
        "top_n": limit,
        "baseline_sha256": fingerprint,
        "documents": docs,
        "total": len(rows),
        "with_common_source": sum(bool(r["common_sources"]) for r in rows),
        "empty_ragflow": sum(not r["ragflow"] for r in rows),
        "cases": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-local",
        action="store_true",
        help="确认专库、模型与服务均已在本机隔离后执行",
    )
    parser.add_argument("--port", type=int, default=9380)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--top", type=int, default=8)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    key = os.getenv("RAGFLOW_API_KEY", "")
    dataset = os.getenv("RAGFLOW_DATASET_ID", "")
    if not args.run_local:
        conditions = {
            "mode": "offline",
            "connected": False,
            "port": args.port,
            "container_cli": bool(shutil.which("docker") or shutil.which("podman")),
            "api_key_set": bool(key),
            "dataset_id_set": bool(dataset),
        }
        print(json.dumps(conditions))
        return 0
    try:
        require(
            args.baseline and args.output and not args.output.exists(),
            "请指定基线目录与未使用的输出文件路径",
        )
        require(
            1 <= args.port <= 65535 and 1 <= args.top <= 64, "端口或返回条数超出范围"
        )
        require(
            dataset and re.fullmatch(r"[!-~]+", key), "未配置专用数据集 ID 或本机令牌"
        )

        call = partial(api, args.port, key)
        result = compare(args.baseline, args.top, dataset, call)
        report = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        require(json.dumps(key)[1:-1] not in report, "报告字段包含敏感值")
        with open(
            args.output,
            "x",
            encoding="utf-8",
            opener=lambda p, flags: os.open(p, flags, 0o600),
        ) as out:
            out.write(report)
        print(f"已完成 {result['total']} 题的检索来源对照。")
        return 0
    except InvalidComparison as exc:
        print(f"未完成检索对照。{exc}", file=sys.stderr)
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        http.client.HTTPException,
    ):
        print("未完成检索对照。请核对基线、输出路径和本机服务。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
