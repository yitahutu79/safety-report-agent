"""Recognize a single unanswerable identifier lookup in retrieved business tables."""

import re

from .qa_followup import _FIELDS, _IDENTIFIERS
from .qa_plan_rows import PlanRows, norm

# The same field vocabulary is used by the post-generation checks. A mention
# of an account in prose need not supply an account *number*.
_FIELDS_BY_ROLE = {
    **_IDENTIFIERS,
    **{label: (pattern, pattern) for label, pattern in _FIELDS.items()},
    "银行账号": (
        r"(?:收款|付款|银行|结算|开户)[账帐]号|(?:银行|收款|付款)卡号",
        r"[账帐]号|卡号|户号|尾号|末[一二三四五六七八九0-9]位|iban|account\s*(?:no|number)",
    ),
}
_TAIL = r"(?:(?:末|后|尾)(?:[一二三四五六七八九0-9]位|号))?"
_QUERY = r"(?:是|为|具体是)?(?:多少|什么|哪个|哪一个)[呢吗]?[?。!]*$"
_ASK = {
    label: re.compile(f"(?:{requested})({_TAIL}){_QUERY}", re.IGNORECASE)
    for label, (requested, _) in _FIELDS_BY_ROLE.items()
}
_MULTIPLE = re.compile(
    r"和|以及|同时|还有|分别|、|并|或|[?;。!]|几时|几点|哪|多少|几号|何时|谁|什么|"
    r"是否|如何|怎么|格式|规则|含义|不用|无需|不问|不要|不需要|除了|只查|列出|各自|哪些"
)
_AMBIGUOUS = re.compile(
    r"(?:^|[|\s])(?:号码?|编号|代码|编码|标识|id|no\.?|序号|账号|账户|帐户)(?:$|[|\s:])|"
    r"(?<![0-9a-z])[0-9]{5,}(?![0-9a-z]|(?:\.\d+)?\s*元)",
    re.IGNORECASE,
)
_EMPTY = re.compile(
    r"(?:[—-]+|未提供|未登记|未填写|未记录|不详|未知|未载明|缺失|暂无)?"
)
_CODE = re.compile(r"(?<![0-9a-z])[a-z][a-z0-9-]{4,}(?![0-9a-z])")
_SUFFIX = re.compile(r"(?<!\d)\d{4,}(?!\d|年|(?:\.\d+)?\s*元)")


def _has_possible_value(row, label, aliases):
    # A named column can be treated as missing only if *all* its entries
    # are explicit placeholders. Do not infer the meaning of a bare code.
    matrix = row.get("table_rows") or []
    raw = row.get("text", "")
    if not isinstance(raw, str):
        return True
    if len(matrix) >= 2:
        headers = matrix[0]
        if not headers or any(len(r) != len(headers) for r in matrix):
            return True
        if any(not isinstance(v, str) for r in matrix for v in r):
            return True
        # Only remove a placeholder column when this is an exact transcription.
        if raw == "\n".join(" | ".join(r) for r in matrix):
            retained = []
            for key, *values in zip(*matrix):
                if aliases.search(norm(key)) and all(
                    _EMPTY.fullmatch(norm(v)) for v in values
                ):
                    continue
                retained.extend([key, *values])
            raw = "\n".join(retained)
    text = norm(
        "\n".join(
            str(v)
            for v in (
                raw,
                row.get("table_caption", ""),
                row.get("section", ""),
                row.get("source", ""),
                row.get("sheet_headers", ""),
                row.get("raw_text") if row.get("raw_text") != row.get("text") else "",
            )
            if v
        )
    )
    if aliases.search(text) or _AMBIGUOUS.search(text):
        return True
    if label != "银行账号":
        return bool(_CODE.search(text))
    return bool(
        _SUFFIX.search(text)
        or re.search(
            r"(?:账户|帐户|开户行|收款卡|银行卡|转入卡|收款户)\s*[:为是]", text
        )
    )


def identity_gap(question, rows):
    """Return a scoped missing field only for an explicit single-field lookup."""
    if not rows or len(question) > 500:
        return ""
    request = re.sub(r"\s+", "", norm(question))
    for label, pattern in _ASK.items():
        ask = pattern.search(request)
        if not ask or _MULTIPLE.search(request[: ask.start()]):
            continue
        evidence = list(rows)
        if isinstance(rows, PlanRows):
            if question != rows.query:
                return ""
            evidence.extend(rows.sources.values())
        if any(
            r.get("library") != "internal"
            or r.get("article_label")
            or r.get("qa_datasheet")
            or r.get("table_overflow")
            for r in evidence
        ):
            return ""
        if not any(r.get("table_rows") or r.get("sheet_headers") for r in evidence):
            return ""
        aliases = re.compile(_FIELDS_BY_ROLE[label][1], re.IGNORECASE)
        if any(_has_possible_value(row, label, aliases) for row in evidence):
            return ""
        return f"本次检索到的资料无法确认{label}{ask[1]}。"
    return ""
