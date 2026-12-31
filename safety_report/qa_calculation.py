"""Verify a derived monetary balance against two previously grounded operands."""

import re
import unicodedata
from decimal import Decimal


def _plain(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


_AMOUNT = r"([0-9]{1,14}(?:\.[0-9]{1,2})?)元"
_TOTAL = re.compile(
    r"(?:合计|总额|总价|总金额|总计|总共|总费用)(?:[为是:]|人民币)*" + _AMOUNT
)
_PAID = re.compile(
    r"(?:已付预付款|已预付(?:款)?|已支付预付款|已付(?:款|金额)?|预付款)(?:[为是:]|人民币)*"
    + _AMOUNT
)
_RESULT = re.compile(
    r"(?:(?:扣除|抵扣|减去)(?:预付款|已付款)?后[,，]?)?"
    r"(?:尚需|还需|还要|尚应|应|还应|仍需)?(?:支付|付)?(?:余款|尾款|剩余款项|剩余金额)"
    r"(?:为|是|:)?(?:人民币)?" + _AMOUNT + r"。?"
)
_CONFLICT = re.compile(
    r"不得|不应|不予|不含|暂不|无需|尚未|未付|未支付|未预付|拟付|拟预付|计划支付预付|预计|约为|"
    r"另扣|退回|退还|已抵扣|已扣除|更正|冲销|[美欧澳港万亿日]元"
)
_DEDUCTION = re.compile(
    r"已(?:支付|付|预付)(?:预付款|款)?(?:[为是:]|人民币)*"
    + _AMOUNT
    + r"[,。;]?(?:应|需|须|将)?从(?:该|本次)?(?:核定|确认)?(?:总额|总价|合计|总金额)中(?:抵扣|扣除|减去)(?=[。;,]|$)"
)


def _balance(question, verified, ids, known):
    if len(verified) != 2 or not re.search(
        r"抵扣|扣除|减去|余款|尾款|还要付", question
    ):
        return None
    if (
        len(ids) != 1
        or ids[0] not in known
        or not all(v["evidence_ids"] == ids for v in verified)
        or re.search(r"另扣|不扣|不抵|不计|不含|假设|如果|工作日|[0-9%％]", question)
    ):
        return None
    source = known[ids[0]]
    if (
        source.get("library") != "internal"
        or source.get("corpus") == "approved_knowledge"
        or source.get("id") != ids[0]
        or source.get("article_label")
        or source.get("kind") != "paragraph"
        or source.get("table_rows")
        or not re.fullmatch(r"body\[\d+\]", source.get("locator", ""))
    ):
        return None
    body = _plain(source["text"])
    if (
        not _DEDUCTION.search(body)
        or _CONFLICT.search(body)
        or re.search(
            r"(?:计划|预计|拟于|待|尚未|未曾|假如|如果)[^。;]{0,30}已(?:付|支付|预付)",
            body,
        )
        or body.count("元") != 2
        or re.search(r"[/％%~～±负]", body)
    ):
        return None
    values = []
    previous = [_plain(v["text"]) for v in verified]
    for field in (_TOTAL, _PAID):
        matches = field.findall(body)
        if len(matches) != 1:
            return None
        amount = Decimal(matches[0])
        owners = [
            i
            for i, statement in enumerate(previous)
            if len(parts := field.findall(statement)) == 1
            and statement.count("元") == 1
            and not _CONFLICT.search(statement)
            and Decimal(parts[0]) == amount
        ]
        if len(owners) != 1:
            return None
        values.append((owners[0], amount))
    (i, gross), (j, paid) = values
    return gross - paid if i != j and gross >= paid else None


def balance_support(question, verified, paragraph, known):
    """True/False for checkable balance claims. None delegates other claims."""
    claim = _RESULT.fullmatch(_plain(paragraph["text"]))
    if not claim:
        return None
    amount = _balance(question, verified, paragraph["evidence_ids"], known)
    return None if amount is None else amount == Decimal(claim[1])


def derived_balance(question, verified, known):
    """Fill an omitted result only for an explicitly requested single deduction."""
    if (
        not 2 <= len(verified) <= 4
        or not re.search(
            r"(?:余款|尾款|还(?:需|要)(?:支付|付)|尚需支付)(?:是|为|有)?多少", question
        )
        or not re.search("扣除|抵扣|减去", question)
        or not re.search("预付|已付", question)
        or re.search(
            "是否|为什么|原因|分别|实付|实际|已付清|利息|违约金|手续费|保证金|折扣|优惠|另加|税率",
            question,
        )
    ):
        return None
    ids = verified[0]["evidence_ids"]
    if any(p["evidence_ids"] != ids for p in verified):
        return None
    amount = _balance(question, verified[:2], ids, known)
    if amount is None:
        return None
    for note in verified[2:]:
        # Only allow a verbatim deduction instruction or scheduled payment.
        line = _plain(note["text"]).rstrip("。")
        if line not in _plain(known[ids[0]]["text"]) or not re.fullmatch(
            r"(?:应|需|须)?从(?:核定)?总额中(?:抵扣|扣除|减去)|"
            r"[\u4e00-\u9fa5]{0,12}拟于(?:\d{4}年)?\d{1,2}月\d{1,2}日支付(?:余款|尾款)",
            line,
        ):
            return None
    if any(
        uid != ids[0] and _DEDUCTION.search(_plain(row["text"]))
        for uid, row in known.items()
    ):
        return None
    return {"text": f"扣除已付款后应支付余款{amount:f}元。", "evidence_ids": list(ids)}
