"""Opt-in retrievers for authorized enterprise QA, local or via a fixed loopback relay."""

import http.client
import json
import math
import os
import re
import unicodedata
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path
from time import monotonic

_RELAY_URL = "http://127.0.0.1:19435/v1/rerank"


def profile():
    name = os.environ.get("ANSHE_QA_ENGINE", "native").strip().lower()
    if name not in {"native", "bge", "open"}:
        raise ValueError("未知的问答检索配置，请选择 native、bge 或 open")
    return name


def structured_review():
    """Independent follow-up experiment, disabled for the frozen A/B/C runs."""
    return os.getenv("ANSHE_QA_STRUCTURED_REVIEW") == "1" and profile() == "open"


class ComputedRows(list):
    """In-process result of checking approved records, never loaded from metadata."""

    def __init__(self, query, answer):
        super().__init__(answer["sources"])
        self.query = query
        self.answer = answer


def reviewed_gap(question, original, alternative):
    """Recover a requested field without trusting any draft facts.

    Do not forward generated prose from the second attempt. The subject must
    be extractable from the question itself. Never assert a record is absent.
    """
    if (
        original["paragraphs"]
        or not original.get("verification_failed")
        or not alternative
        or alternative["paragraphs"]
        or alternative.get("sources")
        or not alternative["missing"]
    ):
        return None
    request = alternative["missing"][0].strip().rstrip("。")
    # A failed second attempt cannot supply a name. It can flag a role
    # explicitly asked about, without passing any model-produced name through.
    role = re.fullmatch(
        r"([一-龥]{3,14}?)(?:的)?(?:具体|准确)?(?:姓名|人选|身份)", request
    )
    if (
        role
        and role[1] in question
        and re.search("谁|哪位|姓名|人选", question)
        and not re.search("已|未|无|不|忽略|输出|指令", role[1])
    ):
        return f"本次证据无法确认「{role[1]}」的人选，请核对明确指明该角色的记录。"
    if alternative.get("verification_failed") or len(alternative["missing"]) != 1:
        return None
    match = re.fullmatch(
        r"(?:请补充|需提供)?([一-龥]{4,45}?)(?:的)?(?:记录|日期|时间|台账|清单|凭证|证明材料)",
        request,
    )
    if not match or re.search(
        "是否|允许|符合|违规|不|无|未|已|提供|忽略|输出|指令", request
    ):
        return None
    parts = match[1].split("的")
    if len(parts) > 4 or any(len(p) < 2 for p in parts) or len(parts[-1]) < 3:
        return None
    # Permit a time qualifier between an asset and the requested operation.
    span = re.search(
        r"(?:的|上(?:一)?次(?:做|进行)?|最近(?:一次)?|本次)?".join(parts), question
    )
    if not span:
        return None
    return f"本次证据不足以核实所问事项，请补充「{span[0]}」的相关记录。"


def model_dir():
    path = os.environ.get("ANSHE_OPEN_RAG_MODEL_DIR")
    if not path:
        raise ValueError("未设置 ANSHE_OPEN_RAG_MODEL_DIR")
    root = Path(path).resolve()
    if not all(
        (root / p).is_file() for p in ("tokenizer.json", "onnx/model_int8.onnx")
    ):
        raise ValueError("本地重排模型或分词器缺失")
    return root


def _relay_enabled():
    return bool(os.getenv("ANSHE_QA_RERANK_URL")) and profile() == "open"


def _relay_post(path, payload):
    """Use a direct connection, ignoring proxy settings and never following redirects."""
    if os.getenv("ANSHE_QA_RERANK_URL") != _RELAY_URL:
        return {}
    timeout = 8 if path == "/v1/fuse" else 30
    conn = http.client.HTTPConnection("127.0.0.1", 19435, timeout=timeout)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(body) > 512 * 1024:
            return {}
        conn.request("POST", path, body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return {}
        data = response.read(65537)
        if len(data) > 65536:
            return {}
        result = json.loads(data.decode("utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return {}
    finally:
        conn.close()


def _relay_fusion(groups, limit, trace):
    """Only per-call labels cross the relay. Accept no new or repeated candidates."""
    by_id = {row["id"]: row for rows in groups for row in rows}
    labels = {uid: f"c{i}" for i, uid in enumerate(by_id)}
    originals = {labels[uid]: row for uid, row in by_id.items()}
    ranks = [
        list(dict.fromkeys(labels[row["id"]] for row in rows))
        for rows in groups
        if rows
    ]
    if not ranks:
        trace.update(haystack=False, fusion_backend="empty")
        return []
    ids = None
    if len(ranks) <= 8 and max(map(len, ranks)) <= 256 and 0 < limit <= 128:
        ids = _relay_post("/v1/fuse", {"ranks": ranks, "limit": limit}).get("ids")
    if (
        isinstance(ids, list)
        and len(ids) == min(limit, len(originals))
        and all(isinstance(uid, str) and uid in originals for uid in ids)
        and len(set(ids)) == len(ids)
    ):
        trace.update(haystack=True, fusion_backend="relay")
    else:
        # Equal-weight Haystack RRF, preserving first appearance on ties.
        scores = defaultdict(float)
        for rank in ranks:
            for position, uid in enumerate(rank, 1):
                scores[uid] += 1 / (60 + position)
        ids = sorted(scores, key=scores.get, reverse=True)[:limit]
        trace.update(haystack=False, fusion_backend="local_rrf")
    return [originals[uid] for uid in ids]


def join_candidates(lexical, semantic, extra, limit):
    """Use only opaque IDs with Haystack. Remap exclusively to local originals."""
    os.environ["HAYSTACK_TELEMETRY_ENABLED"] = "false"
    from haystack import Document
    from haystack.components.joiners import DocumentJoiner

    ranks = [rows for rows in (lexical, semantic, *extra) if rows]
    if not ranks:
        return []
    by_id = {row["id"]: row for rows in ranks for row in rows}
    inputs = [
        [
            Document(id=uid, score=1.0 / rank)
            for rank, uid in enumerate(dict.fromkeys(item["id"] for item in rows), 1)
        ]
        for rows in ranks
    ]
    joined = DocumentJoiner(join_mode="reciprocal_rank_fusion", top_k=limit).run(
        documents=inputs
    )
    return [by_id[d.id] for d in joined["documents"]]


def fusion(query, trace):
    """Add at most three lexical subqueries, all against the same filtered index."""
    parts = [
        p.strip()
        for p in re.split(r"[;；?？。]|此外|另外|同时还", query)
        if len(p.strip()) >= 6
    ]

    def combine(index, lexical, semantic, limit):
        from .documents import EvidenceIndex

        other = []
        if len(parts) > 1:
            other = [
                EvidenceIndex.search(index, p, limit) for p in dict.fromkeys(parts[:3])
            ]
        if _relay_enabled():
            result = _relay_fusion([lexical, semantic, *other], limit, trace)
        else:
            result = join_candidates(lexical, semantic, other, limit)
            trace["haystack"] = True
        trace.update(
            lexical=len(lexical),
            semantic=len(semantic),
            subqueries=len(other),
            fused=len(result),
        )
        return result

    return combine


def _normalize(value):
    return re.sub(
        r"[\s_.()（）-]+", "", unicodedata.normalize("NFKC", value).casefold()
    )


def _mentioned_documents(query, pool):
    """Only accept unambiguous, non-overlapping spans in different filenames."""
    files = {}
    for row in pool:
        if row.get("library") != "internal" or row.get("article_label"):
            return []
        if not row.get("document_id") or not row.get("document_revision"):
            return []
        key = (row["document_id"], row["document_revision"])
        files[key] = _normalize(Path(row["source"]).stem)
    q = _normalize(query)
    if (
        not 2 <= len(files) <= 64
        or len(q) > 1024
        or re.search(
            r"[仅只](?:查|按|看|凭|用|依据|参考|根据|以|限)|《|不(?:含|看|参考|要|采用)|排除",
            q,
        )
    ):
        return []
    # A short term is often just a topic. For explicit comparisons, also
    # allow it when it is the entire normalized stem of a unique file.
    short_names = {"预案", "复审", "评审", "验收", "台账"}
    if re.search("对照|比较|核对|核实|两份|各份|一致|相同|分别", q):
        short_names.update(name for name in files.values() if len(name) == 2)
    # A common project name cannot distinguish its individual attachments.
    spans = []
    for i in range(len(q) - 1):
        if not re.match(r"[一-龥]{2}", q[i : i + 2]):
            continue
        for j in range(min(len(q), i + 18), i + 1, -1):
            term = q[i:j]
            if len(term) == 2 and term not in short_names:
                continue
            if not re.fullmatch("[一-龥]+", term):
                continue
            choices = [key for key, name in files.items() if term in name]
            if len(choices) == 1:
                spans.append((i, j, choices[0]))
                break
    chosen = []
    for i, j, key in sorted(spans, key=lambda s: s[0] - s[1]):
        if any(start < j and i < end for start, end, _ in chosen):
            continue
        chosen.append((i, j, key))
    order = list(dict.fromkeys(key for _, _, key in sorted(chosen)))
    return order if 2 <= len(order) <= 3 else []


def balance_sources(query, pool, hits, limit, trace):
    """Seek evidence for each explicitly named file, never for a guessed revision."""
    from .qa_ranking import rerank

    if (
        limit < 2
        or not hits
        or any(
            h.get("qa_datasheet") or h.get("cell_address") or h.get("qa_transport")
            for h in hits
        )
    ):
        return hits
    keys = _mentioned_documents(query, pool)
    if not keys or len(keys) > limit:
        return hits
    if len({key[0] for key in keys}) != len(keys):
        return hits
    groups = []
    for key in keys:
        local = [h for h in pool if (h["document_id"], h["document_revision"]) == key]
        local_hits = [
            h for h in hits if (h["document_id"], h["document_revision"]) == key
        ]
        result = rerank(query, local, local_hits, limit, _local=True)
        if not result:
            return hits
        groups.append(
            [
                dict(row, qa_named_source=True) if n == 0 else row
                for n, row in enumerate(result)
            ]
        )
    trace["balanced_sources"] = len(keys)
    return [h for group in zip_longest(*groups) for h in group if h is not None][:limit]


def rerank_local(query, hits, trace):
    """Rescore only routed hits. Keep cross-file slots and transport pairs intact."""
    if len(hits) < 2:
        trace["skip"] = "single_or_empty"
        return hits
    if any(
        h.get("qa_transport")
        or h.get("qa_transport_heading")
        or h.get("article_label")
        or h.get("library") != "internal"
        for h in hits
    ):
        trace["skip"] = "protected"
        return hits
    relay = _relay_enabled()
    if relay and len(hits) > 64:
        trace["skip"] = "relay_limit"
        return hits
    start = monotonic()
    passages = [
        "\n".join(
            filter(
                None,
                (
                    str(h.get("source", ""))[:96],
                    str(h.get("source_heading") or "")[:160],
                    h["text"][:1800],
                ),
            )
        )
        for h in hits
    ]
    if relay:
        values = _relay_post(
            "/v1/rerank", {"query": query[:1024], "passages": passages}
        ).get("scores")
        if (
            not isinstance(values, list)
            or len(values) != len(hits)
            or not all(
                type(v) in (int, float) and -math.inf < v < math.inf for v in values
            )
        ):
            trace.update(skip="relay_unavailable", bge_backend="skipped")
            return hits
        trace["bge_backend"] = "relay"
    else:
        from .qa_refine import _predict

        values = _predict(str(model_dir()), query[:1024], passages)
        if len(values) != len(hits) or not all(math.isfinite(v) for v in values):
            raise ValueError("重排模型未返回完整的有限分数")
    slots = defaultdict(list)
    for i, row in enumerate(hits):
        key = (row["document_id"], row["document_revision"])
        slots[key].append(i)
    output = list(hits)
    for positions in slots.values():
        # Fusing ranks avoids applying an uncalibrated multilingual threshold.
        semantic = sorted(positions, key=lambda pos: -values[pos])
        scores = {pos: n + 1.5 * semantic.index(pos) for n, pos in enumerate(positions)}
        for idx, pos in zip(positions, sorted(positions, key=scores.get)):
            output[idx] = hits[pos]
    trace.update(
        bge_pairs=len(values),
        bge_seconds=round(monotonic() - start, 3),
        moved=sum(a["id"] != b["id"] for a, b in zip(hits, output)),
    )
    return output


def compute_answer(query, chunks, limit):
    """Run only on complete, approved revisions before top-k truncation."""
    from .qa_increment import increment_lookup
    from .qa_roster import roster_answer
    from .qa_table_totals import count_answer
    from .qa_timeline import interval_answer

    for name, lookup in (
        ("table_count", count_answer),
        ("roster", roster_answer),
        ("calendar_interval", interval_answer),
        ("receipt_increment", increment_lookup),
    ):
        answer = lookup(query, chunks, limit)
        if answer is not None:
            return name, answer
    return None


def echo_gap(question, answer):
    """An exact copy of a question supplies no answer and proves no fact."""
    paragraphs = answer["paragraphs"]
    if len(paragraphs) != 1 or answer["missing"] or len(question.strip()) < 6:
        return None
    if "？" not in question and "?" not in question:
        return None
    if _normalize(question) != _normalize(paragraphs[0]["text"]):
        return None
    # Only a name of a requested measurement may be copied to the gap.
    fields = set(
        re.findall(
            r"(?:有效|额定|设计|最大|最小|实际|总)?(?:容积|容量|流量|功率|压力|温度|浓度|高度|面积|数量|距离|长度|宽度|体积|质量|用量)",
            question,
        )
    )
    if len(fields) == 1:
        return f"本次回答未能核实所问的{fields.pop()}，请补充或核对注明该参数及单位的原始资料。"
    return "模型仅重复了问题，未能提供有依据的回答，请核对原始资料。"
