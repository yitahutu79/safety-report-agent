"""Narrow post-validation checks using only the supplied evidence."""

import re
import unicodedata

_UNITS = {
    "km": "km",
    "千米": "km",
    "公里": "km",
    "米": "m",
    "m": "m",
    "min": "min",
    "分钟": "min",
    "小时": "h",
    "h": "h",
    "秒": "s",
    "s": "s",
}
_VALUE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)[ \t]*(千米|公里|米|分钟|小时|秒|km|min|m|h|s)"
    r"(?![A-Za-z0-9/²³％%])"
)
_DISTANCE = re.compile("距离|相距|路程|多远|间距")
_TIME = re.compile("时间|耗时|时长|多久|多长|多快|几分钟|几小时|几秒")
_UNSAFE = re.compile(
    r"未能|无法|不能|不详|缺少|未说明|没有|实际|实测|恰好|准确|正好|[<>≤≥~～±—-]"
    r"|至少|至多|多于|少于|超过|小于|大于|不到|不足|以上|以下|左右|上下|之外"
)
_BREAK = re.compile(r"[。；;！？\n|]")


def _key(value):
    return value[1], _UNITS[value[2]]


def _qualifier(text, value):
    if _key(value)[1] in {"km", "m"}:
        return "约" if re.search(r"约(?:为|有)?[ \t]*$", text[: value.start()]) else ""
    match = re.match(r"[ \t]*(以内|之内|内)(?!外)", text[value.end() :])
    return match[1] if match else ""


def restore(question, text, cited):
    """Never infer a route from two statements, convert units or change a number."""
    if not _DISTANCE.search(question) or not _TIME.search(question) or not cited:
        return text
    if len(cited) > 1 and any(
        not cited[0].get(k) or any(row.get(k) != cited[0][k] for row in cited)
        for k in ("document_id", "document_revision", "source")
    ):
        return text
    values = list(_VALUE.finditer(text))
    if len(values) != 2 or _UNSAFE.search(text):
        return text
    distance, duration = values
    keys = list(map(_key, values))
    if keys[0][1] not in {"m", "km"} or keys[1][1] not in {"min", "s", "h"}:
        return text
    between = text[distance.end() : duration.start()]
    if (
        _BREAK.search(between)
        or re.search(r"\d", between)
        or len(between) > 50
        or not re.match(
            r"^[ \t]*(?:以内|之内|内)?(?:[，。；,;！]|$)", text[duration.end() :]
        )
    ):
        return text

    # Require a shared subject in the query, answer and the *same* source sentence.
    # Generic distance and time labels cannot identify the station or destination.
    prefix = text[: distance.start()]
    names = re.split(
        r"距离|相距|路程|厂区|预计|需要|报告|[的到离距为是与从至]|[^\u4e00-\u9fff]",
        prefix,
    )
    subject = next(
        (name for name in reversed(names) if len(name) >= 3 and name in question), ""
    )
    if not subject:
        return text
    matches = []
    seen = [set(), set()]
    for row in cited:
        for sentence in _BREAK.split(row["text"]):
            pair = list(_VALUE.finditer(sentence))
            for value in pair:
                if _key(value) in keys:
                    seen[keys.index(_key(value))].add(_qualifier(sentence, value))
            if list(map(_key, pair)) != keys or subject not in sentence:
                continue
            middle = sentence[pair[0].end() : pair[1].start()]
            if _UNSAFE.search(sentence) or len(middle) > 50 or re.search(r"\d", middle):
                continue
            matches.append([_qualifier(sentence, value) for value in pair])
    if len(matches) != 1 or any(len(forms) != 1 for forms in seen):
        return text
    approximate, limit = matches[0]
    if limit and not _qualifier(text, duration):
        text = text[: duration.end()] + limit + text[duration.end() :]
    if approximate and not _qualifier(text, distance):
        if prefix.endswith(("距离是", "距离为", "路程是", "路程为")):
            return prefix[:-1] + "约为" + text[distance.start() :]
        return prefix + approximate + text[distance.start() :]
    return text


_ORDER_REQUEST = re.compile(
    r"(?:请|还需|尚需|需要|需)(?:进一步)?(?:确认|核实|核对)"
    r"([一-龥A-Za-z0-9_-]{3,24}?)(?:和|与|及|、)([一-龥A-Za-z0-9_-]{3,24}?)"
    r"的(?:具体)?(启动|开启|关闭|操作)(?:顺序|次序)(?:是否一致)?[。.?]?"
)
_UNRESOLVED = re.compile(
    r"现场|实际|记录|执行情况|签字|版本|对照|对比|区别|差异|冲突|矛盾|"
    r"不|未|无法|可能|或|严禁|禁止|并非|错误|相反|例外|暂定|存疑|仅供|"
    r"(?:待|需(?:要)?|须)(?:进一步)?(?:确认|核对|核实|查证|验证)"
)
_TWO_STEPS = re.compile(
    r"(?:^|[,:])(?:\d+(?:\.\d+)*[、.]?)?(?:应当|应|须)?(?:首先|先)"
    r"([^,]{1,40}?)(?:,)?(?:然后|随后|再)([^,]{1,40})(?:,|$)"
)
_ACTION = r"(?:缓慢|逐步|依次)?(?:打开|开启|启动|关停|关闭|切断|接通|断开)"


def _sequence(sentence, names, mode):
    """Each named object and its action must be a whole step, not a substring."""
    match = _TWO_STEPS.search(sentence)
    if not match or re.search(
        "若|如果|除非|当|仅|待|后|之前|之后", sentence[: match.start()]
    ):
        return None
    steps = []
    for step in match.groups():
        for name in names:
            obj = re.escape(name)
            action = re.fullmatch(
                rf"({_ACTION}){obj}|(?:把|将)(?:系统中的)?{obj}({_ACTION})", step
            )
            if action:
                verb = action[1] or action[2]
                if mode in {"开启", "启动"} and not verb.endswith(
                    ("启动", "开启", "打开")
                ):
                    return None
                if mode == "关闭" and not verb.endswith(("关停", "关闭")):
                    return None
                steps.append((name, verb))
    if len(steps) == 2 and steps[0][0] != steps[1][0]:
        return steps
    return None


def redundant_order_request(message, question, verified, known):
    """Suppress only a request to confirm an already demonstrated two-step order."""

    def compact(s):
        return re.sub(r"[ \t]+", "", unicodedata.normalize("NFKC", s))

    msg, q = compact(message), compact(question)
    request = _ORDER_REQUEST.fullmatch(msg)
    if not request or not verified or _UNRESOLVED.search(q):
        return False
    a, b, mode = request.groups()
    if a in b or b in a or not re.search("先|顺序|次序", q) or "一致" in q:
        return False
    if (mode in {"启动", "开启"} and re.search("关闭|关停|先关", q)) or (
        mode == "关闭" and re.search("启动|开启|先开", q)
    ):
        return False
    # Do not silently shorten one of the names from the original question.
    if not any(
        re.search(
            rf"(?:^|[,:。?]|请问|核对|关于|中的){first}[和与及、]{second}"
            r"(?=$|[,:。?]|哪个|谁|哪一|的|先|应|按|如何|要|是|需|在)",
            q,
        )
        for first, second in ((a, b), (b, a))
    ):
        return False

    def statement(text):
        body = compact(text)
        sentences = [s for s in _BREAK.split(body) if a in s or b in s]
        if len(sentences) != 1 or _UNRESOLVED.search(body) or "?" in body:
            return None
        s = sentences[0]
        if s.count(a) == s.count(b) == 1:
            return _sequence(s, (a, b), mode)
        return None

    replies = [
        p for p in verified if a in compact(p["text"]) or b in compact(p["text"])
    ]
    if len(replies) != 1 or any(_UNRESOLVED.search(p["text"]) for p in verified):
        return False
    reply = replies[0]
    sequence = statement(reply["text"])
    ids = reply.get("evidence_ids", [])
    if not sequence or len(ids) != 1 or ids[0] not in known:
        return False
    if statement(known[ids[0]]["text"]) != sequence:
        return False
    # A different document, revision or passage can introduce conflicting
    # instructions even if the model omitted that evidence from its citation.
    for uid, row in known.items():
        if uid == ids[0]:
            continue
        body = compact(row["text"])
        if a in body or b in body:
            if (
                mode in {"启动", "开启"}
                and "关闭" in body
                and not re.search("开启|打开|启动", body)
            ):
                continue
            if (
                (a in body and b in body) or re.search("先|顺序|次序", body)
            ) and statement(body) != sequence:
                return False
    return True


_MARKING_REQUEST = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9]{3,30}?)(?:的)?(两侧|双侧|左侧|右侧)标线的"
    r"(?:具体)?颜色[和与及、]宽度(?:要求)?[。?]?"
)
_LENGTH = r"(?:0|[1-9]\d*)(?:\.\d+)?(?:mm|cm|m|毫米|厘米|米)"
_BOUND = r"(?:大于|小于|不小于|不大于|至少|至多|约|超过|不得小于|不得大于)?"
_MARKING_DETAILS = re.compile(
    rf"(?:的|,)?宽度(?:应|要|须)?(?:为)?({_BOUND}{_LENGTH})[,。]"
    rf"(两侧|双侧|左侧|右侧)(?:用|采用)(?:宽度|宽)?(?:为)?({_BOUND}{_LENGTH})"
    r"([红黄白蓝绿橙黑]色)((?:铅油|油漆|标|实|虚|警示|警戒)?线)(?:标明|标示|标识|划定)"
)


def redundant_marking_request(message, question, verified, known):
    """Check one dimensioned object and its side markings against a single source."""

    def compact(text):
        return re.sub(r"[ \t]+", "", unicodedata.normalize("NFKC", text))

    request = _MARKING_REQUEST.fullmatch(compact(message))
    q = compact(question)
    if (
        not request
        or len(verified) != 1
        or re.search("现场|实际|实测|验收|是否一致|核查记录", q)
    ):
        return False
    subject, side = request.groups()
    if not (
        re.search(rf"(?:^|[,?:]){subject}(?:的)?宽度", q)
        and re.search(rf"[,?。]{side}标线", q)
        and "颜色" in q
        and "宽度" in q
    ):
        return False
    reply = verified[0]
    ids = reply.get("evidence_ids", [])
    if len(ids) != 1 or ids[0] not in known:
        return False
    # Design specifications often insert 设/设置 between a location and object.
    # Preserve both parts, the object's own width and each bound in the comparison.
    answer = compact(reply["text"]).removesuffix("。")
    if not answer.startswith(subject):
        return False
    details = _MARKING_DETAILS.fullmatch(answer[len(subject) :])
    if not details or details[2] != side:
        return False
    cited = compact(known[ids[0]]["text"])
    first, _, rest = cited.partition("。")
    if _UNRESOLVED.search(rest):
        return False
    first = re.sub(r"^\(\d+\)", "", first)
    evidence = _MARKING_DETAILS.search(first)
    if (
        not evidence
        or evidence.end() != len(first)
        or evidence.groups() != details.groups()
    ):
        return False
    name = first[: evidence.start()]
    if name != subject and not any(
        name == subject[:i] + verb + subject[i:]
        for i in range(2, len(subject) - 1)
        for verb in ("设", "设置")
    ):
        return False
    # A second specification or a caveat may change which marking applies.
    others = [rest] + [
        compact(row["text"]) for key, row in known.items() if key != ids[0]
    ]
    return not any(
        re.search(
            r"标线|[红黄白蓝绿橙黑]色|另有规定|待确认|仅供参考|作废|以现场为准", text
        )
        or subject in text
        or name in text
        for text in others
    )
