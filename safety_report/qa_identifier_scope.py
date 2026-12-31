"""Keep certificate and report numbers tied to the field that owns them."""

import re
import unicodedata

# Only direct requests for these two fields. A report may also contain a
# multitude of unrelated standard, sample, document and product identifiers.
_OWNER = r"(?:证书|报告书?)"
_TARGET = re.compile(rf"({_OWNER})》?\s*的?\s*(?:编[号码]|号)")
_OTHER = r"(?:说明书|数据表|文件|文档|产品|物料|商品|样品|合同|批次|订单|设备|SDS|MSDS)"
_FIELD = rf"(?:(?P<owner>{_OWNER}|{_OTHER})》?\s*的?\s*(?:编[号码]|号|代码)|编号|No\.)"
_KEY = r"[A-Z0-9]+(?:[-_./#][A-Z0-9]+)*"
_VALUE = rf"(?P<value>{_KEY})(?![A-Z0-9_/#-]|\.[A-Z0-9])"
_LINK = r'(?:\s*[:|]?\s*(?:应为|是|为|填入|填|写作|记作|填写为))?[\s:|“「"\x27]*第?'
_ASSIGN = re.compile(_FIELD + _LINK + _VALUE, re.IGNORECASE)
_SHORT = re.compile(rf"(?:答案)?{_LINK}{_VALUE}(?:号)?[”」'。\s.]*", re.IGNORECASE)
_REVERSE = re.compile(
    rf"(?<![A-Z0-9_/#-]){_VALUE}\s*(?:为|是)\s*{_FIELD}", re.IGNORECASE
)
_GAP = re.compile(
    r"无法|不能|不足|缺少|缺失|不详|未(?:见|列|提供|找到|载明|明确|注明|能|给|查|检索|记录|披露)|无(?:相关|此|该|法|证书|报告)|没有|不(?:是|属于|代表|能)|并非|待核|仅(?:有|见|列|提供)"
)
_KIND = re.compile(
    r"(校准|检定|合格|认证|登记|检测|检验|验收|审计|评估|评价|监测)(?=\s*(?:证书|报告))"
)


def _normalize(value):
    return re.sub(r"[ \t]+", " ", unicodedata.normalize("NFKC", value or ""))


def _scope(owner):
    return "报告" if owner == "报告书" else owner


def _number(value):
    return any(c.isdigit() for c in value)


def _supported(value, wanted, kind, source):
    """A heading in one citation cannot qualify a number in another."""
    body = _normalize(source.get("text"))
    title = (
        _normalize(source.get("source"))
        + " "
        + _normalize(source.get("source_heading"))
    )
    for pattern in (_ASSIGN, _REVERSE):
        for found in pattern.finditer(body):
            if found["value"].casefold() != value.casefold():
                continue
            prefix = body[max(0, found.start() - 55) : found.start()]
            if re.search(r"(?:不是|并非|非|不属于|未提供|未见|不含|没有)\s*$", prefix):
                continue
            owner = _scope(found["owner"])
            if owner is None:
                # Only a local title or a specific original's own title can
                # qualify a bare 编号. Never relabel a named field.
                nearby = re.split(r"[。;]", prefix)[-1]
                labels = re.findall(_OWNER + "|" + _OTHER, nearby, re.IGNORECASE)
                if labels:
                    owner = _scope(labels[-1])
                elif found.start() < 140 and not re.search(
                    _OTHER, title, re.IGNORECASE
                ):
                    scopes = {_scope(x) for x in re.findall(_OWNER, title)}
                    if len(scopes) == 1:
                        owner = scopes.pop()
            if owner not in wanted:
                continue
            local = _KIND.findall(prefix + found[0])
            kinds = set(local[-1:] or _KIND.findall(title))
            if not kind or not kinds or kind in kinds:
                return True
    return False


def identifier_mismatch(question, text, cited):
    """Flag an unsupported affirmative number, leaving normal fact checks intact."""
    request = _normalize(question)
    targets = {_scope(m[1]) for m in _TARGET.finditer(request)}
    if not targets:
        return False
    kinds = set(_KIND.findall(request))
    kind = next(iter(kinds)) if len(kinds) == 1 else None
    answer = _normalize(text)
    own_request = re.search(
        _OTHER + r"\s*的?\s*(?:编[号码]|号|代码)", request, re.IGNORECASE
    )
    has_gap = _GAP.search(answer)
    explicit = any(
        _scope(m["owner"]) in targets and _number(m["value"])
        for pat in (_ASSIGN, _REVERSE)
        for m in pat.finditer(answer)
    )
    for clause in re.split(r"[。;，,！？\n]", answer):
        for pattern in (_ASSIGN, _REVERSE, _SHORT):
            matches = (
                [pattern.fullmatch(clause)]
                if pattern is _SHORT
                else pattern.finditer(clause)
            )
            for claim in matches:
                if not claim or not _number(claim["value"]):
                    continue
                owner = _scope(claim.groupdict().get("owner"))
                if _GAP.search(clause):
                    continue
                if owner not in targets and has_gap:
                    continue
                if owner and owner not in targets:
                    if own_request or explicit:
                        continue
                    return True
                wanted = {owner} if owner else targets
                if not any(_supported(claim["value"], wanted, kind, s) for s in cited):
                    return True
    return False
