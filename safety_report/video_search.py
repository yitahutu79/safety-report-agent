import re


def single_character_matches(chunks, query, limit):
    """Literal search for a single CJK character, which has no bigrams."""
    term = query.strip()
    if not re.fullmatch(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]", term):
        return None
    hits = (c for c in chunks if term in c.get("text", ""))
    return sorted(hits, key=lambda c: len(c["text"]))[:limit]


def question_time(query):
    at = None
    if re.search(r"视频|字幕|音频|画面|录像|语音|录音", query):
        stamp = re.search(r"(?<![\d:])(?:(\d+):)?(\d{1,2}):([0-5]\d)(?![\d:])", query)
        seconds = re.search(
            r"(?:第|在|到|约|视频|画面|字幕)\s*(?:(\d+)\s*分)?\s*(\d+(?:\.\d+)?)\s*秒",
            query,
        )
        if stamp:
            at = int(stamp[1] or 0) * 3600 + int(stamp[2]) * 60 + int(stamp[3])
        elif seconds:
            at = int(seconds[1] or 0) * 60 + float(seconds[2])
    return at


def time_distance(ch, at):
    timing = re.match(
        r"video\[(\d+(?:\.\d+)?)s(?:-(\d+(?:\.\d+)?)s)?\]", ch.get("locator", "")
    )
    if not timing:
        return None
    begin, end = float(timing[1]), float(timing[2] or timing[1])
    gap = max(0, begin - at, at - end)
    if gap > 5:
        return None
    return gap


def _compact(text):
    import unicodedata
    return re.sub(r"[\s，。、“”！？,.!?]+", "", unicodedata.normalize("NFKC", text))


def _phrase(query):
    # Only expand short Chinese inputs or a quoted phrase in a video question.
    if re.search(r"视频|字幕|画面|语音|录音|转写", query):
        quoted = re.search(r'[「“"]([^」”"]{1,48})[」”"]', query)
        if quoted:
            query = quoted[1]
    term = _compact(query)
    return term if re.fullmatch(r"[\u3400-\u9fff]{1,24}", term) else ""


def video_matches(blocks, query):
    """Return positions in authorized, unmodified blocks. Never correct a transcript."""
    term = _phrase(query)
    if not term:
        return
    n = len(term)
    sounds = None
    for i, block in enumerate(blocks):
        if not (block.get("locator") or "").startswith("video["):
            continue
        text = _compact(block.get("text", ""))
        if term in text:
            yield i, "文字匹配"
            continue
        if n < 2 or len(text) < n:
            continue
        if sounds is None:
            from pypinyin import lazy_pinyin
            sounds = lazy_pinyin(term)
        near = False
        for run in re.findall(r"[\u3400-\u9fff]+", text):
            if len(run) < n:
                continue
            syllables = lazy_pinyin(run)
            for j in range(len(run) - n + 1):
                if syllables[j:j+n] == sounds:
                    yield i, "同音候选"
                    break
                if n >= 3 and not near:
                    near = sum(a != b for a, b in zip(term, run[j:j+n])) == 1
            else:
                continue
            break
        else:
            if near:
                yield i, "近似候选"


def guide_matches(blocks, params):
    query = params.get("query")
    if not isinstance(query, str) or not 1 <= len(query) <= 64:
        raise ValueError("请输入简短的视频关键词")
    return {"matches": list(video_matches(blocks, query))}


def prioritize_video(chunks, results, query, limit):
    """Merge with hybrid retrieval only after authorization and scope filtering."""
    matches = list(video_matches(chunks, query))
    if not matches:
        return results
    priority = {"文字匹配": 0, "同音候选": 1, "近似候选": 2}
    matches.sort(key=lambda m: priority[m[1]])
    hits = [dict(chunks[i], video_match=kind) for i, kind in matches]
    tagged = {c["id"]: c for c in hits}
    # Reserve room for non-video evidence. A fuzzy hit cannot displace a literal answer.
    term = _phrase(query)
    direct = [c for c in results if c["id"] not in tagged and term in _compact(c["text"])]
    merged = direct + hits[:max(1, limit // 2)] + [tagged.get(c["id"], c) for c in results] + hits
    unique = {}
    for c in merged:
        unique.setdefault(c["id"], c)
    return list(unique.values())[:limit]
