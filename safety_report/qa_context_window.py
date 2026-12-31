"""Check what survives packing, then fill uncovered query terms from scoped hits."""

import re
from collections import Counter

from .qa_ranking import _OMIT, _normalize, _terms

# Use surface forms to locate evidence only, never as proof for a generated answer.
_FILLER = re.compile(
    r"依据|核对|复核|材料|资料|报告|文件|有关|规定|要求|明确|指出|现有|"
    r"分别|各自|列明|说明|提到|项目|表中|具体|涉及|知道|给出|提供|其中|"
    r"根据|是多少|有哪些|是什么|为什么|什么|怎么|之间|能够|确认|一下|查到"
)
_IDENTIFIER = re.compile(r"(?<![a-z0-9])(?:[a-z]+[-.]?\d+[a-z0-9.-]*|\d+#)(?![a-z0-9])")
_ENUM = re.compile(r"[?。;、,]|(?:以及|分别|还有|同时|对比|一致|相同|各自)")
_SCALAR = re.compile(
    r"([一-龥a-z]{2,16})[:=](?:[+-]?\d|[一二三四五六七八九十]+[年月日个])"
)
_VALUE_REQUEST = re.compile(
    "多少|几[分时个台家套次张]|哪天|多长|多久|数值|范围|上限|下限|数量"
)
_RUN = re.compile(r"[一-龥a-z0-9#]{4,}")
_TITLE = re.compile(r"^(?:表|图|第)?[一二三四五六七八九十0-9.、-]{1,12}[一-龥]{2,30}$")


def _scope(row):
    return tuple(row.get(key) for key in ("document_id", "document_revision", "source"))


def _words(s):
    return set(_terms(_FILLER.sub(" ", _OMIT.sub(" ", _normalize(s)))))


def _terms_in_line(text, words):
    body = _normalize(text)
    if not body or _TITLE.fullmatch(body):
        return set()
    return words.intersection(_terms(body))


def _eligible(row):
    # Do not undo exact routing for legal references, spreadsheets, diagrams,
    # consent-restricted media or an already completed heading/list lookup.
    return (
        all(_scope(row))
        and not any(
            row.get(k)
            for k in (
                "article_label",
                "sheet_headers",
                "qa_block_ids",
                "cell_address",
                "table_overflow",
                "qa_datasheet",
            )
        )
        and row.get("library") != "public"
        and (row.get("locator") or "").startswith(("body[", "page["))
    )


def complete_context(question, hits, packed):
    """Add up to two complementary passages. Preserve all primary selections.

    Only consider the *already retrieved* document revisions that survived initial
    routing. Compare the actual cropped text, not the original unabridged hits.
    """
    from .qa_packing import _clip, _table

    q = _normalize(question)
    if (
        not packed
        or len(packed) >= 6
        or not all(map(_eligible, packed))
        or not _ENUM.search(q.rstrip("?。"))
    ):
        return packed
    used = {row["id"] for row in packed}
    scopes = {_scope(row) for row in packed}
    identifiers = set(_IDENTIFIER.findall(q))
    terms = _words(q)
    runs = {
        run[i : i + 4]
        for run in _RUN.findall(_FILLER.sub(" ", _OMIT.sub(" ", q)))
        for i in range(len(run) - 3)
    }
    if len(terms) < 4:
        return packed
    selected = list(packed)
    covered = set()
    for row in packed:
        covered.update(_terms_in_line(row["text"], terms))
    if not terms - covered:
        return packed
    # New context has a cost. Require an uncovered phrase, not just isolated
    # matching words from the introductory clause or a duplicate heading.
    primary = [_normalize(row["text"]) for row in packed]
    absent = {w for w in runs if not any(w in text for text in primary)}
    choices = []
    frequency = Counter()
    budget = 1760 - sum(
        len(h["text"]) + min(100, len(h["source"])) + 32 for h in packed
    )
    for rank, row in enumerate(hits[:8]):
        if (
            row["id"] in used
            or not _eligible(row)
            or _scope(row) not in scopes
            or row.get("previous_clause_id")
        ):
            continue
        text = _table(q, row) if row.get("table_rows") else row["text"]
        if not text or len(text) > 5000:
            continue
        if len(text) > 420:
            text = _clip(q, text, 420)
        if not text or len(text) > 480:
            continue
        body = _normalize(text)
        labels = set(_IDENTIFIER.findall(body))
        if identifiers and labels and not labels.intersection(identifiers):
            continue
        # Short labels without measurements convey no answer on their own.
        if len(body) < 14 and not re.search(r"\d|[:=]", body):
            continue
        matched = _terms_in_line(text, terms)
        field = any(m[1] in q for m in _SCALAR.finditer(body))
        if not field:
            if row.get("table_rows") and not any(
                len(key) >= 2 and key in q
                for key in (_normalize(c).split("(")[0] for c in row["table_rows"][0])
            ):
                continue
            if len(matched) < 5 or not any(w in body for w in absent):
                continue
            if _VALUE_REQUEST.search(q) and not re.search(
                r"\d|[一二两三四五六七八九十]+[台个次天月年]", body
            ):
                continue
            if body.endswith(("如下:", "下列:", "内容:", "规程", "手册", "指标:")):
                continue
            if re.search(r"第?\d+(?:\.\d+)+节", q):
                continue
        if not matched - covered:
            continue
        frequency.update(matched)
        choices.append((row, text, matched, field, rank))
    for _ in range(min(2, 6 - len(packed))):
        best = None
        for row, text, matched, field, rank in choices:
            cost = len(text) + min(100, len(row["source"])) + 32
            if row["id"] in used or cost > budget:
                continue
            fresh = matched - covered
            # A single coincidental bigram in an unrelated passage is insufficient.
            if not fresh or (
                not field and not any(len(t) >= 3 for t in fresh) and len(fresh) < 2
            ):
                continue
            if not field and not (matched & covered) and len(fresh) < 5:
                continue
            gain = sum(min(len(t), 4) / frequency[t] for t in sorted(fresh))
            score = (
                gain + (4 if field else 0) + min(len(matched & covered), 6) / 2
            ) / (1 + cost / 460)
            if best is None or (score, -rank) > best[:2]:
                best = score, -rank, row, text, cost, matched
        if best is None:
            break
        _, _, row, text, cost, matched = best
        selected.append({**row, "text": text})
        budget -= cost
        used.add(row["id"])
        covered.update(matched)
    return selected


def guide_reader(question, known, repair=False):
    """Generate instructions without interpolating any user or source text."""
    from .qa_openrag import structured_review

    guidance = [
        (
            "先核对所问对象、范围和时点，再逐项回答。各项只引直接给出事实的编号。"
            "一句只写一个对象的事实。相邻编号也可能是不同记录。"
            "missing 只列题目要求但证据无法回答的字段，禁止把已回答的字段再列一次。"
            "不要追加建议核实事项。所有问题都能回答时最后输出空数组。"
        )
    ]
    if any(row.get("source_heading") for row in known.values()):
        guidance.append("section 仅供定位章节，正文 text 才能证明所问事实。")
    if (
        not repair
        and structured_review()
        and known
        and all(
            h.get("library") == "internal"
            and not h.get("article_label")
            and re.fullmatch(r"body\[\d+\]", h.get("locator") or "")
            for h in known.values()
        )
    ):
        parts = [p for p in re.split("[?？]", question) if p.strip(" 。！!")]
        if 2 <= len(parts) <= 5 or re.search("分别|各自|逐一", question):
            guidance.append(
                "先按问号和并列对象逐项检查，每项必须有对应答案或具体缺项。"
                "只交代背景、复述相关安排不算回答。如果只找到一项，保留这一项，另列其他缺项。"
            )
        if re.search(r"实际|实收|实付|到账|实绩|完成日期", question) and any(
            re.search("预计|计划|拟于|预定|暂定", h["text"]) for h in known.values()
        ):
            guidance.append(
                "计划时间、归档要求不能证明事件已发生。实际记录缺失时在 missing 写出所缺的事件和字段。"
            )
        if re.search(r"编号|号码|序列号|流水号|牌号|单号|批号|证号", question):
            guidance.append(
                "所问编号必须能在证据中直接定位。主体名称或其他编号都不能代替，找不到时在 missing 列出具体编号名称。"
            )
    if re.search(r"后续|后来|下一?次|再次|第二次|再一次", question) and any(
        re.search(r"暂排|拟于|暂定|计划|预计|将再", row["text"]) for row in known.values()
    ):
        guidance.append(
            "问后续事件的实际日期或结果时，不得把前一次的结果或下一次的计划当作实绩。"
            "若只有计划，请把后续实际日期、结果中所问而未证实的项明确列入 missing。"
        )
    if any(row.get("qa_followup") for row in known.values()):
        guidance.append(
            "按子问题各自的对象和动作独立找依据。前一问指定的编号不一定属于后一问，"
            "不要用通用流程代替具体决定。"
        )
    if any(row.get("qa_link_code") for row in known.values()):
        guidance.append(
            "关联查询先用原表说明原编号对应的关联编号并引用原表。"
            "再用该关联编号核对后表同一行的所问字段，引用后表。跨表比较同时引用两表。"
        )
    if all(row.get("qa_datasheet") for row in known.values()):
        guidance.append(
            "这是产品资料。名称和型号可用于区分来源。按产品逐一列明各字段，"
            "同一产品的成品分类和组分分类不能混用。把数值、单位、条件、比较符作为整体核对。"
            "若问标签、日期、编号或具体栏目，直接给该栏原值，保留前导零和原始日期格式。"
            "不添加其他栏目。不同运输方式仅采用对应方式的记录。"
        )
    if any((row.get("locator") or "").startswith("page[") for row in known.values()):
        guidance.append(
            "目录、页眉和文件名不能证明正文结论。不要给出书名、章节号和文件名，引用仅用 evidence_ids。"
            "逐个回答所有问号，回答完立即结束。表格同一格换行时要列全各个值。"
            "分清项目最终判定与通用分级条件、已列入计划与已经完成。"
            "资料同时给出前提和结论时保留两者。问额外项目或差异时剔除共有项。"
        )
    if any(row.get("table_rows") or " | " in row["text"] for row in known.values()):
        guidance.append(
            "表格先匹配同行的标识和条件，再取对应列。逐项写出表头单位和原数值，"
            "保留小于号、约数、上下限及时间范围。总数不能代替明细。"
        )
    if len({_scope(row) for row in known.values()}) > 1 and re.search(
        "分别|对照|比较|两份|不同|共同|一致|相符", question
    ):
        guidance.append(
            "对照题先分段写各份资料的结论，每段只引本资料。"
            "最后归纳差异时引齐相关各方，不得把一份的结论复制给另一份。"
        )
    if re.search(r"\d\s*(?:℃|°C|摄氏度|千克|公斤|吨|米|人|分钟|小时)", question):
        guidance.append(
            "若问题给出具体工况或数值，先核对单位和边界。仅回答该条件所在档位的要求，"
            "原文给出适用区间时无需再找恰好相等的数值。档位不明确时指出缺口。"
        )
    if repair:
        guidance = [
            (
                "前一次答复未通过核对。重新从证据独立提取，不猜测。"
                "按问题各项分段。每段只留原文中直接陈述的一项事实，引用给出该值的编号。"
                "数字和单位按证据原格式书写。省略背景、推测、计算、无关标准和额外评价。"
                "找不到明确依据的项目必须列入 missing。"
            )
        ]
    if len(
        {_scope(h) for h in known.values() if h.get("qa_named_source")}
    ) >= 2 and re.search("一致|相同|异同|相符|核对", question):
        guidance.append(
            "即使多个文件的值相同，也要逐份给出所问各项原值并分别引用。"
            "只有相关文件都能核实时，才归纳是否一致，并在结论中引用这些文件。"
        )
    if known and all(h.get("qa_datasheet") for h in known.values()):
        guidance.append(
            "同一 product_key 代表同一份资料，仅用于定位。逐份核对所问字段。"
            "版本号与日期、成品与组分、表内典型值与批次记录分开核对。"
            "缺少所问条件时在 missing 写明缺哪个字段或条件，不能只说没有记录。"
            "保留全部、部分、未明确等范围限定。总体结论不能推定到某个具体组分。"
        )
        if len({_scope(h) for h in known.values()}) > 1:
            guidance.append(
                "每个产品先各用一段写名称和所问原值，并引用该产品的直接证据。"
                "最后才按要求给出对比结果。若某产品无据则在 missing 点明。"
            )
    return "\n" + "".join(guidance)
