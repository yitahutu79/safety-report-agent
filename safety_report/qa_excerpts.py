"""Keep named lists and their heading together inside the authorized Word window."""

import re

from .qa_ranking import _normalize, contains_label

_NUMBER = re.compile(
    r"([一-龥]{2,14})[:=][-+]?\d+(?:\.\d+)?(?:[a-z°%/²³0-9]{1,9}|[一-龥]{1,4})"
)
_STATE = re.compile(
    r"([一-龥a-z0-9#]{3,24}?(?:\([一-龥]{2,12}\)[一-龥]{0,5})?)(?:[:=])?(开启|关闭|打开|断开|接通|启用|停用)"
)
_LOC = re.compile(r"body\[(\d+)\]")


def named_block(question, candidates, hits, limit):
    """Require an unbroken, ordered source block. Reject duplicate fields and other revisions."""
    q = _normalize(question).rstrip("?。")
    if limit < 3 or re.search(
        r"实际|实测|为什么|如何|是否|计算|同时|对比|比较|合规|后果|原因|分别在哪|[?;]",
        q,
    ):
        return None
    state = re.search(r"(?:各|分别)?(?:应|要)?(?:处于|为|是)(?:什么|何种|哪些)状态$", q)
    numeric = re.search(r"(?:分别|各)(?:列为|为|是)?多少$", q)
    if not (state or numeric):
        return None
    row_pattern = _STATE if state else _NUMBER
    asked = q[: (state or numeric).start()]
    positions = {c["id"]: i for i, c in enumerate(candidates)}
    options = []
    for anchor in hits[:4]:
        title = _normalize(anchor["text"])
        loc = _LOC.fullmatch(anchor.get("locator", ""))
        if not loc or anchor.get("table_rows") or anchor["id"] not in positions:
            continue
        if state:
            subject = re.match(
                r"([一-龥a-z0-9#]{2,16}?)(?:的)?(?:正常)?(?:使用前|启动前|启动后|停机后|运行中|作业前|作业后)",
                title,
            )
            if (
                not subject
                or not contains_label(q, subject[1])
                or not title.endswith("状态:")
                or not any(
                    word in q and word in title
                    for word in (
                        "使用前",
                        "启动前",
                        "启动后",
                        "停机后",
                        "运行中",
                        "作业前",
                        "作业后",
                    )
                )
            ):
                continue
        elif not (
            re.fullmatch(r"[a-z0-9一-龥]{2,32}(?:规程|说明书|手册|参数)", title)
            and (
                contains_label(q, title)
                or (
                    re.match(r"[a-z]{2,}(?=[一-龥])", title)
                    and len(re.sub(r"^[a-z]+", "", title)) >= 5
                    and re.search(
                        r"(?<![a-z0-9])" + re.escape(re.sub(r"^[a-z]+", "", title)), q
                    )
                )
            )
        ):
            continue
        start = positions[anchor["id"]] + 1
        rows = []
        for offset, item in enumerate(candidates[start : start + 20], 1):
            if (
                item.get("locator") != f"body[{int(loc[1]) + offset}]"
                or item.get("table_rows")
                or not all(
                    anchor.get(k) and anchor[k] == item.get(k)
                    for k in ("document_id", "document_revision", "source")
                )
            ):
                break
            line = _normalize(item["text"]).rstrip("。;")
            if (
                offset == 1
                and not state
                and re.fullmatch(r"(?:1[.、]?)?[一-龥]{2,14}(?:参数|指标)", line)
            ):
                continue
            m = row_pattern.fullmatch(line)
            if not m:
                break
            if m[1] in asked:
                rows.append((m[1], item))
        if not (2 <= len(rows) < min(6, limit)) or len({k for k, _ in rows}) != len(
            rows
        ):
            continue
        rows.sort(key=lambda row: asked.index(row[0]))
        labels = "(?:、|和|与|及|,|以及)".join(re.escape(k) for k, _ in rows)
        if not re.search(r"(?:^|把|的|中|,|里|将|列出|核对)" + labels + "$", asked):
            continue
        options.append([anchor, *(item for _, item in rows)])
    if len(options) != 1:
        return None
    block = options[0]
    ids = tuple(i["id"] for i in block)
    return [
        *(dict(i, qa_block_ids=ids) for i in block),
        *(i for i in hits if i["id"] not in ids),
    ][:limit]


def excerpts(question, known):
    """Only project whole short fields, or one explicitly requested note / causal statement."""
    if not known:
        return None
    ids = next(iter(known.values())).get("qa_block_ids")
    if (
        ids
        and tuple(known) == ids
        and all(i.get("qa_block_ids") == ids for i in known.values())
    ):
        return {
            "paragraphs": [
                {"text": known[key]["text"].strip(), "evidence_ids": [ids[0], key]}
                for key in ids[1:]
            ],
            "missing": [],
        }
    q = _normalize(question)
    if re.search("实测|现场|是否符合|依据法规|计算|推断|实际|推测", q):
        return None
    short = _categories(q, known) or _joint_reason(q, known)
    if short:
        return short
    # Location words in a question locate the note, not the required action.
    if (
        len(known) == 1
        and re.search("末尾|末行|表尾|表下注|附注", q)
        and re.search("要求|提交|提供", q)
    ):
        key, row = next(iter(known.items()))
        text = row["text"].strip()
        if (
            not row.get("table_rows")
            and re.fullmatch(r"[^\n。；|]{8,75}。", text)
            and len(
                {
                    w
                    for w in (
                        "盖章",
                        "签字",
                        "电子版",
                        "纸质版",
                        "原件",
                        "复印件",
                        "扫描件",
                    )
                    if w in q and w in text
                }
            )
            >= 2
        ):
            return {
                "paragraphs": [{"text": text, "evidence_ids": [key]}],
                "missing": [],
            }
    if not (
        re.search("为什么|原因|为何", q)
        and re.search("(?:没有|不|未)(?:考虑|计入|纳入)", q)
    ):
        return None
    choices = []
    for key, row in known.items():
        if row.get("table_rows"):
            continue
        for sentence in re.findall(r"(?:^|(?<=。))[^。\n|]{12,240}。", row["text"]):
            cause = re.search(
                r"(?:故|因此|所以)(?:本次|此次)?(?:评价|评估|核算|统计)(?:不|未)(?:考虑|计入|纳入)([一-龥]{2,18})。$",
                sentence,
            )
            if cause and cause[1] in q:
                choices.append((key, sentence))
    if len(choices) == 1:
        key, sentence = choices[0]
        return {
            "paragraphs": [{"text": sentence, "evidence_ids": [key]}],
            "missing": [],
        }
    return None


def _categories(q, known):
    """Bind every named load to its own classification, including any subclass."""
    names = re.search(
        r"(?:^|,)([一-龥a-z0-9#]{3,24}?)[与和、]([一-龥a-z0-9#]{3,24}?)(?:各|分别)?属于哪一?级负荷[?。]?$",
        q,
    )
    if not names or names[1] == names[2]:
        return None
    answers = {}
    for name in names.groups():
        values = {}
        for key, row in known.items():
            for part in re.split(r"[,。;:\n]", _normalize(row["text"])):
                pair = re.fullmatch(
                    r"([一-龥a-z0-9#]{2,30}?)(?:为|属于)([一二三]级负荷(?:中特别重要负荷)?)",
                    part,
                )
                if pair and name == pair[1].replace("负荷用电", "用电"):
                    values.setdefault(pair[2], key)
        if len(values) != 1:
            return None
        answers[name] = next(iter(values.items()))
    return {
        "paragraphs": [
            {"text": f"{name}为{value}。", "evidence_ids": [key]}
            for name, (value, key) in answers.items()
        ],
        "missing": [],
    }


def _joint_reason(q, known):
    """Keep two reasons explicitly paired in one record; do not add an inferred standard."""
    if (
        not re.search("为什么|为何|原因", q)
        or not re.search("不计|不考虑|忽略", q)
        or re.search("法规|标准|编号|条款|合规|计算|是否|具体数值", q)
    ):
        return None
    matches = []
    for key, row in known.items():
        if not row.get("table_rows") or row.get("table_overflow"):
            continue
        for line in row["text"].splitlines():
            cells = [part.partition("=")[2].strip() for part in line.split("|")]
            if len(cells) < 2 or not all(cells):
                continue
            names = _normalize(cells[-2]).split("、")
            if len(names) != 2 or not all(
                len(n) >= 3 and contains_label(q, n) for n in names
            ):
                continue
            reasons = cells[-1].rstrip("。").split("。")
            if len(reasons) != 2 or not all(
                re.fullmatch(r"[^|。]{5,80}(?:不计|不考虑|忽略)", r) for r in reasons
            ):
                continue
            if not all(
                any(n[i : i + 2] in _normalize(r) for i in range(len(n) - 1))
                for n, r in zip(names, reasons)
            ):
                continue
            if any(
                len(original) >= 2 and list(original[-2:]) == cells[-2:]
                for original in row["table_rows"][1:]
            ):
                matches.append((key, cells[-1]))
    if len(matches) == 1:
        key, text = matches[0]
        return {"paragraphs": [{"text": text, "evidence_ids": [key]}], "missing": []}
    return None
