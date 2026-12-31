"""Resolve explicit row names and source columns for computed results only."""

import re
from collections import defaultdict

from .documents import tokens

_SUBJECT = re.compile(
    r"(?:.*(?:编号|单号|批号|代码|代号|姓名|名称|班组|组别|组名|品名|型号|品种|机型)|"
    r"项目|产品|设备|物料|对象|站点|部门|工序|人员|客户|供应商|场地|品类|团队|门店|仓库)"
)
_KEY = re.compile(r"[一-龥A-Za-z]{1,12}(?:号|代码|编码|ID)")
_LABEL = re.compile(r"[一-龥]{2,18}|[A-Za-z]+[-_]?[0-9]{1,14}")
_COLUMN = re.compile(r"[一-龥]{2,12}")
_UNSAFE = re.compile(
    r"批准|通过|许可|符合|合规|禁止|无需|允许|必须|应当|可以|违法|安全|达标|"
    r"是否|假设|已经|实测|至少|至多|少于|多于|超过|最多|最少|不低|不超|如果|可能|估计"
)


def _matches(value, text):
    if not _LABEL.fullmatch(value):
        return False
    if value.isascii():
        return bool(
            re.search(r"(?<![a-zA-Z0-9])" + re.escape(value) + r"(?![a-zA-Z0-9])", text)
        )
    return value in text


def lookup_paths(question, rows):
    """Navigation only, reconstructed from the same rendered table rows.

    Point from literal question terms to row ordinals. List all exact matches.
    Never join on a name, count or approximate string.
    """
    tables = {}
    for i, row in enumerate(rows, 1):
        lines = row["text"].splitlines()
        if not lines or not any(re.search(r"\[F\d+\]", line) for line in lines):
            continue
        records = []
        for line in lines:
            cells = line.split(" | ")
            if len(cells) < 2 or any(c.count("=") != 1 for c in cells):
                break
            fields = dict(cell.split("=", 1) for cell in cells)
            if (
                len(fields) != len(cells)
                or "" in fields
                or records
                and list(fields) != list(records[0])
            ):
                break
            records.append(fields)
        else:
            tables[f"E{i}"] = records
    paths = []
    for ref, records in tables.items():
        for i, record in enumerate(records, 1):
            matches = [k + "=" + v for k, v in record.items() if _matches(v, question)]
            if not matches:
                continue
            positions = [f"{ref}第{i}行"]
            for key, code in record.items():
                if not _KEY.fullmatch(key) or not re.fullmatch(
                    r"[A-Za-z]+[-_]?\d{1,14}", code
                ):
                    continue
                for other, group in tables.items():
                    if other == ref:
                        continue
                    dest = [j for j, r in enumerate(group, 1) if r.get(key) == code]
                    if len(dest) == 1 and sum(r[key] == code for r in records) == 1:
                        positions.append(f"{key}={code} 见{other}第{dest[0]}行")
            paths.append(["、".join(matches), *positions])
            if len(paths) > 8:
                return None
    return paths or None


def bind_rows(locations, refs, known, sentence, question):
    """Reject a singular named subject if its operands come from another row.

    Multi-row allocations can consume earlier records. This check deliberately
    does not infer a filter for aggregates, comparisons or unlabelled tables.
    """
    selected = defaultdict(set)
    for ref in refs:
        if ref in locations:
            uid, row, _ = locations[ref]
            selected[uid].add(row)
    for uid, used in selected.items():
        header, *rows = known[uid]["table_rows"]
        if len(used) != 1 or len(rows) < 2:
            continue
        for col, name in enumerate(header):
            if not _SUBJECT.fullmatch(name):
                continue
            labels = {r[col] for r in rows}
            if not all(_LABEL.fullmatch(x) for x in labels):
                continue
            actual = rows[next(iter(used))][col]
            claims = {x for x in labels if _matches(x, sentence)}
            target = {x for x in labels if _matches(x, question)}
            if len(claims) == 1 and actual not in claims:
                raise ValueError("operand from a different named row")
            if (
                not claims
                and len(target) == 1
                and actual not in target
                and not re.search(
                    "比较|相比|合计|总共|一共|所有|分别|各自|顺序|轮到|先后|其他|其余|之前|之后",
                    question,
                )
            ):
                raise ValueError("operand does not match the requested row")
    return selected


def related_names(selected, text, known, candidates):
    """Only expose the exact label shared by every operand row across a join."""
    for target in candidates:
        names, *items = known[target]["table_rows"]
        for uid, used in selected.items():
            header, *rows = known[uid]["table_rows"]
            for j, key in enumerate(header):
                if not _KEY.fullmatch(key) or key not in names:
                    continue
                codes = [row[j] for row in rows]
                dest = {row[names.index(key)]: row for row in items}
                if (
                    len(set(codes)) != len(codes)
                    or len(codes) != len(items)
                    or set(codes) != dest.keys()
                    or len(codes) < 2
                    or not all(
                        re.fullmatch(r"[A-Za-z]+[-_]?\d{1,14}", v) for v in codes
                    )
                ):
                    continue
                for k, name in enumerate(names):
                    values = {dest[codes[i]][k] for i in used}
                    if name not in header and len(values) == 1:
                        label = next(iter(values))
                        if (
                            _COLUMN.fullmatch(label)
                            and label in text
                            and not _UNSAFE.search(label)
                        ):
                            yield target, label


def explicit_basis(text, question, columns, cited):
    """Name the input columns for a literal quantity slot in the original question.

    Do not add a column to unrelated or speculative prose just to pass overlap.
    Keep both the original text and the added labels under normal validation.
    """
    body = text.removesuffix("。")
    if (
        not 1 <= len(columns) <= 4
        or not all(_COLUMN.fullmatch(x) for x in columns)
        or not re.fullmatch("[一-龥]{0,24}※[一-龥]{1,16}", body)
        or _UNSAFE.search(question)
        or _UNSAFE.search("".join(columns))
        or not any(body.replace("※", n) in question for n in ("几", "多少"))
        or any(tokens(body) & tokens(r["text"]) for r in cited)
    ):
        return text
    return body + "（按" + "、".join(columns) + "计算）。"
