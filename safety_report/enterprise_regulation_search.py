"""Realm-local official source discovery with explicit, keyword-only network opt-in."""

from concurrent.futures import ThreadPoolExecutor, wait
from html import unescape
import json
import re
from threading import BoundedSemaphore
import unicodedata
from urllib.parse import quote, urlencode, urlsplit

from . import public_research
from .documents import tokens
from .enterprise_regulations import RECOMMENDED_FEEDS, fetch_official, official_url, standards_portal
from .enterprise_security import Forbidden

GOV_SEARCH = "https://sousuo.www.gov.cn/search-gov/data"
SEARCH_TIMEOUT = 10
# Prevent a slow provider from tying up request handlers or accumulating queued queries.
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="regulation-discovery")
_SLOTS = BoundedSemaphore(6)


def _url(value):
    if (not isinstance(value, str) or len(value) > 2048 or "\\" in value
            or any(ch.isspace() or not ch.isprintable() for ch in value)):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "http" and parsed.port is None:
            parsed = parsed._replace(scheme="https")
        url = parsed._replace(fragment="").geturl()
        official_url(url)
        if "@" in parsed.netloc or not re.fullmatch(r"(?:[a-z0-9-]+\.)+gov\.cn", parsed.hostname):
            return ""
        return url
    except ValueError:
        return ""


def _text(value, size):
    if not isinstance(value, str):
        return ""
    clean = re.sub(r"<[^>]*>", "", unescape(value[:4096]))
    return " ".join(clean.split())[:size]


def _key(value):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", value).casefold())


def _score(terms, name, summary):
    """Require every keyword, favor exact titles and preserve complete standard numbers."""
    title = _key(name)
    text = _key(summary)
    score = 0
    for term in terms:
        if term in title:
            score += 10
        elif term in text:
            score += 4
        elif len(term) >= 4 and not any(ch.isdigit() for ch in term):
            pieces = tokens(term)
            if not pieces or len(pieces & tokens(title)) / len(pieces) < 0.65:
                return 0
            score += 2
        else:
            return 0
    return score + (8 if "".join(terms) == title else 0)


def _government(query):
    params = urlencode({"q": query, "t": "zhengcelibrary", "p": 0, "n": 10}, quote_via=quote)
    snapshot = fetch_official(GOV_SEARCH + "?" + params, json_response=True, timeout=5)
    response = json.loads(snapshot["raw"])
    search = response.get("searchVO")
    if response.get("code") != 200 or not isinstance(search, dict):
        raise ValueError("国务院政策文件库未返回检索结果")
    # The policy library has several result tabs. Exclude general news/commentary.
    groups = search.get("catMap") or {}
    rows = list(search.get("listVO") or [])
    for key in ("gongwen", "bumenfile", "gongbao"):
        rows.extend((groups.get(key) or {}).get("listVO") or [])
    return rows


def _web(query):
    return public_research.search(query, backends=("yahoo", "duckduckgo"), timeout=5)


def _online(query):
    futures = {}
    providers, warnings, items = [], [], []
    sources = (("government", "国务院政策文件库", _government),
               ("web", "DDGS 公共搜索（Yahoo、DuckDuckGo）", _web))
    for origin, name, func in sources:
        if not _SLOTS.acquire(blocking=False):
            warnings.append(name + "繁忙，请稍后重试")
            continue
        try:
            # No store, document, account, project context or credentials enter a worker.
            job = _POOL.submit(func, query)
        except RuntimeError:
            _SLOTS.release()
            warnings.append(name + "暂不可用")
            continue
        job.add_done_callback(lambda _: _SLOTS.release())
        futures[job] = (origin, name)
    done, _ = wait(futures, timeout=SEARCH_TIMEOUT)
    for job, (origin, name) in futures.items():
        if job not in done:
            job.cancel()
            warnings.append(name + "响应超时")
            continue
        try:
            rows = job.result()
        except ImportError:
            warnings.append(name + "组件未安装，其他来源仍可检索")
            continue
        except Exception:
            # Never echo third-party diagnostics, which may include the request URL.
            warnings.append(name + "暂不可用，已保留其他来源")
            continue
        providers.append(name)
        for row in rows[:100]:
            if isinstance(row, dict):
                items.append(dict(
                    name=row.get("title"), url=row.get("url") or row.get("href") or row.get("link"),
                    summary=row.get("summary") or row.get("body") or row.get("snippet"),
                    origin=origin,
                ))
    return items, providers, warnings


def _local_documents(store, user, query):
    # The existing search applies grants before retrieval and withholds protected text.
    hits = store.search(user, query, semantic=False, limit=20,
                        filters={"classification": "public_regulation", "match": "all"})["results"]
    snippets = {}
    for hit in hits:
        snippets.setdefault((hit["document_id"], hit["document_revision"]), hit.get("text", ""))
    with store.connect() as db:
        docs = db.execute(
            "SELECT * FROM documents WHERE classification='public_regulation' AND status='approved'"
        ).fetchall()
    for d in docs:
        try:
            meta = store.document_metadata(user, d["id"], d["current_revision"])
        except Forbidden:
            continue
        summary = snippets.get((d["id"], d["current_revision"]), "")
        if summary:
            pos = summary.casefold().find(query.split()[0].casefold())
            summary = summary[max(0, pos - 50):]
        yield dict(name=d["name"], url=meta.get("source_url"), document_id=d["id"],
                   origin="library", validity_status=store.regulation_status(meta), summary=summary)


def _directory(store, feeds):
    for entry in [*RECOMMENDED_FEEDS, *feeds]:
        yield dict(name=entry["name"], url=entry["url"], kind=entry["kind"], origin="directory")
    # Only inspect the latest cached standard index per subscribed catalogue. No live pull.
    with store.connect() as c:
        rows = c.execute("""
            SELECT s.id,s.body FROM feeds f JOIN snapshots s ON s.id=(
              SELECT id FROM snapshots WHERE feed_id=f.id AND url=f.url ORDER BY at DESC LIMIT 1
            ) WHERE f.kind='standard_catalog' AND f.enabled=1
        """).fetchall()
    for snapshot in rows:
        for entry in store.snapshot_body(snapshot).get("catalog_entries", []):
            yield dict(name=entry["name"], url=entry["url"], origin="directory",
                       summary=entry.get("event"), validity_status=entry.get("validity_status"))


def search_regulations(store, user, query, *, online=False):
    """Return candidate links only. Discovery never imports, approves or subscribes."""
    store.admin(user)
    if not isinstance(online, bool):
        raise ValueError("请明确选择是否联网检索")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 160:
        raise ValueError("法规关键词需为 1 至 160 字")
    query = query.strip()
    terms = list(filter(None, map(_key, re.split(r"[\s、,，;；]+", query))))
    if not terms or not query.replace("　", " ").isprintable():
        raise ValueError("请输入有效的法规名称、标准编号或检索词")
    feeds = store.feeds(user)
    subscribed = {_url(f["url"]) for f in feeds if f["enabled"]}
    items = list(_directory(store, feeds))
    providers = ["本域已审核公开法规", "官方来源目录"]
    warnings, search_links = [], []
    if online:
        params = urlencode({"q": query, "t": "zhengcelibrary"}, quote_via=quote)
        search_links.append({"name": "国务院政策文件库",
                             "url": "https://sousuo.www.gov.cn/zcwjk/policyDocumentLibrary?" + params})
        external, channels, warnings = _online(query)
        providers.extend(channels)
        items.extend(external)
    items.extend(_local_documents(store, user, query))
    priorities = {"library": 4, "directory": 3, "government": 2, "web": 1}
    results = {}
    for row in items:
        name, summary = _text(row.get("name"), 120), _text(row.get("summary"), 240)
        url, origin = _url(row.get("url")), row["origin"]
        if not name or (not url and origin != "library"):
            continue
        score = _score(terms, name, summary)
        if not score:
            continue
        kind = "standard_catalog" if url and standards_portal(url) else row.get("kind", "document")
        entry = dict(name=name, summary=summary, url=url, kind=kind, origin=origin,
                     document_id=row.get("document_id", ""),
                     validity_status=row.get("validity_status") or "unknown",
                     subscribed=bool(url and url in subscribed))
        key = url or entry["document_id"]
        priority = priorities[origin]
        if key not in results or (priority, score) > results[key][:2]:
            results[key] = (priority, score, entry)
    ranked = sorted(results.values(), key=lambda r: (-r[1], -r[0], len(r[2]["name"])))
    # A policy may appear twice in different tabs of the same government engine.
    # Do not merge distinct local documents or the same title from different sites.
    shown, seen = [], set()
    for _, _, entry in ranked:
        if entry["origin"] in {"government", "web"}:
            key = (urlsplit(entry["url"]).hostname, _key(entry["name"]))
            if key in seen:
                continue
            seen.add(key)
        shown.append(entry)
        if len(shown) == 30:
            break
    store.audit(user["id"], "regulation_search", ("online:" if online else "local:") + str(len(shown)))
    return dict(results=shown, online=online, providers=providers, warnings=warnings, search_links=search_links)
