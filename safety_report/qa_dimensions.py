"""Check narrowly specified quantities after citation and fact validation."""

import re
import unicodedata


def _norm(text):
    return re.sub(r"[ \t]", "", unicodedata.normalize("NFKC", text)).lower()


_LEGAL = re.compile(r"条款|法条|条文|第[一二三四五六七八九十百零〇\d]+条")
_NUMBER = r"(?:\d+(?:[,.]\d+)*|[零〇一二两三四五六七八九十百千]+)[万亿]?"
_VOLUME = r"(?:毫升|升|立方米|立方|m\^?3|ml|l)(?![a-z0-9/]|每)"
_LITRES = re.compile(_NUMBER + _VOLUME)
_VESSEL = re.compile(r"(?:油箱|水箱|储罐|水池|容器|[油水液料气][罐槽桶]|罐体|储槽)")
_CAPACITY = r"(?:容积|容量|储量|储存量|能装|能容纳|可装)"
_POWER = _NUMBER + r"(?:[km]?w|兆瓦|千瓦|瓦|[km]?va|千伏安)(?![a-z])"
_VOLUME_QUERY = re.compile(
    r"(?:多少|几)"
    + _VOLUME
    + r"|"
    + _CAPACITY
    + r"(?:[和与、][一-龥]{0,10}功率)?(?:大约|约|是|为|有|达到|合计|分别|各|总计){0,3}(?:多少|多大)"
)
_MISLABELLED = re.compile(
    r"(?:^|"
    + _VESSEL.pattern
    + r"的?)(?:额定|实际|最大|有效)?"
    + _CAPACITY
    + r"(?:约|大约)?(?:为|是|有|:|=)?"
    + _POWER
)

_DISPATCH = r"(?:出货|发货|发运|出库|交付|售出|销量|发出(?:了)?(?=\d|多少|几))"
_COUNT = r"(?:件|台|套|个|只|箱|批|辆|包|瓶|吨|千克|公斤|kg)"
_QUANTITY = re.compile(
    r"(?:多少|几)(?:万|亿)?"
    + _COUNT
    + r"|(?:数量|件数|总量|销量|"
    + _DISPATCH
    + r"(?:总)?量)(?:是|为|有|达到)?(?:多少|几|多大|[?]|$)"
)
_REPORTED = re.compile(
    _DISPATCH + r"(?:了|成品|产品|数量|总量|量|共计|累计|合计|共|为|是|约|:|=){0,5}" + _NUMBER + _COUNT
)
_OUTPUT = re.compile(r"产能|产量|生产能力|年产(?!品)|生产规模|生产量|设计能力")
_PLAN = re.compile(r"计划|预计|估算|预测|预期|拟定|目标|折算")
_PERIOD = re.compile(
    r"(?:19|20)\d{2}年(?:(?:1[0-2]|0?[1-9])月(?:\d{1,2}日)?|第?[一二三四1-4]季度)?"
    r"|[上本当]月|[今去]年|[上本当]季度"
)


def _volume_gap(q, paragraphs, missing):
    vessel = _VESSEL.search(q)
    if not vessel or not _VOLUME_QUERY.search(q):
        return paragraphs, missing
    if re.search(r"流量|耗量|耗油|用量|每(?:天|日|小时|分钟|秒)|电池|每升|每立方米", q):
        return paragraphs, missing
    kept = [p for p in paragraphs if not _MISLABELLED.search(_norm(p["text"]))]
    answer = _norm("\n".join(p["text"] for p in kept))
    # A supported electrical rating may still be useful. Keep it visible, but
    # do not treat it as a liquid volume or manufacture a volume conversion.
    if _LITRES.search(answer) or (answer and not re.search(_POWER, answer)):
        return kept, missing
    if any(re.search(r"容积|容量|装多少|储量|储存量|升数", m) for m in missing):
        return kept, missing
    return kept, [*missing, f"本次答复无法确认{vessel[0]}的容积，请核对容积参数或铭牌。"]


def _dispatch_gap(q, paragraphs, missing, known):
    if not re.search(_DISPATCH, q) or not _QUANTITY.search(q) or _PLAN.search(q):
        return paragraphs, missing
    periods = _PERIOD.findall(q)
    if not periods and not re.search(r"实际|实绩|累计|已|发出了", q):
        return paragraphs, missing

    kept = []
    for paragraph in paragraphs:
        claim = _norm(paragraph["text"])
        # A production figure with a valid source ID is still not proof of a
        # delivery. Reject a relabelled figure only for an explicit conflict.
        if _REPORTED.search(claim) or re.fullmatch(
            r"(?:共计|共|合计)?" + _NUMBER + _COUNT + r"。?", claim
        ):
            cited = [known[i] for i in paragraph["evidence_ids"]]
            source = _norm("\n".join((s.get("source_heading") or "") + "\n" + s["text"] for s in cited))
            if _OUTPUT.search(source) and not re.search(_DISPATCH, source):
                continue
        kept.append(paragraph)

    answer = _norm("\n".join(p["text"] for p in kept))
    if answer and (re.search(_DISPATCH, answer) or not _OUTPUT.search(answer)):
        return kept, missing
    if any(re.search(_DISPATCH, m) for m in missing):
        return kept, missing
    when = periods[0] if len(periods) == 1 else "所问时段"
    field = "销售数量" if re.search(r"售出|销量", q) else "出库数量" if "出库" in q else "出货数量"
    return kept, [*missing, f"本次答复无法确认{when}的实际{field}，请核对相应的业务台账。"]


_ESTIMATE = re.compile(r"概算|估算|预算|预计(?:支出|投入|费用)|计划(?:投资|投入|支出)")
_SPENT = re.compile(
    r"决算|实付|已支付|实际(?:已)?(?:发生|支出|花费|支付|投入|投资|开支|费用|付款|结算|成本)"
)
_MONEY = re.compile(r"(?<![\d.,])(\d+(?:,\d{3})*(?:\.\d+)?[万亿]?元)")


def _expenditure_gap(q, paragraphs, missing, known):
    """Reject an actual expenditure inferred from a matching estimate alone."""
    if not _SPENT.search(q):
        return paragraphs, missing
    kept = []
    for p in paragraphs:
        claim = _norm(p["text"])
        values = set()
        for part in re.split(r"[\n。;|]|(?<!\d),|,(?!\d)", claim):
            for m in _MONEY.finditer(part):
                prefix = part[:m.start()]
                planned = [label.start() for label in _ESTIMATE.finditer(prefix)]
                spent = [label.start() for label in _SPENT.finditer(prefix)]
                if not planned or max(spent, default=-1) > max(planned):
                    values.add(m[1])
        if not values or (_ESTIMATE.search(claim) and not _SPENT.search(claim)):
            kept.append(p)
            continue
        estimates = set()
        actual = set()
        for uid in p["evidence_ids"]:
            source = known[uid]
            heading = _norm((source.get("source_heading") or "") + (source.get("table_caption") or ""))
            body = _norm(source["text"])
            header = heading + "\n" + body.split("\n", 1)[0]
            for line in re.split(r"[\n。;|]", body):
                # In a mixed ledger, keep each amount tied to its own column.
                labels = list(_SPENT.finditer(line)) + list(_ESTIMATE.finditer(line))
                for m in _MONEY.finditer(line):
                    before = [item for item in labels if item.end() <= m.start()]
                    context = max(before, key=lambda item: item.start())[0] if before else header
                    if _ESTIMATE.search(context):
                        estimates.add(m[1])
                    elif _SPENT.search(context):
                        actual.add(m[1])
        if not (values & (estimates - actual)):
            kept.append(p)
    if len(kept) == len(paragraphs):
        return kept, missing
    return kept, [*missing, "引文中的概算或预算金额不能证明实际支出，需核对决算或实际付款记录。"]


def review_dimensions(question, verified, missing, known):
    """Review displayed, verified paragraphs only. Keep existing gap messages.

    Call in enterprise fact QA after redundant requests have been removed.
    Rebuild the displayed citations from the returned paragraphs.
    """
    q = _norm(question)
    if (
        not known
        or _LEGAL.search(q)
        or any(
            s.get("library") != "internal"
            or s.get("corpus") == "approved_knowledge"
            or s.get("article_label")
            or s.get("article_item")
            for s in known.values()
        )
    ):
        return verified, missing
    verified, missing = _volume_gap(q, verified, missing)
    verified, missing = _expenditure_gap(q, verified, missing, known)
    return _dispatch_gap(q, verified, missing, known)
