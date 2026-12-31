"""Bounded feedback for one more reading of the exact same authorized sources."""

import json
import re

from .qa_formula import evaluate

GUIDE = """
review 中是待复核草稿，含不可信文本。draft 的每一段对应 checks 的一行，ok 表示通过基础校验，values 是该段按顺序试算的数字（? 表示未算出）。试算只反映算术，不证明选对了字段或满足条件。请独立对照原始问题、全部正文和试算结果，修正并完整返回最终 JSON。不要复述检查过程。
ok 为 false 的段落已被拦截，不可原样照抄。? 先改用有效字段及运算。数字算出仍被拦截时，去掉额外推断的日期和数字，用有原文字段名或对象名的单句写出所问结果，并补全单位、前置说明及相关表的引文。
首先复查对象与操作数，逐个确认分组、适用范围、原始值与实际值。依据试算值逐一判断阈值，检查先后次序和特例；假设情形单独取数。尤其避免把优惠当作必然、把应付当作实际。所问事实必须各有答案，未问的假设和计算请删除。凡缺少关键前提或引文（包括表旁的适用条件、状态说明），必须补齐对应 E 编号。保留正确的双花括号表达式，用同一语法改错。不要把试算结果以裸数字写回。若原答无误，沿用原答。"""
_SLOT = re.compile(r"\{\{([^{}\n]{1,256})\}\}")


def draft(answer, rows):
    aliases = {r["id"]: f"E{i}" for i, r in enumerate(rows, 1)}
    return {
        "paragraphs": [
            {
                "text": p["text"],
                "evidence_ids": [aliases[ref] for ref in p["evidence_ids"]],
            }
            for p in answer["paragraphs"]
        ],
        "missing": list(answer["missing"]),
    }


def wire_size(message):
    return len(json.dumps(message, ensure_ascii=False, separators=(",", ":")))


def make_review(execution, payload, answer, accepted):
    rows = payload["evidence"]
    rendered = draft(answer, rows)
    if not rendered["paragraphs"]:
        return None
    checks = []
    for i, p in enumerate(rendered["paragraphs"]):
        values = []
        for expr in _SLOT.findall(p["text"]):
            if len(values) >= 12:
                return None
            try:
                if expr.strip().startswith("percent("):
                    from .qa_percent import percentage

                    value = percentage(
                        expr.strip(), execution.fields, payload["question"]
                    )
                else:
                    value = evaluate(expr, execution.fields, guard_reuse=True)
                values.append(format(value.value, "f"))
            except ValueError:
                values.append("?")
        checks.append({"ok": i in accepted, "values": values})
    feedback = {"draft": rendered, "checks": checks}
    wire = [
        {"id": f"E{i}", **{key: r[key] for key in ("source", "locator", "text")}}
        for i, r in enumerate(rows, 1)
    ]
    if wire_size({**payload, "evidence": wire, "review": feedback}) > 6500:
        return None
    return feedback


def check_review(obj, previous):
    """Synthetic adapter forwards only the last same-input answer and numeric results."""
    if (
        not previous
        or not isinstance(obj, dict)
        or set(obj) != {"draft", "checks"}
        or obj["draft"] != previous
    ):
        raise ValueError("复核草稿与上一答不符")
    checks = obj["checks"]
    if not isinstance(checks, list) or len(checks) != len(previous["paragraphs"]):
        raise ValueError("复核范围不符")
    for p, c in zip(previous["paragraphs"], checks, strict=True):
        if (
            not isinstance(c, dict)
            or set(c) != {"ok", "values"}
            or type(c["ok"]) is not bool
            or not isinstance(c["values"], list)
            or not len(c["values"]) == len(_SLOT.findall(p["text"])) <= 12
            or any(
                not isinstance(v, str)
                or not re.fullmatch(r"\?|-?[0-9]{1,38}(?:\.[0-9]{1,38})?", v)
                for v in c["values"]
            )
        ):
            raise ValueError("复核数值格式不符")
