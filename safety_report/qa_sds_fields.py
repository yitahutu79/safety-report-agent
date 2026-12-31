"""Signal which section and lines of an SDS cover explicitly requested fields."""

import re
import unicodedata


def _norm(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    text = re.sub(r"[·•\s]", "", text)
    return text.replace("黏", "粘").replace("値", "值").replace("眼睛", "眼")


# These expressions map field names, never product names or answers.
_LABELS = [
    re.compile(item)
    for item in (
        r"(?<![a-z])ph(?:值)?(?![a-z])",
        "水溶性|水中溶解度|在水中的溶解度|水中的溶解性",
        "颜色|色泽",
        "物理状态|外观|形状|性状|形态",
        "气味|气嗅",
        "比重|相对密度",
        "(?<!蒸气)密度",
        "闪点",
        "初?沸点|沸程",
        "蒸气压|蒸汽压",
        "粘度|粘滞率|粘滞系数",
        "有机溶剂",
        "引燃温度|自燃温度",
        "熔点|凝固点",
        "爆炸上限|爆炸下限",
        "皮肤腐蚀|皮肤刺激",
        "眼损伤|眼刺激",
        "化学物质名录|化学品名录",
        "信号词|警示词",
    )
]
_CLASS = re.compile("眼损伤|眼刺激|皮肤腐蚀|皮肤刺激")
_PROPERTY = re.compile("理化性|理化特性|物理和化学|物理化学|物化性")
_INGREDIENT = re.compile(
    r"成分(?:信息|/组成)|组分(?:信息|组成)|组成信息|危险组分|危险成分|组成/成分|成份信息"
)
_ROTATION = re.compile(
    r"(?:第)?(?:[1-9]|1[0-6])(?:部分|[.、:]?)(?:泄漏|急救|消防|安全操作|操作处置|运输|稳定性|生态学|毒理学|废弃)"
)

# SDS headings can use numbered names or a registry abbreviation. Pictogram
# identifiers also occur on a separate line, with no colon or repeated label.
_ALTERNATES = tuple(
    (re.compile(ask), re.compile(source))
    for ask, source in (
        (
            "中文名|中文别称|别名|别称|俗名|又名|同义词|其他名称|其它名称",
            (
                r"^(?:化学品|产品|物质|材料)?(?:中文名(?:称)?|(?:中文)?(?:别称|别名|俗名|又名|同义词)|"
                r"其[它他](?:中文)?名称?)\(?[\d一二三四五六七八九十]*\)?[:=]"
            ),
        ),
        (
            r"(?:说明书|m?sds)(?:的)?(?:编号|编码|代码)",
            r"^(?:化学品)?(?:安全)?(?:技术说明书|m?sds)(?:编号|编码|代码)[:=]",
        ),
        (
            r"(?<![a-z])cas(?![a-z])|casno\.?|化学文摘",
            r"^(?:cas(?:no\.?|号码?|编号|登记号)?|化学文摘(?:社)?(?:号码?|登记号))[:=]",
        ),
        (
            r"象形图|危[险害]图[标示]|ghs(?:的)?(?:代码|编码|编号|图标|符号)",
            r"(?<![a-z])ghs\d{2}(?=ghs|$|[^a-z0-9])",
        ),
    )
)


def alternate_fields(question):
    q = _norm(question)
    return [source for ask, source in _ALTERNATES if ask.search(q)]


def field_targets(query):
    q = _norm(query)
    return [pat for pat in _LABELS if pat.search(q)] + alternate_fields(q)


def field_window(question, text):
    """Return local relevance and verbatim context lines. Use only for SDS text."""
    fields = field_targets(question)
    if not fields:
        return 0, None
    q = _norm(question)
    lines = text.splitlines()
    normalized = [_norm(s) for s in lines]
    classified = (
        bool(_CLASS.search(q))
        and not _INGREDIENT.search(q)
        and not re.search("组分|成分|配方|个别物质", q)
    )
    property_page = False
    ingredient = False
    matches = {}
    chosen = set()
    preferred = False
    for i, line in enumerate(normalized):
        if _INGREDIENT.search(line):
            ingredient = True
        if _PROPERTY.search(line):
            property_page = True
            ingredient = False
        if _ROTATION.match(line):
            property_page = False
        for index, pat in enumerate(fields):
            found = pat.search(line)
            if not found:
                continue
            if classified and ingredient and _CLASS.search(line):
                continue
            weight = 4
            if found.start() <= 5 or line[found.start() - 1] in "、:|":
                weight += 8
            if property_page or re.search("类别|第[1-5]类", line):
                weight += 12
                preferred = True
            if re.search("[:=>＜<>]", line[found.end() :]) or re.search(
                r"\d", line[found.end() :]
            ):
                weight += 6
            if re.search("名录", line):
                weight += 15
                preferred = True
            matches[index] = max(matches.get(index, 0), weight)
            chosen.update(range(max(0, i - 1), min(i + 3, len(lines))))
    if not matches:
        return (-15 if classified and ingredient else 0), None
    score = sum(matches.values())
    if classified and _CLASS.search(_norm(text)):
        if re.search(
            "危险性概述|危险性分类|危险性辨识|危险性识别|危险标识|危害辨识", _norm(text)
        ):
            score += 30
        if ingredient and not preferred:
            score -= 25
    # Mixed requests still need space for the unrecognized topic. Do not
    # remove information on other sections for a single loosely related label.
    if (
        re.search(
            "编号|日期|版本|运输|急救|危害说明|危险性说明|防护|储存|灭火|代码|成分表|用处|用途",
            q,
        )
        or not preferred
        and score < 12
    ):
        return score, None
    if len(lines) <= 5:
        return score, text
    # Keep the condition after a nominal field even when it wraps. Use an
    # explicit ellipsis for discontinuities, never join disjoint fragments.
    out = []
    last = None
    for i in sorted(chosen):
        if last is not None and i - last > 1:
            out.append("…")
        out.append(lines[i])
        last = i
    return score, "\n".join(out)
