"""Opt-in reader for a sealed synthetic benchmark. Never register in the service.

The runner must verify the synthetic file and question digests before providing
the allowlists. A filename alone cannot establish the origin of a passage.
"""

import hashlib
import json
import re
import threading
import time

from safety_report import provider
from safety_report.qa_intent import operations
from safety_report.qa_plan_rows import MAX_CELLS
from safety_report.qa_program import MAX_FIELDS, MAX_STEPS

_ENDPOINT = "https://api.deepseek.com"
_MODEL = "deepseek-v4-pro"
_PLAN = """
只返回 JSON 对象。示例 {"action":"answer","fields":["F1"],"steps":[]}。
每步格式为 {"op":"sum","args":["F1","F2"]}，只能使用本题允许的运算。
不能完整表达时返回 {"action":"defer","fields":[],"steps":[]}。"""
_ANSWER = """
严格只回答问题所要求的范围。仅输出 JSON 对象，格式示例
{"paragraphs":[{"text":"由证据支持的事实","evidence_ids":["E1"]}],"missing":[]}。
一段只写一个事实。只引用本题的 E 编号，不把编号写进正文。
资料不足时在 missing 中逐项写明不能确认的具体信息，不猜测。"""


def _short(value, limit):
    return type(value) is str and 0 < len(value) <= limit and bool(value.strip())


def _payload(payload, questions, sources, *, full_context=False):
    if not isinstance(payload, dict) or not payload:
        raise ValueError("无效测试输入")
    q, rows = payload.get("question"), payload.get("evidence")
    if not _short(q, 500) or q not in questions:
        raise ValueError("问题不在本次封存范围内")
    if not isinstance(rows, list) or not 1 <= len(rows) <= (48 if full_context else 12):
        raise ValueError("测试证据数量异常")
    kept, aliases = [], {}
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not all(
            _short(row.get(k), size)
            for k, size in (
                ("id", 256),
                ("source", 256),
                ("locator", 160),
                ("text", 2400),
            )
        ):
            raise ValueError("测试证据格式异常")
        if row["source"] not in sources or not re.fullmatch(
            r"body\[[0-9]+\]", row["locator"]
        ):
            raise ValueError("来源不在封存的 Word 资料范围内")
        label = f"E{i}"
        aliases[label] = row["id"]
        kept.append({"id": label, **{k: row[k] for k in ("source", "locator", "text")}})
        if "table_note" in row:
            note = row["table_note"]
            if (
                not isinstance(note, dict)
                or not _short(note.get("text"), 160)
                or note.get("locator") != f"body[{int(row['locator'][5:-1]) + 1}]"
            ):
                raise ValueError("表格说明位置无效")
            kept[-1]["table_note"] = {k: note[k] for k in ("locator", "text")}
    message = {"question": q}
    if "reading_task" in payload:
        from safety_report.qa_reader_view import reading_task

        task = reading_task(q)
        if not full_context or not task or payload["reading_task"] != task:
            raise ValueError("核对清单与封存题面不符")
        message["reading_task"] = task
    message["evidence"] = kept
    if "reading_links" in payload:
        from safety_report.qa_field_binding import lookup_paths
        from safety_report.qa_reader_view import reading_links
        links = reading_links(q, kept)
        if payload["reading_links"] != links and full_context:
            links = lookup_paths(q, kept)
        if "reading_task" not in message or not links or payload["reading_links"] != links:
            raise ValueError("关联字段与可见证据不符")
        message["reading_links"] = links
    text = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 6500:
        raise ValueError("测试输入超限")
    return text, aliases


def _refs(items, allowed, limit):
    return (
        isinstance(items, list)
        and len(items) <= limit
        and all(isinstance(v, str) and v in allowed for v in items)
    )


def _plan(obj, cells, question):
    fields = {f"F{i}" for i in range(1, cells + 1)}
    if set(obj) != {"action", "fields", "steps"} or obj["action"] not in (
        "answer",
        "defer",
    ):
        raise ValueError
    if not _refs(obj["fields"], fields, MAX_FIELDS):
        raise ValueError
    steps = obj["steps"]
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise ValueError
    if obj["action"] == "defer" and (steps or obj["fields"]):
        raise ValueError
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict) or set(step) != {"op", "args"}:
            raise ValueError
        if (
            step["op"] not in operations(question)
            or not _refs(step["args"], fields, 8)
            or len(step["args"]) < 2
        ):
            raise ValueError
        fields.add(f"S{i}")
    return obj


def _answer(obj, aliases):
    if set(obj) != {"paragraphs", "missing"}:
        raise ValueError
    paragraphs, missing = obj["paragraphs"], obj["missing"]
    if (
        not isinstance(missing, list)
        or len(missing) > 12
        or not all(_short(x, 500) for x in missing)
    ):
        raise ValueError
    if not isinstance(paragraphs, list) or len(paragraphs) > 10:
        raise ValueError
    for p in paragraphs:
        if (
            not isinstance(p, dict)
            or set(p) != {"text", "evidence_ids"}
            or not _short(p["text"], 500)
        ):
            raise ValueError
        refs = p["evidence_ids"]
        if not refs or not _refs(refs, aliases, 12):
            raise ValueError
        p["evidence_ids"] = list(dict.fromkeys(aliases[v] for v in refs))
        label = "(?:" + "|".join(map(re.escape, refs)) + ")"
        group = label + r"(?:\s*[,，、]\s*" + label + ")*"
        p["text"] = re.sub(
            r"[（(\[【]\s*(?:证据|来源|引用)?\s*[:：]?\s*" + group + r"\s*[）)\]】]",
            "",
            p["text"],
        ).strip()
        if not p["text"]:
            raise ValueError
    return obj


def build_reader(
    config, questions, sources, *, timeout=180, max_calls=36, full_context=False, reasoning=False,
    review_reasoning=False,
):
    """Only caller-verified synthetic inputs are eligible. No fallback target."""
    if (
        not isinstance(config, dict)
        or config.get("provider") != "deepseek"
        or config.get("base_url") not in (_ENDPOINT, _ENDPOINT + "/")
        or config.get("model") != _MODEL
        or config.get("private_qa")
        or not _short(config.get("api_key"), 1000)
        or not config["api_key"].isascii()
        or not config["api_key"].isprintable()
        or type(timeout) is not int
        or not 1 <= timeout <= 900
        or type(max_calls) is not int
        or max_calls < 1
        or type(reasoning) is not bool
        or type(review_reasoning) is not bool
        or (review_reasoning and (not full_context or reasoning))
    ):
        raise ValueError("在线合成评测的供应商、模型、凭据或预算无效")
    if not all(
        isinstance(x, (set, frozenset, tuple, list)) and x for x in (questions, sources)
    ):
        raise ValueError("缺少测试范围")
    if not all(_short(q, 500) for q in questions) or not all(
        _short(s, 256) and re.fullmatch(r"[^/\\]+[.]docx", s, re.IGNORECASE)
        for s in sources
    ):
        raise ValueError("封存清单格式异常")
    questions, sources = frozenset(questions), frozenset(sources)
    endpoint = {k: config[k] for k in ("provider", "base_url", "model", "api_key")}
    lock, audit = threading.Lock(), []
    count, halted = 0, False
    last_answer = None

    def complete(system, payload, config, **kw):
        nonlocal count, halted, last_answer
        if (
            not _short(system, 6000)
            or not isinstance(config, dict)
            or config.get("private_qa")
        ):
            raise ValueError("无效测试请求")
        text, aliases = _payload(payload, questions, sources, full_context=full_context)
        fingerprint = hashlib.sha256(text.encode()).digest()
        previous = None
        if "review" in payload:
            from safety_report.qa_execution_review import check_review

            with lock:
                previous = last_answer
            if (not full_context or not config.get("qa_repair") or config.get("qa_plan_cells")
                    or not previous or previous[0] != fingerprint):
                raise ValueError("复核请求与已封存输入不符")
            check_review(payload["review"], previous[1])
            text = json.dumps({**json.loads(text), "review":payload["review"]},
                              ensure_ascii=False, separators=(",", ":"))
            if len(text)>6500:
                raise ValueError("复核输入超限")
        cells = config.get("qa_plan_cells")
        if cells is not None and (
            type(cells) is not int or not 1 <= cells <= MAX_CELLS
        ):
            raise ValueError("无效规划请求")
        event = kw.get("cancel_event")
        guidance = _PLAN if cells else _ANSWER
        if not cells and "reading_task" in payload:
            guidance = _ANSWER.replace("一段只写一个事实。", "同一结论与必要计算写在同一段。")
        body = {
            "model": _MODEL,
            "stream": False,
            "temperature": 0.1,
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": 640 if cells else 2500,
            "messages": [
                {"role": "system", "content": system + guidance},
                {"role": "user", "content": text},
            ],
        }
        intensive_review = review_reasoning and not cells and config.get("qa_repair") is True
        if reasoning or intensive_review:
            body.pop("temperature")
            body.update(thinking={"type": "enabled"}, reasoning_effort="high",
                        max_tokens=8192 if intensive_review else (3072 if cells else 6144))
        digest = hashlib.sha256(
            json.dumps(body, ensure_ascii=False).encode()
        ).hexdigest()
        with lock:
            if previous is not None and previous is not last_answer:
                raise ValueError("复核请求已过期")
            last_answer = None
            if halted or count >= max_calls:
                raise ValueError("本轮在线评测已停止")
            if event is not None and event.is_set():
                raise provider.GenerationCancelled()
            count += 1
            start = time.monotonic()
            record = {
                "call": count,
                "stage": "plan" if cells else "answer",
                "request_sha256": digest,
                "thinking": body["thinking"]["type"],
                "max_tokens": body["max_tokens"],
                "status": "error",
            }
            try:
                response = provider.request_json(
                    endpoint,
                    "/chat/completions",
                    body,
                    timeout=timeout,
                    cancel_event=event,
                    trust_environment=False,
                )
                choice = response["choices"][0]
                if choice.get("finish_reason") == "length":
                    raise provider.ModelOutputTruncated()
                record["status"] = "invalid_json"
                obj = json.loads(choice["message"]["content"])
                record["status"] = "invalid_shape"
                if not isinstance(obj, dict):
                    raise TypeError
                if not cells and isinstance(obj.get("paragraphs"), list):
                    for p in obj["paragraphs"]:
                        if isinstance(p, dict) and not p.get("evidence_ids"):
                            record["status"] = "missing_citation"
                            break
                        if isinstance(p, dict) and not _refs(
                            p.get("evidence_ids"), aliases, 12
                        ):
                            record["status"] = "invalid_citation"
                            break
                value = (
                    _plan(obj, cells, payload["question"])
                    if cells
                    else _answer(obj, aliases)
                )
                record["status"] = "ok"
                if full_context and not cells and not config.get("qa_repair"):
                    from safety_report.qa_execution_review import draft
                    last_answer = (fingerprint, draft(value, payload["evidence"]))
                return value
            except provider.GenerationCancelled:
                record["status"] = "cancelled"
                raise provider.GenerationCancelled() from None
            except (
                provider.ModelDeadlineExceeded,
                provider.ModelRequestTimeout,
                provider.ModelOutputTruncated,
            ) as exc:
                record["status"] = type(exc).__name__
                raise type(exc)("本次在线请求超时或响应截断") from None
            except Exception as exc:  # noqa: BLE001 - never propagate provider diagnostics
                if record["status"] in ("invalid_json", "invalid_shape", "missing_citation", "invalid_citation"):
                    raise provider.ModelOutputFormatError("在线回复结构或引文无效") from None
                match = re.search(r"\bHTTP (\d{3})\b", str(exc))
                if match:
                    record["status"] = "http_" + match[1]
                    halted = match[1] in {"401", "402", "403"}
                raise ValueError("在线请求失败或回复不符合测试协议") from None
            finally:
                record["seconds"] = round(time.monotonic() - start, 3)
                audit.append(record)

    complete.qa_planning = True
    complete.audit = audit
    return complete
