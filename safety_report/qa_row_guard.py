"""Restrict fact checking to unambiguous rows of a single cited table."""

import re

_DECISION = re.compile(r"是否|能否|可否|能不能|是不是|够不够|可以|吗|有无资格")
_CONDITION = re.compile(
    r"条件|前提|资格|门槛|阈值|标准|要求|达标|合格|满足|符合|准入|获准|入选"
)
_OTHER = re.compile(
    r"除|以外|不含|不计|忽略|不考虑|不包括|不纳入|例外|豁免|其他|其它|其余|另一|之外|"
    r"假设|如果|假如|分别|各自|各组|各部门|所有|"
    r"相比|对比|比较|相差|差额|合计|总计|累计|汇总|合并|平均|排名|排行|总和|最大|最小|"
    r"同[组类]|各个|各队|各单位|全部|汇集|加上|扣减|减去|相乘|"
    r"最高|最低|相加|相减|一共|共计|[+×÷]|\d\s*[-*/]\s*\d"
)
_LABEL = re.compile(r"(?:小组|班组|团队|组别|组名|部门|科室|处室|单位)(?:名称)?")
_CODE = re.compile(r"(?:[\u4e00-\u9fff]{1,8})?(?:编号|编码|代码)")


def decision_rows(question, text, sources):
    """Use only complete, already visible lines. Never modify the cited records."""
    combined = question + "\n" + text
    if (
        not _DECISION.search(question)
        or not _CONDITION.search(question)
        or _OTHER.search(combined)
    ):
        return sources
    tables = [s for s in sources if s.get("kind") == "table" or s.get("table_rows")]
    if len(tables) != 1:
        return sources
    table = tables[0]
    rows = table.get("table_rows") or []
    if (
        not isinstance(rows, (list, tuple))
        or len(rows) < 3
        or table.get("table_overflow")
        or table.get("offset")
        or table.get("table_group")
        or not isinstance(table.get("text"), str)
    ):
        return sources
    if not all(isinstance(r, (list, tuple)) for r in rows):
        return sources
    header, *body = rows
    if len(header) < 2 or any(
        len(r) != len(header)
        or not all(isinstance(v, str) and not re.search(r"[|\r\n]", v) for v in r)
        for r in rows
    ):
        return sources
    if any(not h.strip() or "=" in h or " / " in h for h in header) or len(
        {h.strip() for h in header}
    ) != len(header):
        return sources
    key = header[0].strip()
    if sum(
        bool(_LABEL.fullmatch(h.strip()) or _CODE.fullmatch(h.strip())) for h in header
    ) != 1 or not (_LABEL.fullmatch(key) or _CODE.fullmatch(key)):
        return sources
    names = [r[0].strip() for r in body]
    if len({name.casefold() for name in names}) != len(names) or any(
        not re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9_-]{2,32}", name)
        or name.isdigit()
        or name == key
        or _OTHER.search(name)
        for name in names
    ):
        return sources
    hits = [i for i, name in enumerate(names) if name in question]
    folded = combined.casefold()
    if len(hits) != 1 or any(
        name.casefold() in folded for j, name in enumerate(names) if j != hits[0]
    ):
        return sources
    index = hits[0]
    name = names[index]
    if re.search(
        rf"[A-Za-z0-9_-]{re.escape(name)}|{re.escape(name)}[A-Za-z0-9_-]",
        combined,
    ):
        return sources
    if re.search(
        r"(?:[与和及、或]|以及)[\u4e00-\u9fffA-Za-z0-9_-]{1,16}(?:组|队|部|室|科|处|单位)",
        combined,
    ):
        return sources
    lines = table["text"].splitlines()
    if lines == [" | ".join(row) for row in rows]:
        selected = "\n".join([lines[0], lines[index + 1]])
    elif lines == [" | ".join(f"{k}={v}" for k, v in zip(header, row)) for row in body]:
        selected = lines[index]
    else:
        return sources
    narrowed = {**table, "text": selected, "table_rows": [header, body[index]]}
    return [narrowed if s is table else s for s in sources]
