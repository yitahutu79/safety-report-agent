"""Separate project/public retrieval and human-labelled retrieval evaluation."""
from .documents import HybridEvidenceIndex, EvidenceIndex, tokens
import re


_CELL = re.compile(r"(?<![A-Z0-9_$.-])\$?([A-Z]{1,3})\$?([1-9]\d{0,6})(?![A-Z0-9_$.\-])", re.I | re.ASCII)
_SHEET_ROW = re.compile(r"xl/worksheets/sheet(\d+)\.xml:row\[(\d+)\]", re.I)


def spreadsheet_matches(query, chunks):
    """Resolve a single explicit cell within already-authorized worksheet rows."""
    import unicodedata
    from .knowledge_qa import _number, _ORDINAL

    query = unicodedata.normalize("NFKC", query)
    if not re.search(r"单元格|表头|工作表|Excel|\.xlsx?|sheet\s*\d+|字段名", query, re.I):
        return None
    cells = _CELL.findall(query)
    if len(cells) != 1 or re.search(r"型号|机型|牌号|化学式", query):
        return None
    column, row = cells[0]
    coordinate = column.upper() + row
    indices = {
        _number(m) for m in re.finditer(
            rf"(?<=sheet)\d+|(?<=第){_ORDINAL}(?=(?:张|个)?(?:工作)?表)",
            re.sub(r"\s+", "", query), re.I,
        )
    }
    # Explicit names only. A short name may be a substring of another tab.
    names = set(re.findall(r'(?:工作表|表格)\s*[「“"\']([^」”"\']+)[」”"\']', query))
    names.update(re.findall(r'[「“"\']([^」”"\']+)[」”"\']\s*工作表', query))
    files = re.findall(r"《([^》]+\.xlsx?)》", query, re.I)
    hits = []
    for chunk in chunks:
        address = _SHEET_ROW.fullmatch(chunk.get("locator") or "")
        if not address or address[2] != row:
            continue
        sheet_number = str(chunk.get("sheet_index") or address[1])
        if indices and sheet_number not in indices:
            continue
        if names and unicodedata.normalize("NFKC", chunk.get("sheet_name") or "") not in names:
            continue
        if files and chunk.get("source") not in files:
            continue
        for cell in re.split(r" \| (?=[A-Za-z]{1,3}\d+=)", chunk.get("raw_text") or chunk.get("text", "")):
            key, _, value = cell.partition("=")
            if key.strip().upper() == coordinate and value.strip():
                hits.append({**chunk, "text": cell, "cell_address": coordinate,
                             "sheet_index": int(sheet_number)})
                break
    hits.sort(key=lambda item: (item.get("source") or "", item["sheet_index"]))
    for hit in hits:
        hit["cell_hit_count"] = len(hits)
    return hits


def search_project(chunks, index_path, query, limit):
    from .video_search import prioritize_video, question_time, single_character_matches, time_distance
    literal = single_character_matches(chunks, query, limit)
    if literal is not None:
        return literal, "literal", ""
    at = question_time(query)
    if at is not None:
        hits = [dict(c, time_distance=gap) for c in chunks if (gap := time_distance(c, at)) is not None]
        return sorted(hits, key=lambda c: c["time_distance"])[:limit], "video_time", ""

    from .knowledge_qa import article_matches
    articles = article_matches(query, chunks)
    if articles is not None:
        return articles[:limit], "article", ""
    cells = spreadsheet_matches(query, chunks)
    if cells is not None:
        return cells[:limit], "spreadsheet", ""
    index = HybridEvidenceIndex(chunks, index_path)
    try:
        results = index.search(query, max(limit*3,20))
        results = expand_source_context(chunks,results,query,limit)
        mode = 'hybrid_qdrant_rrf' if index.client and not index.semantic_error else 'keyword_fallback'
        return prioritize_video(chunks, results, query, limit), mode, index.semantic_error
    finally:
        index.close()


def expand_source_context(chunks,results,query,limit):
    """Resolve short title hits to adjacent original blocks, never crossing a source revision."""
    def body(item):
        match=re.fullmatch(r'body\[(\d+)\]',item.get('locator',''))
        return int(match[1]) if match else None
    def title(item):
        text=item.get('text','').strip()
        return len(text)<180 and bool(re.match(r'^(?:\d+(?:\.\d+)*|表\s*\d|附件\s*\d|附图\s*\d)',text)) and not re.search(r'[。；]|成立于|经营范围',text)
    pool=chunks
    filenames=re.findall(r'《([^》]+\.(?:pdf|docx|txt|doc))》',query,re.I)
    if filenames and any(c.get('source') in filenames for c in pool):pool=[c for c in pool if c.get('source') in filenames]
    identifiers=re.findall(r'(?<![A-Za-z0-9])[A-Za-z]{1,16}[-－–—]\d[A-Za-z0-9-]*(?![A-Za-z0-9])',query)
    patterns=[re.compile(r'(?<![A-Za-z0-9])'+re.escape(code).replace(r'\-',r'[-－–—]')+r'(?![A-Za-z0-9])',re.I) for code in identifiers]
    anchored=[c for c in pool if all(pattern.search(c.get('text','')) for pattern in patterns)] if patterns else []
    ranks={item['id']:i for i,item in enumerate(results)}
    if patterns:results=anchored
    elif filenames:results=[c for c in results if c in pool]
    for item in results:ranks.setdefault(item['id'],len(ranks))
    candidates={item['id']:item for item in results}
    for rank,item in enumerate(results):
        number=body(item)
        if number is None or not title(item):continue
        for other in chunks:
            n=body(other)
            if n is not None and number<n<=number+3 and other.get('source')==item.get('source') and other.get('sha256')==item.get('sha256') and other.get('document_id')==item.get('document_id') and other.get('document_revision')==item.get('document_revision') and not title(other):
                candidates[other['id']]=other;ranks.setdefault(other['id'],rank)
    query_tokens=tokens(query)
    field_aliases={'成立日期':('成立日期','成立于','注册时间','成立时间'),'经营范围':('经营范围',),'名称':('企业名称','公司名称','有限公司'),'地址':('注册地址','建设地址','地址'),'生产规模':('生产规模','年产','产能'),'产品名称':('产品名称',),'通用名称':('通用名称',),'危险性分类':('危险性概述','GHS危险性类别','危险性分类')}
    aspects=[aliases for field,aliases in field_aliases.items() if field in query]
    def score(item):
        text=item.get('text','');overlap=len(tokens(text)&query_tokens)
        # Concrete body evidence outranks headings that merely repeat the question.
        substantive=not title(item)
        return (substantive,sum(any(term in text for term in aliases) for aliases in aspects),overlap,-ranks[item['id']])
    ranked=sorted(candidates.values(),key=score,reverse=True)
    relation=bool(patterns and re.search(r'实际使用|是否.{0,12}(?:对应|关联|匹配)|建立.{0,8}(?:对应|关联)',query))
    if relation and anchored:
        # Identity evidence and project-use evidence are separate retrieval branches.
        # A generic material list need not repeat the supplier's product identifier.
        primary=ranked[:max(1,limit//2)]
        primary_sources={c.get('source') for c in anchored}
        context_pool=[c for c in chunks if c.get('source') not in primary_sources]
        context=EvidenceIndex(context_pool).search(query,limit-len(primary)) if context_pool else []
        return primary+context
    return ranked[:limit]


def retrieval_metrics(results, relevant_ids, limit):
    if not isinstance(relevant_ids, list) or not relevant_ids or not all(isinstance(x, str) and x for x in relevant_ids):
        raise ValueError('请至少提供一个人工标注的相关证据 ID')
    gold = set(relevant_ids)
    found = [item['id'] for item in results[:limit]]
    hits = len(set(found) & gold)
    return {'relevant_count': len(gold), 'returned_count': len(found), 'hit_count': hits,
            'precision_at_k': hits / limit, 'precision_returned': hits / len(found) if found else 0.0,
            'recall_at_k': hits / len(gold), 'hit_rate': int(hits > 0),
            'unretrieved_relevant_ids': sorted(gold - set(found))}
