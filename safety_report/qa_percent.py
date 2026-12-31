"""Final-only percentage expressions over authorized quantity fields."""

import re
from decimal import DecimalException, localcontext

from .qa_formula import Operand, evaluate
from .qa_math import _CONTEXT, _WIDTH, _rounded_percent

# The two captures intentionally admit only the alphabet of additive formulas.
# evaluate() checks field spelling, parentheses, operators and reuse per side.
_CALL = re.compile(r"[ \t]*percent[ \t]*\(([F0-9()+ \t-]+),([F0-9()+ \t-]+)\)[ \t]*")
_REQUEST = re.compile(
    r"占比|比重|占[^，。；？,;?]{1,32}比例|百分(?:比|数|率|之(?:几|多少))|"
    r"成功率|(?<![功频速斜])率(?!先|领)|(?:用|以|按|多少|[（(])%"
)
_PLACES = r"([0-6零〇一二两三四五六])"
_DIGITS = str.maketrans("零〇一二两三四五六", "001223456")
_PRECISION = re.compile(
    rf"(?:保?留|精确|四舍五入)(?:到|至)?(?:{_PLACES}位小数|小数点后{_PLACES}位)"
    rf"|小数点后保?留{_PLACES}位"
)
_CONFLICT = re.compile(
    r"千分|万分|百分点|近似|估算|估计|大概|大致|差不多|左右|[≈≃]|(?<![预签合节履违])约|"
    r"(?:至少|至多|最少|最多|不超过|不[少多低高]于)(?:保?留|精确|四舍五入|小数点)|"
    r"(?:位小数|小数点后.位)(?:以上|以下|以内)|"
    r"(?:不(?:得|可|要|用|能|应|需要|允许|要求)?|禁止|无须|无需|非|勿|避免)"
    r"(?:按照?|以|用|使用|采用|进行|计算)?(?:保?留|四舍五入|精确|小数点|百分|%|占比|比重)|"
    r"(?:中间(?:值|结果)?|分子|分母|金额|单价|数量|人数|逐项|逐笔)"
    r"(?:先|各|均|都)?(?:保?留|四舍五入|精确)"
)
_UNSUPPORTED = re.compile(
    r"小数|有效(?:数字|位)|精度|精确[到至]|(?:留|或|至|到|、)[0-9零一二两三四五六七八九十]+位|"
    r"向[上下]|进位|进[一1]法|取整|截[断尾取位]|去尾|尾数|舍[入去弃掉]|[四五]舍|五入|银行家"
)


def _places(question: str) -> int | None:
    if not isinstance(question, str) or not question:
        raise ValueError("Expected a percentage question")
    text = "".join(question.split()).translate(_WIDTH)
    if not _REQUEST.search(text) or _CONFLICT.search(text):
        raise ValueError("Expected an unambiguous percentage request")
    places = {int(m[m.lastindex].translate(_DIGITS)) for m in _PRECISION.finditer(text)}
    # Even an exact result cannot authorize a malformed or competing instruction.
    remaining = _PRECISION.sub("", text)
    if places:
        remaining = remaining.replace("四舍五入", "")
    if len(places) > 1 or _UNSUPPORTED.search(remaining):
        raise ValueError("Unsupported or conflicting percentage precision")
    return next(iter(places), None)


def percentage(expr: str, fields: dict[str, Operand], question: str) -> Operand:
    """Return a share in display units. Only an explicit precision permits rounding."""
    if (
        not isinstance(expr, str)
        or len(expr) > 256
        or not (call := _CALL.fullmatch(expr))
    ):
        raise ValueError("Expected a standalone percent(part, whole) expression")
    places = _places(question)
    part, whole = (evaluate(arg, fields, guard_reuse=True) for arg in call.groups())
    if (
        not part.unit
        or part.unit != whole.unit
        or part.unit in {"clock", "%", "百分比", "百分数", "百分点", "费率"}
        or "/" in part.unit
        or whole.value <= 0
        or not 0 <= part.value <= whole.value
    ):
        raise ValueError("Expected a nonnegative share of a positive same-unit total")
    try:
        with localcontext(_CONTEXT):
            if places is None:
                value = (part.value.copy_abs() * 100 / whole.value).normalize()
            else:
                value = _rounded_percent(part.value, whole.value, places)
    except DecimalException as exc:
        raise ValueError("Inexact percentage requires explicit precision") from exc
    return Operand(value, "%", part.sources | whole.sources)
