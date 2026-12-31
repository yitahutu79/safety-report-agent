"""Resolve compound row requests only when both identifiers and fields are visible."""

import re

from .qa_ranking import _normalize, contains_label

_RANGE = re.compile(
    r"(?<![\d.-])(\d+(?:\.\d+)?)(?:至|到|-|~)(\d+(?:\.\d+)?)(mpa|kpa|pa|bar|mm|cm|m|kg|℃|°c|v|ma)(?![a-z0-9/])"
)
_ID = re.compile(r"报告编号|证书编号|设备编号|登记编号|出厂编号|设备代码")


def matching_rows(q, header, rows):
    """Return row indices for explicit full ranges or delimited identifiers."""
    wanted = set(_RANGE.findall(q))
    identifiers, ranges = set(), set()
    explicit_id = re.search(
        r"(?:" + _ID.pattern + r")(?:为|是|:)?(?=[a-z0-9./-]*\d)[a-z0-9./-]{5,}", q
    )
    for i, row in enumerate(rows):
        for field, raw in zip(header, row):
            value = _normalize(raw)
            if (
                _ID.search(_normalize(field))
                and len(value) >= 5
                and re.search(r"\d", value)
                and re.search(
                    r"(?<![a-z0-9./-])" + re.escape(value) + r"(?![a-z0-9./-])", q
                )
            ):
                identifiers.add(i)
            if (
                wanted
                and re.search("量程|规格|范围", field)
                and _RANGE.fullmatch(value)
            ) and _RANGE.fullmatch(value).groups() in wanted:
                ranges.add(i)
    if wanted and (identifiers or explicit_id):
        return identifiers & ranges
    return ranges if wanted else identifiers


def record_lookup(question, known):
    """A partial projection must fall through to generation, not end the answer."""
    q = _normalize(question)
    wants_model = "型号" in q
    wants_org = bool(
        re.search("哪家机构|什么机构|哪个机构|检验机构|校验机构|检定机构", q)
    )
    wants_inventory = (
        wants_model and "数量" in q and re.search("依托|自配|来源|分布位置", q)
    )
    ranges = set(_RANGE.findall(q))
    compare = wants_model and re.search("一样|相同|一致", q)
    if not (ranges or wants_inventory or (wants_model and wants_org) or compare):
        return False, None
    candidates = []
    applicable = False
    for eid, item in known.items():
        table = item.get("table_rows")
        if not table or item.get("table_overflow"):
            continue
        header, *rows = table
        indices = matching_rows(q, header, rows)
        if not indices and not wants_inventory:
            if ranges and any("量程" in h or "规格" in h for h in header):
                applicable = True
            continue
        applicable = True
        for i, row in enumerate(rows):
            if len(row) != len(header) or (not wants_inventory and i not in indices):
                continue
            pairs = [
                (_normalize(k), v.strip()) for k, v in zip(header, row) if v.strip()
            ]

            def field(pattern, pairs=pairs):
                values = [v for k, v in pairs if re.fullmatch(pattern, k)]
                return values[0] if len(values) == 1 else ""

            name = field(r"(?:设施|设备|物资|仪器|器材)?名称")
            if wants_inventory and not (
                len(name) >= 3 and contains_label(q, _normalize(name))
            ):
                continue
            cols = {k: v for k, v in pairs}
            if len(cols) != len(pairs):
                return True, None
            # Require the exact row in a single sent line, including selectors.
            if not any(
                all(
                    _normalize(k + "=" + v) in _normalize(line).split("|")
                    for k, v in pairs
                )
                for line in item["text"].splitlines()
            ):
                return True, None
            model = field("(?:规格)?型号")
            serial = field(".*(?:编号|设备代码)")
            if wants_inventory:
                location = field(r"(?:分布位置(?:、岗位)?|位置|来源|备注)")
                qty = field(r"数量(?:\(个\))?(?:备注)?")
                if not (model and qty.isdecimal() and location.startswith("依托")):
                    return True, None
                text = f"{name}{location}，规格型号为{model}，数量为{qty}"
            elif ranges:
                conclusion = field(r"(?:检定|校验|检验)?(?:结论|结果)")
                if (
                    not serial
                    or not conclusion
                    or len(ranges) != 1
                    or not re.search("证书编号|报告编号", q)
                    or not re.search("结论|结果", q)
                    or wants_org
                    or wants_model
                ):
                    return True, None
                heading = next(k for k, v in pairs if v == serial)
                if heading not in q:
                    return True, None
                text = f"{heading}为{serial}，结论为{conclusion}"
            elif serial and _normalize(serial) in q and model:
                text = f"{serial}对应的型号为{model}"
                if wants_org:
                    org = field("(?:检验|检定|校验|检测)机构")
                    if not org:
                        return True, None
                    text += f"，机构为{org}"
            else:
                return True, None
            candidates.append((text, eid, serial, model))
    if not applicable:
        return False, None
    if re.search(
        r"日期|时间|有效期|为什么|计算|推断|合规|位置在哪|另有|还[有要]|几家", q
    ):
        return True, None
    if compare:
        if (
            len(candidates) != 2
            or not all(c[2] and c[3] for c in candidates)
            or candidates[0][2] == candidates[1][2]
        ):
            return True, None
        a, b = candidates
        verdict = "相同" if a[3] == b[3] else "不同"
        text = f"{a[0]}，{b[0]}，两者型号{verdict}。"
    elif len(candidates) == 1:
        text = candidates[0][0] + "。"
    else:
        return True, None
    return True, {
        "paragraphs": [
            {
                "text": text,
                "evidence_ids": list(dict.fromkeys(c[1] for c in candidates)),
            }
        ],
        "missing": [],
    }


def parameter_reference(question, text, table, known):
    """Join a unique specification to the same metric in a titled instruction."""
    q = _normalize(question)
    body = _normalize(text)
    if "规格" not in q or not table.get("document_id"):
        return None
    fields = [
        field
        for field in ("容积", "功率", "压力", "容量", "流量", "面积")
        if field in q and field in body
    ]
    if len(fields) != 1:
        return None
    parent = fields[0]
    units = r"\d+(?:\.\d+)?(?:m3/h|m3|m2|kw|mpa|kpa|l/s|l|吨)"
    lines = [
        line
        for line in table["text"].splitlines()
        if re.search(r"(?:^|\|)规格=", _normalize(line))
    ]
    if len(lines) != 1:
        return None
    spec = re.search(r"(?:^|\|)规格=(" + units + r")(?=\||$)", _normalize(lines[0]))
    if not spec or set(re.findall(units, body)) != {spec[1]}:
        return None
    matches = []
    for key, row in known.items():
        if not row.get("qa_field_title") or row.get("document_id") in (
            None,
            table["document_id"],
        ):
            continue
        # Require a subject shared by the title, question, table and reply.
        subjects = re.findall(r"(?=([一-龥]{2}))", row["qa_field_title"])
        if not any(
            s in q
            and s in body
            and s in lines[0]
            and s
            not in ("规程", "操作", "手册", "指标", "参数", "说明", "安全", "设备")
            for s in subjects
        ):
            continue
        value = re.fullmatch(
            r"[一-龥]{0,10}" + parent + r"[:=](" + units + ")", _normalize(row["text"])
        )
        if value:
            if value[1] != spec[1]:
                return None
            matches.append(key)
    return matches[0] if len(matches) == 1 else None


def matching_phase(q, known):
    """Compare dated, planned production rates for one explicitly named phase."""
    phases = re.findall(r"[一二三四五六七八九十]+期", q)
    if (
        len(phases) != 1
        or "计划" not in q
        or re.search("实际|投产|金额|变更|规模|总计|合计|差多少|原因|为什么", q)
    ):
        return None
    phase = phases[0]
    metric = "新增设计产能" if "新增" in q else "设计产能"
    spans = re.compile(
        phase
        + r"(?:(?![一二三四五六七八九十]+期)[^。;\n|]){0,50}?"
        + metric
        + r"(?:为)?(\d+(?:\.\d+)?万?吨/年),计划((?:19|20)\d{2}年\d{1,2}月份?)建成"
    )
    docs = {}
    for eid, h in known.items():
        if not h.get("document_id") or not h.get("document_revision"):
            return None
        for rate, date in spans.findall(_normalize(h["text"])):
            docs.setdefault(h["document_id"], {}).setdefault(
                (rate, date, h["document_revision"]), eid
            )
    if len(docs) != 2 or not all(len(values) == 1 for values in docs.values()):
        return None
    a, b = [next(iter(values.items())) for values in docs.values()]
    if a[0][:2] != b[0][:2]:
        return None
    rate, date, _ = a[0]
    return {
        "paragraphs": [
            {
                "text": f"两份文件一致，{phase}{metric}为{rate}，计划{date}建成。",
                "evidence_ids": [a[1], b[1]],
            }
        ],
        "missing": [],
    }
