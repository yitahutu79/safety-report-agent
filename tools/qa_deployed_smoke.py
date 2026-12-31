"""临时内部库的三道已知题，检查 19435 上的模型、融合及重排。"""

import json
import os
import re
import secrets
import tempfile
import threading
import time
import unicodedata
from contextlib import closing
from functools import wraps
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from safety_report import deployed_qa, qa_openrag
from safety_report.enterprise_jobs import Jobs
from safety_report.enterprise_server import _service_reader, handler
from safety_report.enterprise_store import EnterpriseStore
from tools.qa_private_smoke import HOST, QUESTION, SmokeError, _ask, _seed

FILE = "虚构仪器与工具台账.docx"
TEXT = (
    "甲区共有61台仪器。",
    "乙区共有37台仪器。",
    "西库配有15套工具。",
    "东库配有28套工具。",
)
CASES = (
    (QUESTION, "37台", "body[1]"),
    ("东库配有几套工具？", "28套", "body[3]"),
    ("东库工具的采购日期是哪天？", "采购日期缺失", None),
)
COUNTERS = {
    "success": ("chat", "fuse", "rerank"),
    "by_model": ("qwen2.5:32b", "qwen3:8b"),
    "by_device": ("gpu", "cpu", "unknown"),
}


def _environment():
    # Only the synthetic realm and the pinned service are used by this process.
    env = {
        k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR", "HOME") if k in os.environ
    }
    deployed_qa.configure_child(env)
    env.update(
        ANSHE_DEPLOYED_QA="1",
        ANSHE_QA_ENGINE="open",
        ANSHE_QA_RERANK_URL=deployed_qa.BASE_URL + "/rerank",
        ANSHE_QA_OFFICE_OVERLAY="0",
        ANSHE_LOW_MEMORY="1",
        SAFETY_LOCAL_EMBEDDINGS_ONLY="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HAYSTACK_TELEMETRY_ENABLED="false",
        TOKENIZERS_PARALLELISM="false",
    )
    for feature in (
        "STRUCTURED_REVIEW",
        "PLANNER",
        "ADAPTIVE",
        "REWRITE",
        "TABLE_VIEW",
        "COMPACT_PROJECT",
        "VERIFIED_SUMS",
        "EXECUTION",
        "AUTO_ROUTE",
    ):
        env["ANSHE_QA_" + feature] = "1"
    return env


class SmokeStore(EnterpriseStore):
    """Keep normal ACLs, lexical candidates and QA processing, without loading vectors."""

    def search(self, *args, **kwargs):
        result = super().search(*args, **{**kwargs, "semantic": False})
        self.trace = result.get("retrieval_trace", {})
        return result


def _health():
    with closing(HTTPConnection(HOST, 19435, timeout=5)) as conn:
        conn.request("GET", "/health")
        response = conn.getresponse()
        if response.status != 200:
            raise SmokeError("19435 健康检查失败")
        body = response.read(8193)
    if len(body) > 8192:
        raise SmokeError("健康检查返回过长")
    data = json.loads(body)
    counts = {key: {k: data[key][k] for k in keys} for key, keys in COUNTERS.items()}
    if (
        data.get("ok") is not True
        or any(
            type(n) is not int or n < 0
            for group in counts.values()
            for n in group.values()
        )
        or any(
            sum(counts[k].values()) != counts["success"]["chat"]
            for k in ("by_device", "by_model")
        )
    ):
        raise SmokeError("模型服务计数无效")
    return counts


def _measure(before, trace, calls):
    # The worker writes its response before checking the resident device.
    expected = {
        "chat": calls,
        "fuse": int(trace.get("fusion_backend") == "relay"),
        "rerank": int(trace.get("bge_backend") == "relay"),
    }
    deadline = time.monotonic() + 4
    while True:
        after = _health()
        delta = {
            name: {
                k: group[k] - before[name][k]
                for k in group
                if group[k] != before[name][k]
            }
            for name, group in after.items()
        }
        if any(n < 0 for group in delta.values() for n in group.values()):
            raise SmokeError("测试期间模型服务计数已重置")
        changes = {k: delta["success"].get(k, 0) for k in expected}
        if all(changes[k] >= count for k, count in expected.items()):
            break
        if time.monotonic() >= deadline:
            raise SmokeError("模型服务成功计数未更新")
        time.sleep(0.2)
    metrics = {
        "health_delta": changes,
        "model": delta["by_model"],
        "device": delta["by_device"],
    }
    if changes != expected:
        metrics.update(local_success=expected, shared_counters=True)
    return after, metrics


def _grade(case, answer, did):
    """Report only fixed labels and checked snippets from the synthetic fixture."""
    question, truth, locator = case
    parts, gaps = answer["paragraphs"], answer["missing"]
    refs = [uid for p in parts for uid in p["evidence_ids"]]
    sources = {s["id"]: s for s in answer["sources"]}
    positions = {f"body[{i}]" for i in range(len(TEXT))}
    citations = []
    for uid in refs:
        src = sources.get(uid, {})
        valid = (
            uid.startswith(did + ":")
            and src.get("source") == FILE
            and src.get("locator") in positions
        )
        citations.append(src["locator"] if valid else "不符")
    fact = unicodedata.normalize("NFKC", "".join(p["text"] for p in parts))
    fact = re.sub(r"[\s*。]", "", fact)
    date_gap = bool(gaps) and all(
        re.search("日期|时间|哪天|何时", text)
        and not re.search(
            r"\d{4}|[一二三四五六七八九十\d]+月|西库|甲区|乙区|问题未能|校验失败", text
        )
        and re.search("缺|未|无|不足|没有|补充|需要|需提供|待核|不详|不明|不清楚", text)
        for text in gaps
    )
    if locator:
        subject, obj = ("乙区", "仪器") if truth == "37台" else ("东库", "工具")
        quantity = re.fullmatch(
            r"(甲区|乙区|东库|西库)?(?:的?(仪器|工具))?(?:的?数量|台数|套数)?"
            r"(?:共有|有|配有|配备|为|是|共计|共|为数)?(\d{1,3}[台套件箱])(仪器|工具)?",
            fact,
        )
        correct = bool(
            quantity
            and quantity[1] in (None, subject)
            and quantity[2] in (None, obj)
            and quantity[3] == truth
            and quantity[4] in (None, obj)
        )
        ok = (
            correct
            and len(parts) == 1
            and not gaps
            and citations == [locator]
            and set(refs) == set(sources)
        )
        actual = fact if quantity else ("无回答" if not parts else "表述待核对")
    else:
        ok = date_gap and not parts and not sources
        actual = (
            "采购日期缺失" if ok else ("出现事实回答" if parts else "未准确说明缺项")
        )
    return {
        "question": question,
        "truth": truth,
        "result": actual,
        "citations": citations,
        "missing": "采购日期" if date_gap else ("其他" if gaps else "无"),
        "missing_count": len(gaps),
        "ok": ok,
    }


def _probe(store, employee, did):
    """A separate relay exercise using two authorized searches of the same Word file."""
    user = store.auth(employee)
    ranks = [
        store.search(user, query, filters={"ids": [did]})["results"]
        for query in ("仪器", "工具")
    ]
    trace = {}
    query = "乙区的仪器和东库的工具数量"
    rows = qa_openrag.fusion(query, trace)(None, *ranks, 4)
    qa_openrag.rerank_local(query, rows, trace)
    return trace


def _emit(**row):
    print(json.dumps(row, ensure_ascii=False, separators=(",", ":")), flush=True)


def _run():
    before = _health()
    _emit(
        scope="临时内部库，原生 Word 解析，关闭向量检索，三道已知题",
        health_before=before,
    )
    reader = _service_reader(deployed_qa.BASE_URL, deployed_qa.MODEL)
    calls = 0

    @wraps(reader)
    def counted(*args, **kwargs):
        nonlocal calls
        result = reader(*args, **kwargs)
        calls += 1
        return result

    with tempfile.TemporaryDirectory(prefix="qa-deployed-") as tmp:
        store = SmokeStore(Path(tmp) / "kb", "internal", secrets.token_bytes(32))
        admin = store.bootstrap()["token"]
        did = _seed(store, admin, Path(tmp) / FILE, TEXT)
        owner = store.auth(admin)
        employee = store.create_user(owner, name="验收临时员工", role="employee")
        store.grant(owner, did, employee["id"], "download")
        success = {key: 0 for key in COUNTERS["success"]}
        passed = 0
        with (
            closing(Jobs(store, counted)) as jobs,
            ThreadingHTTPServer((HOST, 0), handler(store, jobs=jobs)) as server,
        ):
            thread = threading.Thread(
                target=server.serve_forever, args=(0.05,), daemon=True
            )
            thread.start()
            try:
                for case in CASES:
                    calls, store.trace = 0, {}
                    started = time.monotonic()
                    answer = _ask(
                        server.server_port,
                        employee["token"],
                        did,
                        deployed_qa.TIMEOUT + 60,
                        case[0],
                    )
                    result = _grade(case, answer, did)
                    passed += int(result["ok"])
                    before, metrics = _measure(before, store.trace, calls)
                    for key, n in metrics.get(
                        "local_success", metrics["health_delta"]
                    ).items():
                        success[key] += n
                    _emit(
                        **result,
                        **metrics,
                        seconds=round(time.monotonic() - started, 2),
                    )
            finally:
                server.shutdown()
                thread.join()
        relay_ok = bool(success["fuse"] and success["rerank"])
        if not relay_ok:
            trace = _probe(store, employee["token"], did)
            before, metrics = _measure(before, trace, 0)
            relay_ok = (
                trace.get("fusion_backend") == trace.get("bge_backend") == "relay"
            )
            _emit(
                probe="独立候选检查，不计入三道问答",
                candidates=trace.get("fused", 0),
                ok=relay_ok,
                **metrics,
            )
        ok = passed == len(CASES) and success["chat"] > 0 and relay_ok
        _emit(
            passed=passed,
            total=len(CASES),
            qa_success=success,
            health_after=before,
            ok=ok,
        )
        return ok


def main():
    try:
        with patch.dict(os.environ, _environment(), clear=True):
            return 0 if _run() else 1
    except SmokeError as exc:
        _emit(ok=False, error=str(exc))
    except Exception:  # noqa: BLE001 - Never print private service errors or credentials.
        _emit(ok=False, error="无法完成检查，请复核 19435 回环服务及企业运行环境")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
