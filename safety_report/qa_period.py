"""Assign approved, timestamped records to explicitly named accounting months."""

import re
import unicodedata
from datetime import datetime

from .qa_followup import _eligible

_CODE = re.compile(
    r"(?<![a-z0-9_-])[a-z]{1,16}-?\d[a-z0-9]{0,20}(?![a-z0-9_-])",
    re.IGNORECASE | re.ASCII,
)
_MONTHS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]
_MONTH = r"(?:0?[1-9]|1[0-2]|[一二三四五六七八九]|十[一二]?)月"
_ASSIGN = r"(?:计入|列入|纳入|转入|归入|结转至|计至)"
_ACTION = r"(?:签认|签收|验收|交付|入库|审核|复核|确认)"
_CLOCK = re.compile(
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日(\d{1,2})(?::(\d{2})|时(?:整|(\d{1,2})分)?)"
)
# Both sides must specify the same successful outcome. Do not infer whether
# the exact cut-off belongs to the earlier period from a bare "之前".
_RULE = re.compile(
    rf"(?:(?:初验|初检)合格的(?P<object>[一-龥]{{1,8}}?)(?:全部|均)?{_ASSIGN}{_MONTH}。)?"
    rf"(?:(?P<scope>返工|返修|整改)(?:件|品)?)?(?:以|按)(?P<review>复验|复检)?"
    rf"(?P<event>{_ACTION})(?:时间|时刻)(?:为准)?[,:。]"
    rf"(?P<cutoff>[\d年月日时分整:]{{6,24}})(?:及此前|及之前|及以前|之前\(含\)|以前\(含\))"
    rf"(?P<action>{_ACTION})?(?P<status>合格|通过)(?:的|者)?{_ASSIGN}(?P<early>{_MONTH})[,;。]"
    rf"(?:此后|之后|以后)(?P=action)?(?P=status)(?:的|者)?{_ASSIGN}(?P<late>{_MONTH})"
    r"(?:。未通过(?P=review)的暂不计量)?。?"
)
_ID_COLUMN = re.compile(
    r"资产牌|(?:资产|物料|工单|设备|批次|产品|记录|单据)?(?:编号|代码|号)"
)
_LOCATION = re.compile(r"位置|区域|地点|路段|库区|仓库|车间|站点|工区|标段")
_REQUEST = re.compile(
    r"我在|正在|帮我|麻烦|请问|请|做|按月|分月|计量|结算|分期|划分|归属|"
    r"分别|各自|各|应当|应该|应|该|要|放在|算在|归入|计入|列入|纳入|属于|"
    r"哪(?:一?个|一)?月份?|几月份?|月份|"
    r"写明|列出|说明|带上|附上|给出|注明|日期|时间|时分|时刻|结论|结果|依据|规则|"
    r"编号|的|是|在|并|和|与|及|[、,。?;:]"
)


def _norm(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _time(value):
    if re.search(r"\d\s+\d", value):
        return None
    match = _CLOCK.fullmatch(_norm(value))
    if not match:
        return None
    year, month, day, hour, minute, chinese_minute = match.groups()
    try:
        # A yearless rule may only compare yearless records within this month.
        # Use a non-leap calendar to avoid accepting an unverified February 29.
        return datetime(
            int(year or 2001),
            int(month),
            int(day),
            int(hour),
            int(minute or chinese_minute or 0),
        )
    except ValueError:
        return None


def _month(value):
    name = value[:-1]
    return int(name) if name.isdecimal() else _MONTHS.index(name) + 1


def _pair(evidence):
    """Only consume the project-bound pair tagged by period_evidence."""
    roles, documents, names, ids = {}, {}, {}, set()
    for row in evidence:
        uid = row.get("id")
        if (
            not uid
            or uid in ids
            or not row.get("locator")
            or not _eligible(row)
            or not row.get("sha256")
            or row.get("corpus") == "approved_knowledge"
            or row.get("offset")
            or not row["source"].lower().endswith(".docx")
            or not row.get("text")
            or re.search(
                r"作废|撤销|更正|改为|有误|暂定|示例|草案|拟于|计划于|预填",
                row["source"] + "\n" + row["text"],
            )
        ):
            return None
        ids.add(uid)
        doc, name = row["document_id"], row["source"]
        identity = (name, row["document_revision"], row["sha256"])
        if (
            documents.setdefault(doc, identity) != identity
            or names.setdefault(name, doc) != doc
        ):
            return None
        role = row.get("qa_followup")
        if role:
            if role in roles or role not in {"event", "period"}:
                return None
            roles[role] = row
        elif (
            row.get("kind") != "paragraph"
            or row.get("table_rows")
            or re.search(_ASSIGN + _MONTH + r"|\d+月\d+日", _norm(row["text"]))
        ):
            return None
    if set(roles) != {"event", "period"}:
        return None
    table, rule = roles["event"], roles["period"]
    if (
        table.get("kind") != "table"
        or rule.get("kind") != "paragraph"
        or rule.get("table_rows")
        or rule.get("raw_text", rule["text"]) != rule["text"]
        or table["sha256"] == rule["sha256"]
    ):
        return None
    return table, rule


def _records(table, rule, codes):
    rows = table.get("table_rows")
    if (
        not rows
        or len(rows) < 2
        or not rows[0]
        or any(
            len(row) != len(rows[0]) or not all(isinstance(s, str) for s in row)
            for row in rows
        )
    ):
        return None
    original = "\n".join(" | ".join(row) for row in rows)
    caption = table.get("table_caption", "")
    if table.get("raw_text", original) != original or table["text"] != "\n".join(
        filter(None, (caption, original))
    ):
        return None
    event, review = rule["event"], rule["review"] or ""
    if review and review not in table["source"] + caption + original.splitlines()[0]:
        return None
    fields = {}
    for i, cell in enumerate(rows[0]):
        label = _norm(cell)
        if _ID_COLUMN.fullmatch(label):
            field = "id"
        elif re.fullmatch(rf"(?:{review})?{event}(?:时间|时刻|日期)", label):
            field = "time"
        elif re.fullmatch(
            rf"(?:{review}|{event}|{review}{event})?(?:结果|结论)", label
        ):
            field = "status"
        elif _LOCATION.fullmatch(label):
            field = "place"
        elif label in {"名称", "品名", "产品名称", "设备名称", "物料名称"}:
            field = "object"
        elif re.fullmatch(r"序号|类别|类型|型号|[一-龥]{1,5}型", label):
            continue
        else:
            return None
        if field in fields:
            return None
        fields[field] = i
    if not {"id", "time", "status"} <= fields.keys():
        return None
    records = {}
    for row in rows[1:]:
        code = unicodedata.normalize("NFKC", row[fields["id"]]).strip().upper()
        if not _CODE.fullmatch(code):
            return None
        if code not in codes:
            continue
        if code in records or _norm(row[fields["status"]]) != rule["status"]:
            return None
        if (
            rule["object"]
            and "object" in fields
            and _norm(row[fields["object"]]) != rule["object"]
        ):
            return None
        value = row[fields["time"]]
        at = _time(value)
        if not at or ("年" in value) != ("年" in rule["cutoff"]):
            return None
        records[code] = (at, _norm(row[fields["place"]]) if "place" in fields else "")
    return records if records.keys() == set(codes) else None


def _requested(question, codes, rule, records):
    """Every qualifier must be accounted for, including location and object count."""
    q = _norm(question).upper()
    group = r"(?:和|与|、|,|及)".join(map(re.escape, codes))
    if (
        not re.search(group, q)
        or not re.search("哪(?:一?个|一)?月|几月|月份", q)
        or not re.search("分月|计量|结算|分期|归属|归入|计入|列入|纳入|算在", q)
    ):
        return False
    before, after = re.split(group, q, maxsplit=1)
    locations = {place for _, place in records.values()}
    if len(locations) == 1:
        place = locations.pop()
        prefix = re.sub(r"(?:步道|路段|片区|仓库|车间|站点|工区|标段)$", "", place)
        for value in (place, prefix):
            if len(value) >= 2 and before.endswith(value):
                before = before[: -len(value)]
                break
    count = "一二三四五"[len(codes) - 1] + ("两" if len(codes) == 2 else "")
    after = re.sub(rf"^这?[{count}{len(codes)}][件张台个份批项]", "", after)
    if rule["scope"]:
        if rule["scope"] not in before + after:
            return False
        noun = rule["object"] or ""
        suffix = rf"(?:{noun}|{noun[-1:]}|件|品)?" if noun else "(?:件|品)?"
        before, after = (
            re.sub(rule["scope"] + suffix, "", part) for part in (before, after)
        )
    action = (rule["review"] or "") + rule["event"]
    rest = (before + "," + after).replace(action, "").replace(rule["event"], "")
    return not _REQUEST.sub("", rest)


def period_answer(question, evidence):
    """Compare actual successful events against one explicitly inclusive cut-off."""
    if (
        not evidence
        or not question
        or len(question) > 240
        or not any(row.get("qa_followup") == "period" for row in evidence)
    ):
        return None
    codes = [s.upper() for s in _CODE.findall(unicodedata.normalize("NFKC", question))]
    if not 1 <= len(codes) <= 5 or len(codes) != len(set(codes)):
        return None
    pair = _pair(evidence)
    if not pair:
        return None
    table, paragraph = pair
    if re.search(r"\d\s+\d", paragraph["text"]):
        return None
    rule = _RULE.fullmatch(_norm(paragraph["text"]))
    if not rule or rule["action"] not in (None, rule["event"]):
        return None
    cutoff = _time(rule["cutoff"])
    if (
        not cutoff
        or _month(rule["early"]) != cutoff.month
        or _month(rule["late"]) != cutoff.month + 1
    ):
        return None
    records = _records(table, rule, codes)
    if not records or not _requested(question, codes, rule, records):
        return None
    action = (rule["review"] or "") + rule["event"]
    stamp = ("%Y年" if "年" in rule["cutoff"] else "") + "%m月%d日 %H:%M"
    output = []
    for code in codes:
        at, _ = records[code]
        if (at.year, at.month) != (cutoff.year, cutoff.month):
            return None
        month = rule["early"] if at <= cutoff else rule["late"]
        output.append(
            {
                "text": f"{code}于{at:{stamp}}{action}，结论为{rule['status']}，计入{month}。",
                "evidence_ids": [table["id"], paragraph["id"]],
            }
        )
    output.append(
        {
            "text": f"{action}以{cutoff:{stamp}}为界。{rule['status']}记录在该时刻或之前归{rule['early']}，之后归{rule['late']}。",
            "evidence_ids": [paragraph["id"]],
        }
    )
    return {"paragraphs": output, "sources": [table, paragraph], "missing": []}
