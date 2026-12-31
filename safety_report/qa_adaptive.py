"""Select complete, verifiable Word blocks within an explicit internal project."""

import json
import os
import re
from pathlib import Path

from .enterprise_security import Forbidden
from .provider import GenerationCancelled
from .qa_plan_rows import _PROJECT, MAX_SCAN, norm
from .qa_plan_rows import _TITLE as _PROJECT_TITLE
from .qa_plan_rows import enabled as planner_enabled

_MAX_DOCS = 32
_ONLY = re.compile(r"(?:^|[。？！；，,]\s*)(?:只|仅)看([一-龥]{2,8})(?=[，,。；])")
_METRIC = re.compile(r"[一-龥]{1,6}(?:量|金额|件数|次数|时长)")
_TITLE = re.compile("《([^《》]{1,100})》")
_SCOPE = re.compile(
    r"[.](?:docx?|xlsx?|pdf)|(?:仅|只)(?:看|查|按|用|凭|依据|根据|限|参考|采用)"
    r"|(?:不要|不)(?:看|查|使用|参考|依据|采用)|(?:根据|依据|参考|排除|忽略)\s*《",
    re.IGNORECASE,
)
_GUIDE = """
核对所选项目的原始资料。先按问题列出所问对象和字段，沿相同业务键逐表查找明细，再核对时点、适用条件、例外、单位及正文规则。不同项目、名称相近或编号类型不同的记录不能混用。只给结论和简短必要依据。
每段 evidence_ids 要同时包含该事实的原始记录、能将它关联到所问对象的各张表、所依据的正文规则。一个推论跨多个文件时必须给出完整引用链，不可只引最终一张表。不能确认时，在 paragraphs 概括能确定的有关事实、证明要求或登记规则并引用它们，在 missing 逐项说明究竟缺哪条记录、无法确认什么。不可为了引证强行补入无关段落。
逐行代入前先检查一般规则是否有特例或豁免。若有特例，明确说明该对象为何适用，禁止重复扣除。仅回答被问的字段，明确区分统计值和实际发生值，不自行补充其他指标。每段都引用能证明所用编号、时间、数量与单位的依据。
涉及计算时用紧凑的等式直接给出所问结果。每个新数值只在等号右侧出现一次。多步计算优先用括号把原始数字展开成一个算式，也可把上一条结果用作下一条算式的操作数并再引全部来源。列名和规则写在同段，单位遵循表头或单位说明。表中是纯数字且未标单位时，单位写在字段说明中，算式两边均使用纯数字。可用“总数（件）为12-4=8。”或“总额为3×10=30元。”。钟点计算用“结束时间为09:10+12分钟+8分钟=09:30。”或“间隔为10:30-09:10=80分钟。”。日期用“2025年3月1日至2025年3月4日相隔3天”。每个算式后写句号或逗号。示例仅为格式，不是证据。不要用序号给答案编号。"""
_REPAIR = """
先前有事实或引用无法验证。请用更少的段落，仅写结论、各项原始数据和必要推导。原始单位不明确时不要给数字强行加单位。直接用原数算出答案，等号结果不要再复述。核对例外条件和关联编号，标明每一个操作数、对象、规则和单位说明所据的全部 evidence_ids。缺少证明时保留缺项，不得猜测。"""


def enabled():
    return os.getenv("ANSHE_QA_ADAPTIVE") == "1" and planner_enabled()


def _fits(query, rows, *, task=None, links=None):
    if (
        not rows
        or len(rows) > 48
        or any(
            len(r["text"]) > 1800 or r.get("offset") or r.get("table_overflow")
            for r in rows
        )
    ):
        return False
    if sum(len(r["text"]) for r in rows) > 3600:
        return False
    wire = [
        {"id": f"E{i}", **{k: r[k] for k in ("source", "locator", "text")}}
        for i, r in enumerate(rows, 1)
    ]
    payload = {"question": query, "evidence": wire}
    if task is not None:
        payload["reading_task"] = task
    if links is not None:
        payload["reading_links"] = links
    return (
        len(
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        <= 6500
    )


def _entity_titles(query, rows, names):
    """Treat brackets as data only for exact in-body values, never a source title."""
    titles = _TITLE.findall(query)
    if query.count("《") != len(titles) or query.count("》") != len(titles):
        return False
    for title in titles:
        if not norm(title) or any(norm(title) in n for n in names):
            return False
        if not any(
            (f"《{title}》" in r["text"] and r["text"].strip() != f"《{title}》")
            or any(
                title in line or f"《{title}》" in line
                for line in (r.get("table_rows") or [])[1:]
            )
            for r in rows
        ):
            return False
    return True


class ProjectWindow(list):
    """A materialized selection of original blocks. Never deserialized from metadata."""

    def __init__(self, query, rows, full):
        super().__init__(rows)
        self.query = query
        self.full = full

    def guidance(self, repair):
        scope = (
            "以下为所选资料的全部已解析正文。"
            if self.full
            else (
                "以下仅为检索到的部分章节。合计和穷举前必须有完整范围依据，缺少关联材料时在 missing 指出所需的字段或记录。"
            )
        )
        return scope + _GUIDE + (_REPAIR if repair else "")


class ProjectEvidence(list):
    """Keep ranked hits for diagnostics and a bounded reader window for answers."""

    def __init__(self, query, hits, pool, scope, window, trace):
        super().__init__(hits)
        self.query = query
        self.ranked = hits
        self.pool = pool
        self.scope = scope
        self.window = window
        self.trace = trace

    def check(self, store, user, cancel=None):
        if cancel and cancel.is_set():
            raise GenerationCancelled()
        for row in self.scope:
            did = row["document_id"]
            if not store.source_available(
                user, did, row["document_revision"]
            ) or not store.can_read_text(user, store.document(did)):
                raise Forbidden("资料版本或权限已变更，请重新提问")

    def expand(self, gaps):
        if self.window.full:
            return None
        from .qa_sections import select_sections

        rows = select_sections(
            self.query,
            self.pool,
            self,
            fits=lambda rs: _fits(self.query, rs),
            previous=self.window,
            gaps=gaps,
        )
        if not rows:
            return None
        self.trace.update(supplemented=True, second_blocks=len(rows))
        return ProjectWindow(self.query, rows, False)


def _source_limit(query, pool):
    if not _SCOPE.search(query):
        return False

    # A standalone measure or exact table value can be the target of 'only'.
    # Preserve document limits if a file could be meant or another constraint remains.
    def metric(m):
        name = m[1]
        if re.search(
            "文|档|表|册|单|台账|页|记录|清单|报告|资料|的|中|第|按|看|查|用", name
        ) or any(name in norm(r.get("source") or "") for r in pool):
            return m[0]
        if _METRIC.fullmatch(name):
            return ""
        if any(
            row.get("table_simple") is True
            and any(name in cells for cells in (row.get("table_rows") or [])[1:])
            for row in pool
        ):
            return ""
        return m[0]

    return bool(_SCOPE.search(_ONLY.sub(metric, query)))


def select_project(query, pool, hits, selected, trace):
    """A filter is a ceiling. A partial, mixed or uncertain scope cannot become full."""
    if (
        not enabled()
        or not selected
        or len(selected) > _MAX_DOCS
        or not pool
        or len(pool) > MAX_SCAN
        or len(query) > 500
        or _source_limit(query, pool)
        or query.startswith(("归纳以下", "解释以下", "编制以下"))
        or any(
            h.get("qa_named_source") or h.get("qa_datasheet") or h.get("qa_transport")
            for h in hits
        )
    ):
        return None
    scope, ids, rows = {}, set(), []
    projects = set(_PROJECT.findall(norm(query)))
    for r in pool:
        did = r.get("document_id")
        if (
            did not in selected
            or r.get("library") != "internal"
            or r.get("corpus") != "project"
            or not r.get("id")
            or r["id"] in ids
            or not r.get("sha256")
            or not r.get("document_revision")
            or not r.get("source", "").lower().endswith(".docx")
            or not re.fullmatch(r"body\[\d+\]", r.get("locator", ""))
            or r.get("kind") not in ("table", "paragraph")
            or not r.get("text")
            or r.get("article_label")
            or r.get("qa_datasheet")
            or r.get("qa_transport")
        ):
            return None
        first = scope.setdefault(did, r)
        if r["kind"] == "paragraph" and int(r["locator"][5:-1]) <= 6:
            text = norm(r["text"])
            projects.update(_PROJECT.findall(text))
            if title := _PROJECT_TITLE.fullmatch(text):
                projects.add(title[3])
            if len(projects) > 1:
                return None
        if any(first[k] != r[k] for k in ("document_revision", "sha256", "source")):
            return None
        ids.add(r["id"])
        # The search view can repeat a caption or project a table into key/value pairs.
        rows.append({**r, "text": r.get("raw_text") or r["text"]})
    if set(scope) != set(selected) or any(h["id"] not in ids for h in hits):
        return None
    names = {norm(Path(r["source"]).stem) for r in scope.values()}
    if (
        len(names) != len(scope)
        or any(n in norm(query) for n in names)
        or not _entity_titles(query, rows, names)
    ):
        return None
    rows.sort(key=lambda r: (r["source"], int(r["locator"][5:-1]), r.get("offset", 0)))
    full = _fits(query, rows) and len(
        {(r["document_id"], r["locator"]) for r in rows}
    ) == len(rows)
    if full:
        chosen = rows
    else:
        from .qa_sections import select_sections

        chosen = select_sections(query, rows, hits, fits=lambda rs: _fits(query, rs))
        if (
            not chosen
            or hits
            and not {h["id"] for h in hits}.intersection(r["id"] for r in chosen)
        ):
            return None
    info = {
        "mode": "full" if full else "sections",
        "documents": len(scope),
        "pool_blocks": len(rows),
        "blocks": len(chosen),
        "supplemented": False,
    }
    trace["adaptive"] = info
    return ProjectEvidence(
        query,
        hits,
        rows,
        list(scope.values()),
        ProjectWindow(query, chosen, full),
        info,
    )


def read_project(project, read):
    """One additional pass at most. Every pass goes through the same fact checks."""
    from .provider import ModelDeadlineExceeded, ModelOutputFormatError

    trace = project.trace
    try:
        answer = read(project.window, False)
    except ModelOutputFormatError:
        trace.update(retry="format")
        return read(project.window, True)
    gaps = [m for m in answer.get("missing", []) if m.strip()]
    failed = bool(answer.get("verification_failed"))
    reviewing = bool(answer.get("review_ready")) and project.window.full
    if not failed and not gaps and not reviewing:
        return answer
    extra = project.expand(gaps)
    if extra is not None:
        trace.update(retry="evidence")
    elif failed:
        trace.update(retry="verification")
    elif reviewing:
        trace.update(retry="review")
    elif not answer["paragraphs"]:
        trace.update(retry="uncited_gap")
    else:
        return answer
    try:
        second = read(extra or project.window, True)
    except (Forbidden, ModelDeadlineExceeded):
        raise
    except (ValueError, RuntimeError, OSError):
        trace.update(repair="unavailable")
        return answer
    if second.get("verification_failed") or not second["paragraphs"]:
        return answer
    # With unchanged evidence, a second opinion cannot turn a gap into a guess.
    if extra is None:
        if not failed and gaps and not second["missing"]:
            return answer
        explicit = answer.get("explicit_gaps", gaps)
        if explicit:
            second = {
                **second,
                "missing": list(dict.fromkeys([*explicit, *second["missing"]])),
            }
    trace.update(repair="accepted")
    return second
