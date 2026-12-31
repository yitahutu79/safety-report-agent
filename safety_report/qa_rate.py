"""Verify an exact grouped rate and a conditional filing duty as one claim."""

import re
from decimal import Decimal

_PERCENT = r"(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,6})?"
_UNIT = "[张件台套个只辆块座项批组根箱枚支部条]"
_COUNTS = {c: i for i, c in enumerate("零一二三四五六七八九十")} | {"两": 2}
_RULE = re.compile(
    r"(?P<owner>[一-龥]{2,18})?按(?P<scope>[一-龥]{1,8})(?:分别|单独|独立)(?:统计|计算)"
    r"(?P<num>[一-龥]{0,6}(?:合格|通过|达标))率,(?:用|以)该(?P=scope)"
    rf"(?P=num)(?P<unit>{_UNIT})数除以(?P<den>[一-龥]{{2,8}})(?P=unit)数,"
    r"(?P<count>[两二三四五六七八九十2-9]|10)[种类](?P<category>[一-龥]{2,8})合并(?:计算|统计)。"
    rf"(?P=num)率(?:低于|小于)(?P<limit>{_PERCENT})%的(?P=scope),"
    r"(?P<party>[一-龥]{2,32}?)(?:必须|须|应当|需要)"
    r"(?P<action>(?:另交|提交|补交|报送)[一-龥]{0,10}(?:说明|报告|材料|证明|方案))。"
    r"(?:达到|不低于)(?P=limit)%(?:即|就)?(?:可)?免交。?"
)
_AMBIGUOUS = re.compile(
    "不|无|否|未|免|非|除|若|假如|仅|暂|拟|计划|约为|近似|预计|待定|作废|撤销|更正|取消|草案|示例"
)


def _plain(text):
    # Never turn a split number or a superscript into an integer.
    if re.search(r"[0-9]\s+[0-9]", text):
        return ""
    return re.sub(r"\s+", "", text.translate(str.maketrans("，？：％（）", ",?:%()")))


def _scope(row):
    return tuple(
        row.get(k) for k in ("document_id", "document_revision", "sha256", "source")
    )


def _sources(known, ids, rule):
    """Only one native table, with a unique rule and consistent document revisions."""
    docs, locations, tables = {}, set(), []
    for uid, row in known.items():
        if not isinstance(row, dict):
            return None
        did, revision, digest, name = _scope(row)
        loc = row.get("locator")
        if (
            row.get("id") != uid
            or row.get("library") != "internal"
            or row.get("corpus") != "project"
            or row.get("article_label")
            or row.get("validity_status", "unknown") not in ("unknown", "current")
            or not all(
                isinstance(s, str) and s
                for s in (did, digest, name, loc, row.get("text"))
            )
            or not name.lower().endswith(".docx")
            or not re.fullmatch(r"body\[\d+\]", loc)
            or type(revision) is not int
            or revision < 1
            or docs.setdefault(did, _scope(row)) != _scope(row)
            or (did, loc) in locations
            or row.get("offset")
            or row.get("table_overflow")
            or row.get("kind") not in ("table", "paragraph")
            or re.search(
                "草案|示例|作废|撤销|计划|预估|模拟|样例|旧版",
                name + str(row.get("source_heading", "")),
            )
        ):
            return None
        locations.add((did, loc))
        if row["kind"] == "table":
            tables.append(uid)
        # Paragraphs have no authorized projection in this calculation.
        elif row.get("table_rows") or row.get("raw_text", row["text"]) != row["text"]:
            return None
    if len(tables) != 1 or tables[0] not in ids:
        return None
    table = known[tables[0]]
    clause = known[next(iter(ids - set(tables)))]
    if any(len({d[i] for d in docs.values()}) != len(docs) for i in (2, 3)):
        return None
    # A shared column label alone cannot link a separate contract to a ledger.
    linked = _scope(table) == _scope(clause)
    for row in known.values():
        if row is table or row is clause:
            continue
        text = _plain(row["text"])
        if (
            not text
            or re.search(
                r"率|%|免交|更正|作废|撤销|取消|修正|不适用|未执行|无效|示例|草案|试算",
                text,
            )
            or rule["action"] in text
        ):
            return None
        if (
            rule["owner"]
            and _scope(row) == _scope(table)
            and re.search(
                rf"(?:^|[。,]){rule['owner']}(?:会同|联合|与){rule['party']}(?:共同|逐{_UNIT})?"
                r"(?:核对|验收|检验|检查|清点|核验)",
                text,
            )
        ):
            linked = True
    return table if linked else None


def _group(table, rule, target):
    rows = table.get("table_rows")
    if (
        not isinstance(rows, list)
        or len(rows) < 3
        or table.get("table_start_row") != 2
        or table.get("table_group")
        or table.get("table_caption")
        or not all(
            isinstance(row, list) and all(isinstance(x, str) and x for x in row)
            for row in rows
        )
    ):
        return None
    raw = "\n".join(" | ".join(row) for row in rows)
    # documents.block_chunks starts a second window at 1800 characters.
    if (
        raw != table.get("raw_text")
        or len(raw) >= 1800
        or re.search("合计|小计|总计|暂定|预估|作废", raw)
    ):
        return None
    header, *lines = rows
    groups = [
        h
        for h in header
        if h in (rule["scope"], "位置", "地点", "区域", "分区", "所在位置")
    ]
    fields = {rule["num"], rule["den"], rule["category"], *groups}
    if (
        len(groups) != 1
        or len(fields) != 4
        or len(header) != len(set(header))
        or not fields.issubset(header)
        or any(
            not re.fullmatch(r"[一-龥]{0,6}(?:编号|序号|编码)", h)
            for h in set(header) - fields
        )
    ):
        return None
    grouped = {}
    for row in lines:
        if len(row) != len(header):
            return None
        record = dict(zip(header, row))
        group, category = record[groups[0]], record[rule["category"]]
        if (
            not re.fullmatch(r"[一-龥A-Za-z0-9]{1,16}" + rule["scope"], group)
            or not re.fullmatch(r"[一-龥A-Za-z0-9-]{1,24}", category)
            or any(
                not re.fullmatch(r"无|[A-Za-z0-9、-]+", record[h])
                for h in set(header) - fields
            )
        ):
            return None
        pair = []
        for field in ("num", "den"):
            value = re.fullmatch(
                r"(0|[1-9][0-9]{0,8})" + rule["unit"], record[rule[field]]
            )
            if not value:
                return None
            pair.append(int(value[1]))
        bucket = grouped.setdefault(group, {})
        if category in bucket or not pair[1] or pair[0] > pair[1]:
            return None
        bucket[category] = pair
    count = int(rule["count"]) if rule["count"].isdigit() else _COUNTS[rule["count"]]
    selected = grouped.get(target, {})
    if len(selected) != count or any(
        g.keys() != selected.keys() for g in grouped.values()
    ):
        return None
    # The prompt may show just the requested group. Require every row and cell.
    view = "\n".join(
        " | ".join(f"{k}={v}" for k, v in zip(header, row))
        for row in lines
        if row[header.index(groups[0])] == target
    )
    if table["text"] not in (raw, view):
        return None
    return list(selected.values())


def _request(q, rule):
    return re.fullmatch(
        r"(?:请问|请计算|请核算)?(?P<short>[一-龥A-Za-z0-9]{1,16})"
        rf"{rule['scope']}(?:这次|本次)?的?{rule['num']}率(?:是|为|有)?多少[?,。;]"
        r"(?:(?:按|依据|按照|根据)(?:双方的?)?(?:约定|协议|合同|规定),?)?"
        rf"{rule['party']}(?:还|仍)?(?:用不用|需不需要|是否(?:还|仍)?(?:需要|要|须|需)|要不要)"
        rf"(?:为|针对)(?P=short)(?:{rule['scope']})?{rule['action']}[?。]?",
        q,
    )


def _claims(first, second, rule, target, pairs):
    short = target.removesuffix(rule["scope"])
    subject = rf"(?:{target}|{short})" if len(short) >= 2 else target
    metric = rule["num"] + "率"
    claim = re.fullmatch(
        rf"{target}(?:本次|这次)?的?{metric}(?:为|是|:)({_PERCENT})%(.*?)[。.]?", first
    )
    if not claim:
        return False
    nums, dens = zip(*pairs)
    total, base = sum(nums), sum(dens)
    if Decimal(claim[1]) * base != 100 * total:
        return False
    if claim[2]:
        unit = rule["unit"]
        a, b = ("+".join(f"{x}{unit}" for x in column) for column in (nums, dens))
        fraction = rf"\({re.escape(a)}\)[/÷]\({re.escape(b)}\)(?:={total}{unit}[/÷]{base}{unit})?"
        formula = rf"(?:计算(?:方式|方法|公式)?(?:为|是)?:?)?{fraction}"
        if not re.fullmatch(rf"[,;]{formula}|\({formula}\)", claim[2]):
            return False
    duty = (
        "(?:需要|须|必须|应当)"
        if 100 * total < Decimal(rule["limit"]) * base
        else "(?:无需|不必|不需要)"
    )
    return bool(
        re.fullmatch(
            rf"{rule['party']}{duty}(?:为|针对){subject}{rule['action']}。?", second
        )
    )


def rate_support(question, paragraphs, known):
    """True validates both original claims, False rejects the pair, None delegates."""
    if (
        not isinstance(question, str)
        or not isinstance(known, dict)
        or not isinstance(paragraphs, list)
        or len(paragraphs) != 2
        or not all(
            isinstance(p, dict) and isinstance(p.get("text"), str) for p in paragraphs
        )
        or not re.search("[%％]", paragraphs[0]["text"])
    ):
        return None
    # Do not intercept standalone rates, quoted conditions, or unrelated tables.
    rules = [
        (uid, m)
        for uid, row in known.items()
        if isinstance(row, dict)
        and row.get("kind") == "paragraph"
        and isinstance(row.get("text"), str)
        and (m := _RULE.fullmatch(_plain(row["text"])))
    ]
    if len(rules) != 1:
        return None
    uid, rule = rules[0]
    request = _request(_plain(question), rule)
    if (
        not request
        or _AMBIGUOUS.search("".join(rule.groups("")))
        or not 0 < Decimal(rule["limit"]) <= 100
    ):
        return None
    target = request["short"] + rule["scope"]
    tables = [
        key
        for key, row in known.items()
        if isinstance(row, dict)
        and row.get("kind") == "table"
        and isinstance(row.get("raw_text"), str)
        and all(
            x in row["raw_text"]
            for x in (target, rule["num"], rule["den"], rule["category"])
        )
    ]
    if len(tables) != 1:
        return None
    refs = {uid, tables[0]}
    for p in paragraphs:
        ids = p.get("evidence_ids")
        if (
            len(p["text"]) > 500
            or not isinstance(ids, list)
            or len(ids) != 2
            or not all(isinstance(i, str) and i for i in ids)
            or set(ids) != refs
        ):
            return False
    table = _sources(known, refs, rule)
    pairs = table and _group(table, rule, target)
    return bool(
        pairs and _claims(*(_plain(p["text"]) for p in paragraphs), rule, target, pairs)
    )
