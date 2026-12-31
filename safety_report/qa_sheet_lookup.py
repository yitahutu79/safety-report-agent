"""Exact, citation-preserving projections of already authorized Excel evidence.

Only values in the current evidence text may be projected. Never recover a
hidden column from raw_text, read a workbook, or infer compliance or history.
"""

import re
import unicodedata
from itertools import product

_INSPECTIONS = {
    "外部检验": "外检",
    "内部检验": "内检",
    "定期检验": "定检",
    "年度检验": "年检",
}
_CODE = re.compile(
    r"(?<![a-z0-9])(?=[a-z0-9-]*\d)(?=[a-z0-9-]*[a-z])[a-z0-9]+(?:-[a-z0-9]+)*"
)
_UNIT = re.compile(r"(?<!\d)(\d{1,4})(?:号(?!码)|#)")
_DATE = re.compile(r"^(?:19|20)\d{2}[-./年]\d{1,2}[-./月]\d{1,2}日?(?:\s.*)?$")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})年")
_LOCATION = re.compile(r"位置|地点|场所|部位|区域|车间|产线")
_ASSET_NAME = re.compile(r"(?:设备|器具|产品|物品|资产|设施)?名称")
_INSTALLATION = re.compile(
    r"(?:设备)?安装(?:/使用)?(?:位置|地点|场所|部位|区域|管路|管道)"
)
_ASK_INSTALLATION = re.compile(r"(?:安装|装设|装)(?:在|于)?(?:哪|什么|何处)")
_IDENTIFIER = r"[a-z0-9]+(?:[-.][a-z0-9]+)*"
_ID_LIST = rf"{_IDENTIFIER}(?:(?:和|与|、|,|及){_IDENTIFIER})*"
_IDENTITY = re.compile(
    r"名称|编号|代码|型号|设备号|项目|车牌|标识|" + _LOCATION.pattern
)
_DATE_SUFFIX = re.compile(r"日期$|时间$|年月$")
_NUMBER_SUFFIXES = ("编号", "号码", "证号", "号", "证书编号", "证书号码", "证件号码")
_CERTIFICATE = re.compile(
    r"(.+?证(?:书)?)(?:的?(?:" + "|".join(_NUMBER_SUFFIXES) + r"))?"
)
_PRESENCE = re.compile(
    r"有|无|是|否|已?具备|未提供|已提供|齐全|缺失|没有|未登记|未填写|[-—/]+"
)
_LATER = re.compile(r"后来|以后|后续|随后|补齐|补办|补录|重新办理|换证|变更")
_COMPLEX = re.compile(
    r"合规|符合|原因|为什么|建议|判定|计算|过期|有效|最近|最新|全部|所有|统计|总共|多少台|风险|如何处理|能否使用|截至|目前|当前"
)
_INSPECTION_ACTOR = re.compile(
    r"由谁|(?:哪一?(?:家|个|所)|什么)(?:计量|检测|检验|检定|校准|校验)?(?:机构|单位|部门)"
    r"|(?:检定|校准|校验|检测|检验)(?:机构|单位|部门)(?:名称)?(?:是|为)?(?:谁|哪|什么)"
)
_INSPECTION_ACTION = re.compile(r"检定|校准|校验|检测|检验")
_QUESTION_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})年(?:(\d{1,2})月(?:(\d{1,2})日)?)?")
_RECORDED_DATE = re.compile(r"^((?:19|20)\d{2})[-./年](\d{1,2})[-./月](\d{1,2})日?")
_ASK_CELL_STATE = re.compile(r"留空|空白|未填写|是否为空")


def _norm(value):
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())
    for expanded, short in _INSPECTIONS.items():
        s = s.replace(expanded, short)
    return s


def _visible_cells(row):
    # The packing step may have omitted fields. Only parse the visible projection.
    for pair in row["text"].splitlines()[-1].split(" | "):
        key, sep, value = pair.partition("=")
        if sep and key and key in row["sheet_headers"].values():
            yield key, value.strip()


def _fields(row):
    headers = list(row["sheet_headers"].values())
    fields = {}
    for key, value in _visible_cells(row):
        if key in fields or headers.count(key) != 1:
            fields[key] = None  # repeated title cannot resolve a unique column
        else:
            fields[key] = value
    return fields


def _confirmed_blank(row, key):
    """Confirm an explicitly visible blank against the same original cell address."""
    index = re.search(r":row\[(\d+)\]$", row.get("locator", ""))
    columns = [col for col, label in row["sheet_headers"].items() if label == key]
    if not index or len(columns) != 1:
        return False
    address = re.escape(columns[0] + index[1])
    return bool(re.search(
        rf"(?:^| \| ){address}=[ \t]*(?= \| [A-Z]{{1,3}}\d+=|$)",
        row.get("raw_text", ""),
    ))


def _targets(q, keys):
    # An explicit header wins over aliases. Never choose between tied columns.
    labels = {}
    for key in keys:
        name = _norm(key)
        if len(name) < 2:
            continue
        cert = _CERTIFICATE.fullmatch(name)
        labels.setdefault(name, set()).add((0, key, bool(cert and name != cert[1])))
        if "/" in name:
            for part in name.split("/"):
                # A bare "编号" could refer to any of several columns.
                if len(part) >= 3 and _IDENTITY.search(part):
                    labels.setdefault(part, set()).add((1, key, False))
        if len(name) > 2 and _DATE_SUFFIX.search(name):
            for suffix in ("日期", "时间", "年月"):
                labels.setdefault(name[:-2] + suffix, set()).add((1, key, False))
        if cert:
            base = cert[1]
            # A presence column may explain a gap, but cannot supply a number.
            priority = 2 if name == base else 1
            for suffix in _NUMBER_SUFFIXES:
                for joiner in ("", "的"):
                    label = base + joiner + suffix
                    labels.setdefault(label, set()).add((priority, key, True))
        elif len(name) > 2 and name.endswith("编号"):
            for suffix in ("号", "号码"):
                labels.setdefault(name[:-2] + suffix, set()).add((1, key, False))
    # Longest header first: "下次检验日期" alone must not also request "检验日期".
    selected = []
    numbers = {}
    selectors = {}
    remaining = q
    for label in sorted(labels, key=lambda s: (len(s), s), reverse=True):
        if label in remaining:
            candidates = labels[label]
            priority = min(rank for rank, *_ in candidates)
            best = [
                (key, number) for rank, key, number in candidates if rank == priority
            ]
            if len(best) != 1:
                return None
            key, number = best[0]
            if re.search(
                re.escape(label) + r"的?(?:编号|号码|证号|日期|时间|价格|出处|期限)",
                remaining,
            ):
                return None
            if number:
                numbers[key] = _CERTIFICATE.fullmatch(_norm(key))[1]
            # An explicitly supplied identifier is a constraint, even if it
            # is entirely numeric. Never fall back to a similar row by location.
            values = set()
            if re.search(r"(?:编号|代码|型号|设备号|标识)$", label):
                # A heading can qualify an entire list. Match every identifier
                # against that same column, never a coincidental code elsewhere.
                pattern = re.escape(label) + rf"(?:为|是|[:=])?({_ID_LIST})"
                for group in re.findall(pattern, remaining):
                    values.update(re.findall(_IDENTIFIER, group))
            if values:
                selectors.setdefault(key, set()).update(values)
            else:
                selected.append(key)
            remaining = remaining.replace(label, " ")
    # A named expiry column is a direct lookup. Inferring expiry is not.
    if "到期" in remaining:
        return None
    if _ASK_INSTALLATION.search(remaining):
        locations = [key for key in keys if _INSTALLATION.fullmatch(_norm(key))]
        if len(locations) != 1:
            return None
        selected.extend(locations)
    if "检验日期" in keys and re.search(
        r"(?:内检|外检|定检|年检|检验)的?(?:日期|时间|在哪天)", remaining
    ):
        selected.append("检验日期")
    return list(dict.fromkeys(selected)), numbers, selectors


def _anchors(q, row, selectors):
    found = []
    satisfied = set()
    # Duplicate model headings cannot be projected, but a literal model
    # appearing in either visible cell can identify the row.
    for key, value in _visible_cells(row):
        if not _IDENTITY.search(key):
            continue
        name = _norm(value)
        if name in selectors.get(key, ()):
            satisfied.add(key)
            found.append(value)
        elif (
            len(name) >= 2
            and not name.isdigit()
            and name in q
            or _UNIT.fullmatch(name)
            and name.replace("#", "号") in q
        ):
            found.append(value)
    return list(dict.fromkeys(found)) if satisfied == selectors.keys() else []


def _gap(reason):
    return {"paragraphs": [], "missing": [reason]}


def _inspection_actor_lookup(q, rows, keys, role):
    """Use only the actor and date columns for the requested inspection activity."""
    from .knowledge_qa import _supported_clauses, _supported_facts

    targets = _targets(q, keys)
    if targets is None:
        return None
    _, _, selectors = targets
    dates = list(_QUESTION_DATE.finditer(q))
    if len(dates) > 1:
        return None
    expected = tuple(int(v) for v in dates[0].groups() if v) if dates else ()
    codes = set(_CODE.findall(q))
    candidates = []
    for row, fields in rows:
        anchors = _anchors(q, row, selectors)
        if not anchors or not (selectors or any(len(value) >= 4 for value in anchors)):
            continue
        if codes and not codes.issubset(_CODE.findall(" ".join(map(_norm, anchors)))):
            continue
        if expected and not any(
            tuple(map(int, match.groups()))[:len(expected)] == expected
            for key, value in fields.items()
            if value and _norm(key) in {role + "日期", role + "时间"}
            if (match := _RECORDED_DATE.match(_norm(value)))
        ):
            continue
        candidates.append((row, fields))
    if len(candidates) != 1:
        return None
    row, fields = candidates[0]
    columns = [
        key for key in row["sheet_headers"].values()
        if re.fullmatch(r"(?:计量)?" + role + r"(?:实施|服务)?(?:机构|单位|部门)(?:名称)?", _norm(key))
    ]
    if len(columns) > 1:
        return None
    actor = fields.get(columns[0]) if columns else None
    if not actor:
        return _gap(
            f"当前对应记录未提供可核对的{role}机构名称。"
            f"生产厂家和证书编号不能替代机构名称，请核对{role}证书或原始记录。"
        )
    if len(actor) > 90 or _PRESENCE.fullmatch(actor):
        return None
    text = f"{columns[0]}为{actor}。"
    if _supported_facts(text, [row]) and _supported_clauses(text, [row]):
        return {"paragraphs": [{"text": text, "evidence_ids": [row["id"]]}], "missing": []}
    return None


def sheet_lookup(question, known):
    """Answer direct column lookups; defer ambiguous or interpretive queries."""
    from .knowledge_qa import _supported_clauses, _supported_facts

    q = _norm(question)
    if not q or _COMPLEX.search(q):
        return None
    titles = re.findall(r"《([^》]+)》", q)
    if len(titles) > 1:
        return None
    q = re.sub(r"《[^》]+》", " ", q)
    modes = {m for m in _INSPECTIONS.values() if m in q}
    rows = []
    all_rows = []
    for row in known.values():
        if (
            not row.get("sheet_headers")
            or row.get("cell_address")
            or not (row.get("locator") or "").startswith("xl/worksheets/")
            or not row.get("text", "").strip()
            or not row.get("sheet_name")
        ):
            continue
        if titles and titles[0] not in _norm(row.get("source", "")):
            continue
        if row["sheet_name"].strip() not in row["text"]:
            continue
        fields = _fields(row)
        if fields:
            all_rows.append((row, fields))
            name = _norm(row["sheet_name"])
            if not modes or any(mode in name for mode in modes):
                rows.append((row, fields))
    if _INSPECTION_ACTOR.search(q):
        roles = set(_INSPECTION_ACTION.findall(q))
        if len(roles) == 1:
            return _inspection_actor_lookup(
                q, all_rows,
                {label for row, _ in all_rows for label in row["sheet_headers"].values()},
                roles.pop(),
            )
    if not rows:
        return None
    # A short rule with an exception is one field. Project it intact only
    # when the sheet, category and requested condition identify one record.
    if re.search(r"无法|不能|不便", q) and re.search(r"如何|怎么|哪里|何处", q):
        matches = [
            (row, value)
            for row, fields in rows
            if _norm(row["sheet_name"]) in q
            and any(
                fields.get(k) and len(fields[k]) >= 3 and _norm(fields[k]) in q
                for k in ("分类", "项目", "事项")
            )
            for label, value in fields.items()
            if label.endswith(("规定", "要求")) and value and len(value) <= 180
            and any(m[0] in _norm(value) for m in re.finditer(r"(?:无法|不能|不便)[\u4e00-\u9fff]{2}", q))
        ]
        if len(matches) == 1:
            row, rule = matches[0]
            if _supported_clauses(rule, [row]) and _supported_facts(rule, [row]):
                return {"paragraphs": [{"text": rule, "evidence_ids": [row["id"]]}], "missing": []}
    keys = {label for row, _ in rows for label in row["sheet_headers"].values()}
    parts = re.findall(r"([^?。；;]+)\?", q)
    if len(parts) > 1 and any(not match or not match[0] for match in (_targets(part, keys) for part in parts)):
        # A partial projection must not consume the whole question.
        return None
    targets = _targets(q, keys)
    if not targets:
        return None
    requested, number_fields, selectors = targets
    if not requested or len(requested) > 5:
        return None
    years = set(_YEAR.findall(q))
    if len(years) > 1 or re.search(r"\d{4}年\d{1,2}月", q):
        return None
    year = next(iter(years), "")
    if year and (not modes or "计划" in q or requested == ["下次检验日期"]):
        return None
    codes = set(_CODE.findall(q))
    numeric_ids = {v for values in selectors.values() for v in values if v.isdigit()}
    codes.update(numeric_ids)
    # A location may contain its own code. Require the location and product
    # on the same row, not two independent rows that each match one token.
    locations = {
        _norm(v)
        for _, fields in rows
        for k, v in fields.items()
        if v and _LOCATION.search(k) and _norm(v) in q and _CODE.search(_norm(v))
    }
    if len(locations) > 1:
        return None
    codes -= set(_CODE.findall(" ".join(locations)))
    # A capacity or type in an equipment name can look like a second ID.
    # Keep that full name as a condition on each row, not a separate asset.
    asset_names = {
        _norm(v)
        for _, fields in rows
        for k, v in fields.items()
        if v
        and _ASSET_NAME.fullmatch(_norm(k))
        and _norm(v) in q
        and _CODE.search(_norm(v))
        and set(_CODE.findall(_norm(v))) <= codes
        and not _CODE.fullmatch(_norm(v))
    }
    name_codes = set(_CODE.findall(" ".join(asset_names)))
    if len(asset_names) == 1 and codes - name_codes:
        codes -= name_codes
    else:
        asset_names.clear()
    numbers = set(_UNIT.findall(q))
    if len(numbers) > 1:
        return None
    matches = {}
    pending = False
    for row, fields in rows:
        anchors = _anchors(q, row, selectors)
        if locations and not any(
            v and _LOCATION.search(k) and _norm(v) in locations
            for k, v in fields.items()
        ):
            continue
        if asset_names and not any(
            v and _ASSET_NAME.fullmatch(_norm(k)) and _norm(v) in asset_names
            for k, v in fields.items()
        ):
            continue
        if not anchors or not (
            selectors
            or codes
            or numbers
            or len(anchors) > 1
            or any(len(a) >= 4 for a in anchors)
        ):
            continue
        ids = set(_CODE.findall(" ".join(map(_norm, anchors))))
        ids.update(numeric_ids.intersection(map(_norm, anchors)))
        if codes and not ids & codes:
            continue
        if numbers and not numbers.intersection(
            _UNIT.findall(" ".join(map(_norm, anchors)))
        ):
            continue
        if year:
            actual = fields.get("检验日期") or ""
            planned = fields.get("下次检验日期") or ""
            if not (_DATE.fullmatch(actual) and actual.startswith(year)):
                pending |= bool(_DATE.fullmatch(planned) and planned.startswith(year))
                continue
        sheet_modes = {m for m in modes if m in _norm(row["sheet_name"])}
        if len(sheet_modes) > 1 or len(ids & codes) > 1:
            return None
        pair = (next(iter(sheet_modes), ""), next(iter(ids & codes), ""))
        if pair in matches:
            return None
        matches[pair] = (row, fields, anchors)
    if not matches:
        if pending and not codes:
            return _gap(
                f"命中行中的下次检验日期不能证明已在{year}年完成检验。请补充该年度实际检验记录，核对检验日期和报告编号。"
            )
        return None
    if (
        len(
            {
                (
                    r.get("library"),
                    r.get("document_id"),
                    r.get("source"),
                    r.get("document_revision"),
                )
                for r, *_ in matches.values()
            }
        )
        != 1
    ):
        return None
    # A complete, unambiguous mapping is required. Never substitute the first hit.
    if set(matches) != set(product(modes or [""], codes or [""])):
        return None
    if (
        len(modes) > 1
        and not codes
        and not set.intersection(*(set(a) for _, _, a in matches.values()))
    ):
        return None
    if _LATER.search(q):
        if not all(
            fields.get(key) for _, fields, _ in matches.values() for key in requested
        ):
            return None
        if not any(
            _LATER.search(label)
            for r, *_ in matches.values()
            for label in r["sheet_headers"].values()
        ):
            return _gap(
                f"命中行仅反映{'、'.join(requested)}的登记情况，无法确认事后是否补齐或发生变更及其日期。请补充注明日期的后续记录。"
            )
        return None
    results = []
    missing = []
    # Prefixes are common in serial numbers. Sort by whole identifiers so that
    # asking for AB100 before AB10 does not tie both at the first position.
    order = {}
    for match in re.finditer(_IDENTIFIER, q):
        order.setdefault(match[0], match.start())
    for pair in sorted(
        matches, key=lambda key: (order.get(key[1], -1), q.find(key[0]))
    ):
        row, fields, anchors = matches[pair]
        projection = []
        blank = []
        gaps = []
        title = row["sheet_name"].strip()
        names = "、".join(a for a in anchors if _norm(a) != _norm(title))
        subject = f"{title}（{names}）" if names else title
        for key in requested:
            value = fields.get(key)
            if key in fields and value is None:  # Ambiguous duplicate column.
                return None
            if key in number_fields and (
                not value
                or _PRESENCE.fullmatch(value.strip())
                or _norm(key) == number_fields[key]
            ):
                gaps.append(f"无法核对{number_fields[key]}的证号，有无登记不能代替证号")
                continue
            if not value:
                if key in fields and _ASK_CELL_STATE.search(q) and _confirmed_blank(row, key):
                    blank.append(key)
                    continue
                if len(requested) == 1:
                    return None
                gaps.append(f"无法确认“{key}”栏的填报状态" if _ASK_CELL_STATE.search(q) else f"缺少{key}")
                continue
            if len(value) > 90 or (_DATE_SUFFIX.search(key) and value.isdigit()):
                return None
            if value not in anchors:
                projection.append(key)
        if gaps:
            missing.append(
                f"{subject}的可见记录{'，'.join(gaps)}。请补充相应原始记录。"
            )
        if not projection and not blank:
            if gaps:
                continue
            return None
        if year and "检验日期" not in projection:
            projection.append("检验日期")
        body = "，".join(
            f"{k}栏留空" if k in blank else f"{k}为{v}"
            for k, v in fields.items() if k in projection or k in blank
        )
        text = f"{subject}记录的{body}。"
        if not _supported_facts(text, [row]) or not _supported_clauses(text, [row]):
            return None
        results.append({"text": text, "evidence_ids": [row["id"]]})
    return {"paragraphs": results, "missing": missing}
