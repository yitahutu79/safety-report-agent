"""Exact signed receipts from an initial DOCX ledger and one additional receipt."""

import re
import unicodedata
from pathlib import Path

_UNIT = "[台套件个辆架座只把组支部箱块张条根枚]"
_HOW_MANY = rf"(?:数量|数)?(?:了|是|为|有)?(?:几|多少){_UNIT}"
_SIGNED = "(?:正式)?签收"
_TOTAL = "(?:累计|合计|总计|一共|总共|共计)"
_REQUEST = re.compile(
    r"(?P<subject>[\w-]{2,60}?)的?"
    rf"(?P<counts>(?:(?:(?:最初|起初|初次|首次|原先|原来){_SIGNED}|初签收?)"
    rf"(?:{_HOW_MANY})?[,、;?。]?)?"
    rf"(?:(?:后来|后续|之后|随后)?补签收?(?:{_HOW_MANY})?[,、;?。]?)?"
    rf"(?:{_TOTAL}已?{_SIGNED}|{_SIGNED}{_TOTAL})(?:各|分别)?{_HOW_MANY})[?。]?"
    r"(?:[,;]?(?:借用的?(?:备用机|备机|设备)(?:不算|别算进去|不计入|不要算进去)|"
    r"(?:不含|不计入|不算|排除)(?:借用的?设备|(?:借用的?)?(?:备机|备用机)))[。?]?)?"
)
_FIELDS = {
    "area": r"区域|分区|库区|所在区域",
    "name": r"设备名称|物资名称|物品名称|品名|名称",
    "batch": r"批号|批次号|批次编号|设备批号",
    "initial": r"(?:初次|首次|最初|实际|已)?(?:正式)?签收(?:数量|数|量)?",
    "arrived": r"(?:实际)?到货(?:数量|数|量)?",
    "unit": r"单位|计量单位",
}
_AMBIGUOUS = re.compile(
    "撤销|撤回|撤消|作废|取消|无效|冲销|冲减|冲回|退回|退货|退签|拒收|"
    "更正|修正|有误|重复|已含|已包含|已计入|已包括|已并入|已合并|"
    "再次补签|多次补签|分次补签|二次补签|累计(?:正式)?签收|签收合计|"
    "含借|含备机|(?:借|备机)[^。;,]{0,12}(?:计入|签收)|不生效|不予计入|暂不计入|"
    "签收[^。;,]{0,12}(?:含本次|包括本次|含补签|包括补签)|试算|作示例"
)


def _norm(text):
    return unicodedata.normalize("NFKC", text).strip()


def _stem(source):
    return re.sub(r"\s+", "", _norm(Path(source).stem))


def _documents(rows):
    """Accept complete, original body hits with one identity per document."""
    docs, ids, locations = {}, set(), set()
    for row in rows:
        name, key, uid = row["source"], row["document_id"], row["id"]
        identity = (name, row["document_revision"], row["sha256"])
        location = key, row["locator"]
        if (
            not uid
            or uid in ids
            or location in locations
            or not key
            or not all(identity)
            or docs.setdefault(key, identity) != identity
            or Path(name).suffix.lower() != ".docx"
            or not re.fullmatch(r"body\[\d+\]", row["locator"])
            or row.get("library") != "internal"
            or row.get("corpus") == "approved_knowledge"
            or row.get("article_label")
            or row.get("table_overflow")
            or row.get("offset")
            or row["kind"] not in ("table", "paragraph")
            or _AMBIGUOUS.search(_norm(row["text"]))
        ):
            return None
        ids.add(uid)
        locations.add(location)
        raw = row.get("raw_text", row["text"])
        if row["kind"] == "table":
            table = row["table_rows"]
            body = "\n".join(" | ".join(line) for line in table)
            if raw != body or row["text"] != "\n".join(
                filter(None, (row.get("table_caption"), body))
            ):
                return None
        elif raw != row["text"] or row.get("table_rows"):
            return None
    names = {_stem(d[0]) for d in docs.values()}
    if len(docs) == len(names) == len({d[2] for d in docs.values()}) == 2:
        return sorted(names)
    return None


def _requested(question, documents):
    # Consume only the two actual source names, never an arbitrary qualifier.
    a, b = (rf"(?:《{re.escape(s)}》|{re.escape(s)})" for s in documents)
    q = re.sub(r"\s+", "", _norm(question))
    if any(s in q for s in documents):
        prefix = re.match(
            r"(?:请问|请|帮我)?(?:把|按|根据|依据|结合|对照|按照)?"
            rf"(?:{a}[和与及、]{b}|{b}[和与及、]{a})(?:合起来|一起)?(?:核算|计算|算一下)?[。,]?",
            q,
        )
        if not prefix:
            return None
        q = q[prefix.end() :]
    q = re.sub(r"^(?:请问|请|帮我)?(?:算一下|核算|计算|查一下)?", "", q)
    m = _REQUEST.fullmatch(q)
    if m:
        units = set(re.findall(rf"(?:几|多少)({_UNIT})", m["counts"]))
        if len(units) == 1:
            return m["subject"], units.pop()
    return None


def _ledger(rows, subject, unit):
    candidates = []
    for row in rows:
        if row["kind"] != "table":
            continue
        header, *lines = row["table_rows"]
        if not any("批号" in h or "批次" in h for h in header):
            if any("签收" in h or "补签" in h for h in header):
                return None
            continue
        columns = {}
        for i, label in enumerate(header):
            label = _norm(label).removesuffix(f"({unit})")
            field = next(
                (k for k, pat in _FIELDS.items() if re.fullmatch(pat, label)), None
            )
            if field is None and label in ("序号", "备注", "说明"):
                continue
            if not field or field in columns:
                return None
            columns[field] = i
        if not {"name", "batch", "initial"} <= columns.keys():
            return None
        for cells in lines:
            if len(cells) != len(header):
                return None
            fields = {k: _norm(cells[i]) for k, i in columns.items()}
            area, name, batch = fields.get("area", ""), fields["name"], fields["batch"]
            if subject not in (
                area + name,
                area + "的" + name,
                name,
                batch + "的" + name,
            ):
                continue
            if (
                not re.fullmatch(r"[\w-]{2,32}", name)
                or not re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", batch)
                or len(batch) > 36
                or not re.search(r"\d", batch)
                or ("area" in fields and not re.fullmatch(r"[\w-]{1,20}", area))
                or fields.get("unit", unit) != unit
                or re.search("借|备机|补签|暂签|估计|预计|待核", "".join(cells))
            ):
                return None
            for key in ("initial", "arrived"):
                if key not in fields:
                    continue
                header_unit = _norm(header[columns[key]]).endswith(f"({unit})")
                suffix = "?" if header_unit or "unit" in fields else ""
                match = re.fullmatch(
                    rf"(0|[1-9][0-9]{{0,8}})\s*{unit}{suffix}", fields[key]
                )
                if not match:
                    return None
                fields[key] = int(match[1])
            candidates.append((row, fields))
    return candidates[0] if len(candidates) == 1 else None


def _additional(rows, ledger, fields, unit):
    """Bind one completed action to the exact item and batch in the same clause."""
    area = re.escape(fields.get("area", ""))
    name, batch = re.escape(fields["name"]), re.escape(fields["batch"])
    item = rf"(?:{area})?(?:批号|批次号)(?:为|是|:)?{batch}的?{name}"
    amount = rf"([1-9][0-9]{{0,8}}){unit}"
    event = (
        r"(?:[\w-]{1,16}(?:部|处|组|科|中心|公司))?"
        r"(?:于?(?:[0-9]{4}年)?[0-9]{1,2}月[0-9]{1,2}日)?"
        r"(?:已|正式|已正式)?补签收?了?"
    )
    receipt = re.compile(
        rf"(?:{event}{amount}{item}|{item}{event}{amount}|{event}{item}{amount})"
    )
    selected = None
    for row in rows:
        text = _norm(row["text"])
        if row["kind"] == "table" and text.count(fields["batch"]) != int(row is ledger):
            return None
        for clause in re.split(r"[,;。\n|]", text):
            if "签收" not in clause and "补签" not in clause:
                continue
            if not re.search(r"[0-9零一二三四五六七八九十两]", clause):
                # Procedural remarks contain no quantity to add. Other mentions
                # of an additional receipt may denote a second, unquantified act.
                if "补签" in clause and not re.search(
                    r"补签收?(?:时|手续|流程|记录)", clause
                ):
                    return None
                continue
            if (
                selected
                or row["document_id"] == ledger["document_id"]
                or row["kind"] != "paragraph"
                or not text.startswith(clause)
                or re.search(
                    r"[0-9]\s+[0-9]|借|备机|暂|拟|计划|预计|未|待|应|若|如果|假设|建议|"
                    r"安排|定于|将|要求|申请|可能|没有|否认|并非|草案|示例|请|责令|不得",
                    clause,
                )
                or re.search("待核|待确认|未生效|未完成|尚未|存疑|不计入|不作数", text)
            ):
                return None
            if any(
                re.search("借|备机", other) and not re.search("归还|退还", other)
                for other in re.split(r"[。;]", text)
            ):
                return None
            match = receipt.fullmatch(re.sub(r"\s+", "", clause))
            if not match:
                return None
            selected = row, int(next(value for value in match.groups() if value))
    return selected


def increment_answer(question, evidence):
    """Return separately cited counts and their sum, or leave normal QA in charge."""
    if not evidence or len(question) > 240 or not re.search(_TOTAL, question):
        return None
    try:
        documents = _documents(evidence)
        request = documents and _requested(question, documents)
        if not request:
            return None
        subject, unit = request
        base = _ledger(evidence, subject, unit)
        if not base:
            return None
        ledger, fields = base
        added = _additional(evidence, ledger, fields, unit)
        if not added:
            return None
        receipt, increment = added
        initial = fields["initial"]
        total = initial + increment
        if "arrived" in fields and total > fields["arrived"]:
            return None
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        return None
    ids = [ledger["id"], receipt["id"]]
    return {
        "paragraphs": [
            {
                "text": f"{subject}最初正式签收{initial}{unit}。",
                "evidence_ids": ids[:1],
            },
            {
                "text": f"批号{fields['batch']}的{fields['name']}补签收{increment}{unit}。",
                "evidence_ids": ids[1:],
            },
            {
                "text": f"累计正式签收{total}{unit}（{initial} + {increment} = {total}）。",
                "evidence_ids": ids,
            },
        ],
        "sources": [ledger, receipt],
        "missing": [],
    }


def increment_lookup(question, chunks, limit):
    """Before top-k selection, check both explicitly named documents in full."""
    if (
        not isinstance(limit, int)
        or limit < 2
        or len(question) > 240
        or not re.search(_TOTAL, question)
        or "签收" not in question
    ):
        return None
    q = re.sub(r"\s+", "", _norm(question))
    selected = []
    named = {}
    for row in chunks:
        source = row.get("source")
        if not isinstance(source, str):
            return None
        if source not in named:
            stem = _stem(source)
            named[source] = bool(stem and stem in q)
        if named[source]:
            selected.append(row)
    return increment_answer(question, selected)
