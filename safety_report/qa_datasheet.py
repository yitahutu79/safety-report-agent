"""Resolve named safety data sheets and retrieve the requested fields per revision.

The catalog is built from authorized PDF text. Product names are routing hints.
Only the visible original lines can support values and conditions.
"""

import re
import unicodedata
from collections import defaultdict
from decimal import Decimal
from itertools import zip_longest

from .qa_ingredient_rows import ingredient_bonus, ingredient_excerpt
from .qa_ranking import _terms, contains_label
from .qa_sds_fields import field_window

_TITLE = re.compile(
    r"(?:化学品|材料|物质|物料)?安全(?:技术|数据|资料)(?:说明书|表|单)|(?<![a-z])[cm]?sds(?![a-z])|(?:material\s*)?safety\s*data\s*sheet"
)
_NAME = re.compile(
    r"(?m)^[ \t]*(?:\d+(?:\.\d+)*[.、]?[ \t]*)?"
    r"(?:(?:化学品|产品|物质|物品|材料|商品)(?:中文|英文)?名(?:称)?[ \t]*[:：]|注册名称(?:[ \t]*[:：]|[ \t]+)|(?i:product[ \t]*(?:identifier|name)|trade[ \t]*name)[ \t]*[:：])[ \t]*([^\n|]{2,90})"
)
_GRADE = re.compile(
    r"(?<![a-z0-9])([a-z]{1,16}[ _-]*[0-9]{1,6}(?:[.-][0-9]{1,4})?[a-z]{0,4})(?![a-z0-9])"
)
_EXCLUDE = re.compile(
    "项目用量|年用量|入库|出库|台账上|厂内|厂区|储存量|(?<!国家)库存|现场实测|实际采购|合规判定|生产批号|出厂日期|本次采购"
)
_PART = re.compile(r"第(\d{1,2}(?:\.\d+)?)\s*(?:节|部分|章)")
_KEY = re.compile(
    r"^(?:\d+(?:\.\d+)*[.、]?)?([一-龥a-z][一-龥a-z0-9/()°%.,-]{1,24})[:：]"
)
_CHANNEL = re.compile(r"(?<![a-z])(?:adr|rid|adn|imdg|iata)(?![a-z])")
_NOISE = re.compile(
    r"安全技术说明书|安全数据表|安全资料表|化学品名称|产品名称|sds|请问|分别|对照|多少|说明书"
)
_FIELD = re.compile(
    r"(?m)^\s*([一-龥a-zA-Z][一-龥a-zA-Z（）()°℃/%0-9. -]{0,30}?)\s*[:：][ \t]*(.{1,120})$"
)


def norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold()).replace(
        "黏", "粘"
    )


def _key(text):
    return re.sub("[ _-]", "", norm(text))


_NUMBERED = re.compile(
    r"(?i)(?<![a-z])((?:[a-z]{2,20}[ _-]+){1,5})no[ _.-]*(\d{1,4})(?![\d.])"
)
_GENERIC = {
    "product",
    "chemical",
    "safety",
    "fluid",
    "solution",
    "water",
    "liquid",
    "material",
    "lubricant",
    "mixture",
    "cleaner",
    "hydraulic",
    "emulsion",
    "defoamer",
    "oil",
    "type",
    "series",
    "number",
    "grade",
    "release",
    "agent",
}


def _trade(text):
    # Remove trademark glyphs before NFKC turns a trademark into the letters TM.
    return re.sub(
        r"[‐‑–—−]", "-", unicodedata.normalize("NFKC", re.sub("[™®℠]", "", text))
    )


def _numbered_aliases(name):
    # Keep the numeric grade attached to a distinctive part of the trade
    # name. A generic trailing designation like "Oil No. 3" is ambiguous.
    for match in _NUMBERED.finditer(name):
        words = re.findall("[a-z]+", match[1].casefold())
        for i, word in enumerate(words):
            if len(word) >= 3 and word not in _GENERIC:
                yield "".join(words[i:]) + "no" + match[2]


def _catalog(pool):
    docs = defaultdict(list)
    for row in pool:
        if (
            not re.fullmatch(r"page\[\d+\]", row.get("locator") or "")
            or row.get("library") == "public"
            or row.get("article_label")
            or not row.get("document_id")
            or not row.get("document_revision")
        ):
            continue
        docs[(row["source"], row["document_id"], row["document_revision"])].append(row)
    for key, rows in docs.items():
        rows.sort(
            key=lambda h: (
                int(re.match(r"page\[(\d+)\]", h["locator"])[1]),
                h.get("offset", 0),
            )
        )
        page = "\n".join(h["text"] for h in rows if h["locator"] == "page[1]")[:3500]
        if (
            not _TITLE.search(norm(page[:450]))
            and not _TITLE.search(page[:450].casefold())
            and not _TITLE.search(key[0].casefold())
        ):
            continue
        names = [
            re.split(r"\s{2,}(?=\S{1,12}(?:日期|编号))", v.strip())[0]
            for v in _NAME.findall(_trade(page))
        ]
        # Short Chinese names and trade names can differ from the file stem.
        # Do not promote names from a composition table or a later section.
        intro = re.split(r"(?m)^\s*(?:第?二部分|2[.、]\s*[一-龥]|成分/组成)", page)[0]
        for name_list in re.findall(
            r"(?m)^[ \t]*中文(?:别)?名(?:称)?[ \t]*[:：]([^\n]+)", intro
        ):
            names.extend(
                s.strip()
                for s in re.split(r"[;；]", name_list)
                if 3 <= len(s.strip()) <= 45
            )
        stem = re.sub(r"(?i)^i\d{4,}_|\.pdf$", "", _trade(key[0]))
        aliases = set()
        for name in [*names, stem]:
            numbered = set(_numbered_aliases(name))
            if numbered:
                aliases.update(numbered)
                continue
            if name != stem:
                aliases.add(norm(name))
                # A distinct trade name may be followed by a code or a country
                # suffix. Do not match a two-letter brand or a generic adjective.
                for word in re.findall(r"[a-zA-Z]{5,}", name):
                    if word.lower() not in _GENERIC:
                        aliases.add(word.casefold())
            for m in _GRADE.finditer(unicodedata.normalize("NFKC", name).casefold()):
                code = _key(m[1])
                if len(code) >= 3 and not re.fullmatch(
                    r"(?:sds|msds|gb|iso|rev|un|cas|ver|page|no)\d+|(?:h|p|euh)\d{3}[a-z]?",
                    code,
                ):
                    aliases.add(code)
                    suffix = re.match(r"[ _-]+([A-Z]{2})(?![A-Za-z])", name[m.end() :])
                    if suffix:
                        aliases.add(code + suffix[1].casefold())
            for term in re.findall(r"[一-龥]{3,}", name):
                if not _TITLE.search(term) and not re.search(
                    "说明书|化学品|生产商|技术资料", term
                ):
                    aliases.add(term)
        if aliases:
            yield key, rows, aliases


def _labels(line):
    for field in re.split(r"\s{2,}|[|；;]", line.strip()):
        m = _KEY.match(norm(field))
        if m:
            yield re.sub(r"\(.*\)$", "", m[1])


_DATE_FIELD = re.compile(r"(?:最初编制|修订|发行|发布|打印|审核|生效)日期")
_CONSTITUENTS = re.compile(
    r"成分/组成|成分表|危险组分|危险成分|有害物成分|组分表|成分信息|成分名称"
)
_PROPERTIES_HEADER = re.compile(r"理化特性|理化性质|物理和化学|物化性质")


def _sheet_signals(q, body, first, last):
    """Weight fields next to their own section markers, not product headers."""
    score = 0
    if first and (set(_DATE_FIELD.findall(q)) & set(_DATE_FIELD.findall(body))):
        score += 55
    if (
        first
        and re.search("紧急信息|应急电话|联系电话|紧急电话|供货商|供应商|反馈邮箱", q)
        and re.search(
            "紧急信息|应急电话|联系电话|紧急电话|供货商|供应商|电子邮件|@", body
        )
    ):
        score += 30
    if first and "紧急信息服务" in body and re.search("紧急信息|值班|应急联系", q):
        score += 25
    if last and re.search("末页|末尾|最后一页|变更|修改清单", q):
        score += 22
    if (
        re.search("粘度|粘滞率", q)
        and re.search("粘度|粘滞率", body)
        and re.search(r"mm2/(?:s|sec)|cst|mpa[·.]?s", body)
    ):
        score += 35
    if _PROPERTIES_HEADER.search(q) and _PROPERTIES_HEADER.search(body):
        score += 35
    if (
        re.search(r"成分|组分|配方|含量|百分数", q)
        and _CONSTITUENTS.search(body)
        and re.search(r"浓度|含量|%|cas|成分列表", body)
    ):
        score += 48
        if re.search("浓度|百分数|质量分数|比例", q) and re.search(
            "浓度|质量分数|百分数|%w/w", body
        ):
            score += 38
    if re.search("空运|海运|陆运|包装说明", q) and re.search(
        "运输信息|空运|海运|陆运", body
    ):
        score += 34
    elif (
        not re.search("空运|海运|陆运", q)
        and re.search("标[签示]|警示词|危险性说明|危害说明|h代码", q)
        and re.search("标签要素|标示组件|警示词|信号词|危险性说明|危害说明", body)
    ):
        score += 28
        if re.search(r"h\d{3}", body):
            score += 24
    for field in (
        "危险化学品目录",
        "危险化学品名录",
        "分类程序",
        "危险性概述",
        "海洋污染物",
        "参考号",
    ):
        if field in q and field in body:
            score += 32
    return score


def _rank(q, rows, aliases):
    query = _NOISE.sub(" ", q)
    for label in sorted(aliases, key=lambda s: (-len(s), s)):
        query = query.replace(label, " ")
    sections = set(_PART.findall(q))
    terms = set(_terms(query))
    codes = set(re.findall(r"(?<![a-z0-9])[hpeu]\d{3}[a-z]?(?![a-z0-9])", q))
    matches = []
    weights = defaultdict(int)
    current = ""
    for i, h in enumerate(rows):
        lines = h["text"].splitlines()
        body = norm(h["text"])
        title = re.match(r"(?:第)?(\d{1,2}(?:\.\d+)?)(?:部分|节|章|、|[一-龥])", body)
        if title:
            current = title[1]
        labels = {
            key
            for line in lines
            for key in _labels(line)
            if len(key) >= 2 and key in query
        }
        # Avoid treating the product label repeated on every page as the answer.
        cleaned = _NAME.sub("", h["text"])
        score_terms = terms.intersection(_terms(norm(cleaned)))
        for t in score_terms:
            weights[t] += 1
        field_score, _ = field_window(q, h["text"])
        value = 20 * len(labels) + field_score + ingredient_bonus(q, h["text"])
        value += _sheet_signals(
            q, body, h["locator"] == "page[1]", h["locator"] == rows[-1]["locator"]
        )
        if codes:
            value += 30 * sum(contains_label(body, code) for code in codes)
        if sections:
            if current in sections or current.partition(".")[0] in sections:
                value += 10
            if title and title[1] in sections:
                value += 24
        if h["locator"] == "page[1]" and re.search(
            "首页|版本|修订日期|打印日期|编制依据|页脚|发布日期|供应商", q
        ):
            value += 6
        if re.search("页脚|编号", q) and re.search(r"sds[_-].{0,10}\d{5}", body):
            value += 10
        if ("gb/t" in q and "gb/t" in body) or ("cas" in q and "cas" in body):
            value += 18
        if "版本" in q and re.search(r"版本(?:号)?:?\d", body):
            value += 15
        if "末页" in q and h["locator"] == rows[-1]["locator"]:
            value += 12
        matches.append((value, score_terms, i, h))
    ranked = sorted(
        matches,
        key=lambda x: (
            -x[0] - sum(len(t) / weights[t] ** 0.5 for t in sorted(x[1])),
            x[2],
        ),
    )
    selected = []
    for value, terms, _, h in ranked:
        if not terms and value <= 0:
            continue
        selected.append(h)
        if len(selected) >= 3:
            break
    from .qa_sds_window import cover_topics

    return cover_topics(query, rows, selected)


def quoted_sheet_lookup(q):
    """Distinguish a catalogue cited by a product sheet from an article request."""
    return bool(
        re.search(r"(?:说明书|安全数据表|sds)", q, re.IGNORECASE)
        and re.search(r"《[^》]{2,40}(?:表|名录|目录|清单)》", q)
        and not re.search(
            r"第[一二三四五六七八九十百\d]+条|是否合规|适用性|是否合法|^按《|^根据《", q
        )
        and all(
            re.search(r"(?:表|名录|目录|清单)$", name)
            for name in re.findall("《([^》]+)》", q)
        )
    )


_PAGE_EDGE = re.compile(r"封面|首页|第一页|末页|尾页|最后一页")


def _imprint_pages(q, catalog, matches, selected):
    """Bind each explicit cover or closing-page request to its named product.

    A global 'last page' bonus can otherwise evict the cover of another file.
    Keep normal ranking if the product, revision, or page is ambiguous.
    """
    if not _PAGE_EDGE.search(q) or not re.search("公司|单位|厂商|企业|供应商", q):
        return []
    if not re.search("日期|哪一?天|何时|几月|年月日|哪日", q) or re.search(
        "除外|不要|不看|忽略|并非|不是|另查|对比正文|第.?.?部分|浓度|电话|地址|邮箱", q
    ):
        return []
    bindings = {}
    for clause in re.split("[，,、。；;？！?!]", q):
        edges = _PAGE_EDGE.findall(clause)
        if not edges:
            continue
        owners = {}
        for alias, indexes in matches.items():
            if len(indexes) == 1 and contains_label(_key(clause), _key(alias)):
                owners.setdefault(indexes[0], []).append(alias)
        if len(edges) != 1 or len(owners) != 1:
            return []
        idx, names = next(iter(owners.items()))
        if idx in bindings or idx not in selected:
            return []
        rows = catalog[idx][1]
        first = edges[0] in ("封面", "首页", "第一页")
        locator = "page[1]" if first else rows[-1]["locator"]
        page = [h for h in rows if h["locator"] == locator]
        if len(page) != 1 or page[0].get("library") != "internal":
            return []
        text = page[0]["text"]
        if not re.search(r"公司|单位|厂商|企业|供应商", text) or not re.search(
            r"\d{4}\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}", text
        ):
            return []
        tag = min(names, key=lambda s: (-len(s), s))
        bindings[idx] = dict(
            page[0], qa_datasheet=True, qa_product=tag, qa_imprint=True
        )
    pages = list(bindings.values())
    if set(bindings) != selected or sum(len(p["text"]) + 65 for p in pages) > 1760:
        return []
    return pages


def datasheet_hits(question, pool, limit):
    """Reserve an independent budget for each unambiguously identified file."""
    q = re.sub(r"no\.(?=\d)", "no", norm(_trade(question)))
    if "《" in q:
        if not quoted_sheet_lookup(q):
            return None
        q = re.sub(r"《([^》]+)》", r" \1 ", q)
    if _EXCLUDE.search(q) or ".pdf" in q or limit < 1:
        return None
    if not any(
        (
            h.get("locator") == "page[1]"
            and (
                _TITLE.search(norm(h.get("text", "")[:450]))
                or _TITLE.search(h.get("text", "")[:450].casefold())
            )
        )
        or _TITLE.search(h.get("source", "").casefold())
        for h in pool
    ):
        return None
    catalog = list(_catalog(pool))
    if not catalog:
        return None
    matches = defaultdict(list)
    compact = _key(_TITLE.sub(" ", q))
    for idx, (_, _, aliases) in enumerate(catalog):
        for alias in aliases:
            if (len(alias) < 3 and not re.fullmatch(r"[一-龥]{2}", alias)) or alias in {
                "产品名称",
                "化学品名称",
                "混合物",
                "液压油",
                "润滑油",
            }:
                continue
            code = _key(alias)
            if re.fullmatch(r"(?:h|p|euh)\d{3}[a-z]?", code):
                continue
            if re.search(r"no\d+$", code) and re.search(
                re.escape(code) + r"\.\d", compact
            ):
                continue
            if contains_label(compact, code) or contains_label(q, alias):
                matches[alias].append(idx)
    selected = {indexes[0] for indexes in matches.values() if len(indexes) == 1}
    if len({catalog[i][0][0] for i in selected}) != len(selected):
        return []
    # Never merge different revisions with the same matching designation.
    if (
        not selected
        and matches
        and any(
            re.search(r"\d", alias) and len({catalog[i][0][1] for i in indexes}) == 1
            for alias, indexes in matches.items()
        )
    ):
        return []
    if not selected or len(selected) > min(limit, 4):
        return None
    if (
        len(selected) < 2
        and re.search("两款|两种(?:产品|物料|化学品)|两份|另一款|各文件", q)
    ) or (len(selected) < 3 and re.search("三款|三份", q)):
        return None
    if (
        not _TITLE.search(q)
        and len(catalog) < len({h.get("document_id") for h in pool})
        and not re.search(
            r"说明书|理化|闪点|熔点|沸点|密度|危险性|颜色|粘度|供应商|修订|毒性|生态|运输|成分|第\d+部分",
            q,
        )
    ):
        return None
    from .qa_openrag import structured_review

    if structured_review() and not _CHANNEL.search(q):
        pages = _imprint_pages(q, catalog, matches, selected)
        if pages:
            return pages
    routed = []
    for idx in sorted(selected):
        _, rows, aliases = catalog[idx]
        if _CHANNEL.search(q):
            from .qa_transport import transport_hits

            local = transport_hits(question, rows)
            if not local:
                return []
            headings = {r["qa_transport_heading_id"]: r["qa_transport"] for r in local}
            ids = {r["id"] for r in local}
            for header in rows:
                if header["id"] in headings and header["id"] not in ids:
                    local.append(
                        dict(header, qa_transport_heading=headings[header["id"]])
                    )
            if len(local) * len(selected) > limit:
                return []
        else:
            local = _rank(q, rows, aliases)
        if not local:
            # Never broaden an unambiguous product request when the named
            # sheet has no field matching the question.
            if len(selected) == 1:
                return rows[:1]
            local = rows[:1]
        identifiers = sorted(
            [alias for alias, values in matches.items() if values == [idx]],
            key=lambda label: (not bool(re.search(r"\d", label)), -len(label), label),
        )
        tag = identifiers[0]
        routed.append([dict(h, qa_datasheet=True, qa_product=tag) for h in local])
    return [h for group in zip_longest(*routed) for h in group if h is not None][:limit]


def pack_datasheets(question, hits):
    from .qa_packing import _clip
    from .qa_sds_window import topical_lines

    if hits and all(h.get("qa_imprint") for h in hits):
        return hits
    q = norm(question)
    count = len({h["document_id"] for h in hits})
    budget = 2048 if count > 1 else 1760
    priority = min(len(hits), max(count * 2, 3))
    packed = []
    for i, row in enumerate(hits):
        if (
            i >= max(count * 2, 4)
            and not (row.get("qa_transport_heading") or row.get("qa_transport"))
        ) or budget < 70:
            break
        cap = min(600, (budget // max(count - i, 1)) - 65)
        if not (row.get("qa_transport_heading") or row.get("qa_transport")):
            reserved = min(350, 2048 // priority)
            cap = min(cap, budget - max(0, priority - i - 1) * reserved - 65)
        if cap < 60:
            break
        _, extract = field_window(q, row["text"])
        extract = ingredient_excerpt(q, row["text"]) or extract
        if row.get("qa_transport") or row.get("qa_transport_heading"):
            extract = None
        text = extract or row["text"]
        # Remove layout padding, never merge separate lines or columns.
        lines = [
            re.sub(r"[ \t]{2,}", "  ", line.strip())
            for line in text.splitlines()
            if line.strip()
        ]
        matched = [
            j
            for j, line in enumerate(lines)
            if any(k in q and len(k) >= 2 for k in _labels(line))
        ]
        if (
            matched
            and not extract
            and len(lines) > 5
            and not row.get("qa_transport")
            and not _PART.search(q)
            and not re.search(
                "品名|英文|用途|标识|联系|服务|电话|邮箱|版本|编制|修订|发行|生效|参考号|登记号|分类",
                q,
            )
        ):
            chosen = {k for j in matched for k in (j, j + 1) if k < len(lines)}
            # Preserve other requested fields even when their printed labels
            # differ or the code list is on the line before a matching label.
            from .qa_sds_fields import alternate_fields

            aliases = alternate_fields(q)
            chosen.update(
                j
                for j, line in enumerate(lines)
                if any(pattern.search(norm(line)) for pattern in aliases)
            )
            if re.search("修订日期|打印日期|版本|发布日期|页脚", q):
                chosen.update(
                    k
                    for k, line in enumerate(lines)
                    if re.search("修订日期|打印日期|版本|发布日期|SDS_", line)
                )
            if len(chosen) >= 2:
                lines = [lines[k] for k in sorted(chosen)]
        if row.get("qa_transport_heading"):
            lines = [
                line
                for line in lines
                if _CHANNEL.fullmatch(norm(line)) or norm(line) == "adr/rid"
            ]
        if row.get("qa_transport"):
            lines = [row["qa_transport"], *lines]
        text = "\n".join(lines)
        if not (row.get("qa_transport_heading") or row.get("qa_transport")):
            text = topical_lines(q, text, cap) or _clip(q, text, cap)
        elif len(text) > cap:
            text = _clip(q, text, cap)
        if not text or len(text) > budget:
            continue
        packed.append({**row, "text": text})
        budget -= len(text) + 65
    return packed


# Values must be literal fields on the same source line. Shared header units,
# multiple test conditions and open-ended chemistry comparisons go to the reader.
_PROPERTIES = (
    "闪点",
    "熔点",
    "沸点",
    "凝固点",
    "凝点",
    "自燃温度",
    "引燃温度",
    "分解温度",
    "颜色",
    "气味",
    "物理状态",
    "水溶性",
    "相对密度",
    "比重",
    "蒸气密度",
    "密度",
    "运动粘度",
    "动力粘度",
    "粘度",
    "蒸气压",
    "饱和蒸气压",
    "爆炸上限",
    "爆炸下限",
)
_NO_LOOKUP = re.compile(
    "是否安全|依据|标准|理由|为何|为什么|怎么处理|注意|急救|灭火|方法|步骤|成分|"
    "用途|运输|存放|储存|危害|危险|报告|供应商|版本|日期|编号|适用|计算|换算|分别采用|差值|相差|"
    "分类|警示|标签|化学式|外观|形态|形状|性状|溶解度|毒性|反应|有机溶剂|ph值?|含量|组分|成份|气味阈值"
)
_TEMP = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)°c")
_READING = re.compile(
    r"([+-]?\d+(?:\.\d+)?)(°c|克/cm3|g/cm3|g/ml|kg/m3|mm2/s|mpa|kpa|pa)(?:\(([+-]?\d+(?:\.\d+)?)°c\))?[。;]?"
)


def _prop_fields(q):
    fields = []
    for field in sorted(_PROPERTIES, key=len, reverse=True):
        if field in q:
            fields.append(field)
            q = q.replace(field, " ")
    return fields


def lookup_properties(question, known):
    q = norm(question)
    if (
        not known
        or not all(
            v.get("qa_datasheet") and v.get("qa_product") for v in known.values()
        )
        or _NO_LOOKUP.search(q)
        or _PART.search(q)
    ):
        return None
    fields = _prop_fields(q)
    if not 1 <= len(fields) <= 3:
        return None
    groups = defaultdict(list)
    for key, h in known.items():
        groups[(h["document_id"], h["document_revision"], h["source"])].append((key, h))
    if len(groups) * len(fields) > 8 or len(
        {items[0][1]["qa_product"] for items in groups.values()}
    ) != len(groups):
        return None
    conditions = set(_TEMP.findall(q))
    compare = re.search("最高|最低|较高|较低|更高|更低", q)
    if compare and (len(groups) < 2 or len(fields) != 1):
        return None
    if re.search(
        "相同|一致|区别|差异|分别是什么含义|哪个大|哪款大|哪种大|更大|更小|是否", q
    ):
        return None
    output = []
    readings = []
    for records in groups.values():
        tag = records[0][1]["qa_product"].upper()
        for field in fields:
            facts = {}
            for key, h in records:
                for line in h["text"].splitlines():
                    match = _FIELD.fullmatch(line)
                    if match and norm(match[1]) == field:
                        facts[norm(match[2])] = (match[2].strip(), key)
            if len(facts) != 1:
                return None
            value, (raw, key) = next(iter(facts.items()))
            if not raw or re.search(
                "[|:：]|未提供|未知|没有|不详|无可|无数据|无资料", raw
            ):
                return None
            reading = _READING.fullmatch(value)
            if conditions and not conditions.issubset(_TEMP.findall(value)):
                # A measured value at another temperature cannot answer
                # a request at the given condition. No interpolation.
                if (
                    len(fields) == len(groups) == 1
                    and _TEMP.search(value)
                    and field in ("密度", "运动粘度", "粘度", "动力粘度")
                ):
                    return {
                        "paragraphs": [],
                        "missing": [
                            "当前证据不能确认所问温度下的"
                            + field
                            + "，请核对相应温度的测试记录。"
                        ],
                    }
                return None
            if compare:
                if not reading:
                    return None
                readings.append((Decimal(reading[1]), reading[2], reading[3]))
            if field not in ("颜色", "气味", "物理状态", "水溶性") and not re.search(
                r"\d", raw
            ):
                return None
            text = (
                (tag + "的" if len(groups) > 1 else "")
                + field
                + "为"
                + raw.rstrip("。")
                + "。"
            )
            output.append({"text": text, "evidence_ids": [key]})
    if compare:
        if len({v[1:] for v in readings}) != 1 or len({v[0] for v in readings}) != len(
            readings
        ):
            return None
        position = (min if "低" in compare[0] else max)(
            range(len(readings)), key=lambda i: readings[i][0]
        )
        # Keep the directly cited measurement in the same clause and include
        # every comparison source with it.
        winner = output[position]
        winner["text"] = winner["text"][:-1] + "，在所比较的产品中" + compare[0] + "。"
        winner["evidence_ids"] = [p["evidence_ids"][0] for p in output]
    return {"paragraphs": output, "missing": []}
