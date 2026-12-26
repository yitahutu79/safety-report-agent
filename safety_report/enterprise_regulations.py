"""Official-source snapshots, conservative status extraction and daily polling.
Public network fetches accept only HTTPS government hosts and pin a validated public
IP at TLS connect time; private documents never enter the network request.
"""

import hashlib, http.client, ipaddress, json, re, secrets, socket, ssl, time
import base64
import os
import unicodedata
from datetime import date
from urllib.parse import urlsplit, urljoin
from html.parser import HTMLParser
from .enterprise_security import Forbidden

MAX_BYTES = 10_000_000
SNAPSHOT_PARSER = 1
STANDARD_PORTAL = 'std.samr.gov.cn'
STANDARD_NOTICE_HOST = 'std.sacinfo.org.cn'
STANDARD_NO = re.compile(r'^GB(?:/[TZ])?\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d{4}(?=\s|$)')
EDITION = re.compile(r'^(?:GB|AQ|YJ|MT|JG|JT|HG|JB|DL|DB\d{2})(?:/[TZ])?\s*\d+(?:\.\d+)*\s*[-—–－]\s*\d{4}(?=\s|$)')
MEM_STANDARDS = 'https://www.mem.gov.cn/fw/flfgbz/bz/bzwb/'
MEM_RULES = "https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/"
MEM_LAWS = "https://www.mem.gov.cn/fw/flfgbz/fg/xzfg_6144/"
SHANDONG_RULE = "https://sd.chinamine-safety.gov.cn/articles/ch00695/202112/fdf77681-9868-403f-86f0-a544414adedd.shtml"
SHANDONG_PDF = "https://www.sd.msa.gov.cn/attach/0/ff6807104df9491e9e466e4de20f6283.pdf"
EQUIPMENT_STANDARD = MEM_STANDARDS + "202611/t20261130_741204.shtml"
DEFAULT_DAILY_SOURCES = (
    "https://std.samr.gov.cn/gb/", SHANDONG_RULE, "https://std.samr.gov.cn/hb/",
    MEM_RULES, MEM_LAWS, EQUIPMENT_STANDARD,
)


def mem_standard_page(url):
    return url.startswith(MEM_STANDARDS) and bool(
        re.fullmatch(r'\d{6}/t\d{8}_\d+\.shtml', url.removeprefix(MEM_STANDARDS))
    )


def official_url(url):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.username
        or p.password
        or not p.hostname
        or not p.hostname.endswith(".gov.cn")
        or p.port not in {None, 443}
    ):
        raise ValueError("仅接受政府域名HTTPS公开来源")
    return p


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address):
        super().__init__(host, timeout=25, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def fetch_official(url, *, json_response=False, timeout=25):
    for _ in range(4):
        p = official_url(url)
        addresses = {
            str(r[4][0])
            for r in socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
        }
        if not addresses or any(
            not ipaddress.ip_address(a).is_global for a in addresses
        ):
            raise ValueError("政府来源解析到非公网地址，已阻止")
        connection = PinnedHTTPS(p.hostname, sorted(addresses)[0])
        connection.timeout = timeout
        try:
            connection.request(
                "GET",
                (p.path or "/") + ("?" + p.query if p.query else ""),
                headers={
                    "User-Agent": "SafetyKnowledgeUpdater/1.0",
                    "Accept-Encoding": "identity",
                    "Accept": "application/json" if json_response else "text/html,application/pdf,text/plain",
                },
            )
            r = connection.getresponse()
            if r.status in {301, 302, 303, 307, 308}:
                url = urljoin(url, r.getheader("Location", ""))
                continue
            if r.status != 200:
                raise ValueError("官方来源HTTP " + str(r.status))
            raw = r.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("官方来源文件超过10MB，请单独导入")
            encoding = r.getheader("Content-Encoding", "").lower()
            if encoding == "gzip" or raw.startswith(b"\x1f\x8b"):
                import gzip, io

                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                    raw = stream.read(MAX_BYTES + 1)
            elif encoding == "deflate":
                import zlib

                raw = zlib.decompressobj().decompress(raw, MAX_BYTES + 1)
            elif encoding and encoding != "identity":
                raise ValueError("来源返回不支持的压缩格式：" + encoding)
            if len(raw) > MAX_BYTES:
                raise ValueError("官方来源解压后超过10MB")
            return {
                "url": url,
                "raw": raw,
                "content_type": r.getheader("Content-Type", ""),
                "at": time.time(),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        finally:
            connection.close()
    raise ValueError("官方来源重定向过多")


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.current = None
        self.label = ""

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.current = dict(attrs).get("href")
            self.label = ""

    def handle_data(self, data):
        if self.current:
            self.label += data

    def handle_endtag(self, tag):
        if tag == "a" and self.current:
            self.links.append((self.current, self.label.strip()))
            self.current = None


def decode(raw):
    for encoding in ["utf-8", "gb18030"]:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="replace")


def standards_portal(url):
    return urlsplit(url).hostname == STANDARD_PORTAL


def standard_detail(snapshot):
    """A SAMR detail page identifies one edition. Linked editions can have opposite statuses."""
    if urlsplit(snapshot["url"]).path != "/gb/search/gbDetailed":
        return None
    from lxml import html
    page = html.fromstring(decode(snapshot["raw"]))
    codes = {node.text_content().strip() for node in
             page.xpath('//dt[normalize-space(.)="标准号"]/following-sibling::*[1][self::dd]')}
    headers = page.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," page-header ")]')
    if len(codes) != 1 or len(headers) != 1:
        raise ValueError("国家标准详情页未能唯一确认标准号和标题，请核对官方页面")
    number = codes.pop()
    title = headers[0].xpath("string(.//h4)").strip()
    if not STANDARD_NO.fullmatch(number) or not title:
        raise ValueError("国家标准详情页缺少完整版本号或标题")
    labels = [node.text_content().strip() for node in headers[0].xpath(
        './/span[contains(concat(" ",normalize-space(@class)," ")," s-status ")]')]
    status = publication_status("\n".join("标准状态：" + label for label in labels))
    replacements = []
    for node in page.xpath('//div[normalize-space(.)="被以下标准替代"]/following-sibling::div[1]//a'):
        code = node.text_content().strip()
        if STANDARD_NO.fullmatch(code) and code not in replacements:
            replacements.append(code)
    event = status["validity_evidence"] or "状态待核实"
    if replacements:
        event += " · 替代标准 " + "、".join(replacements[:5])
    return {"number": number, "name": f"{number} {title}"[:250], "url": snapshot["url"],
            "event": event, "industry_tags": interpretation(title)["industry_tags"], **status}


def standard_catalog_links(snapshot):
    """Collect visible catalogue entries. External notices are browser links only."""
    if standards_portal(snapshot["url"]):
        detail = standard_detail(snapshot)
        if detail:
            return [detail]
    parser = Links()
    parser.feed(decode(snapshot["raw"]))
    entries = {}
    for href, label in parser.links:
        label = ' '.join(label.split())
        try:
            if href.startswith('gb/search/gbDetailed?'):
                href = '/' + href
            url = urljoin(snapshot["url"], href)
            domain = urlsplit(url)
            is_notice = (
                domain.hostname == STANDARD_NOTICE_HOST
                and domain.path == '/gnocHb/queryInfo'
                and '标准' in label
            )
            # The official listing publishes these links with http even though the
            # notice service serves HTTPS. This is a link, never a server fetch.
            if is_notice and domain.scheme == 'http' and domain.port is None:
                domain = domain._replace(scheme='https')
                url = domain.geturl()
            if domain.scheme != 'https' or domain.username or domain.password or domain.port not in {None, 443}:
                continue
        except ValueError:
            continue
        number = STANDARD_NO.match(label) if domain.hostname == STANDARD_PORTAL else None
        if number or is_notice:
            entries.setdefault(url, {
                'url': url,
                'name': label[:250],
                'number': number.group().strip() if number else '',
            })
        if len(entries) == 100:
            break
    # Only trust a status attached to the exact numbered entry in its named tab.
    if entries and standards_portal(snapshot["url"]) and "最近废止" in decode(snapshot["raw"]):
        from lxml import html
        page = html.fromstring(decode(snapshot["raw"]))
        tabs = page.xpath('//ul[@id="ul_1_2"]/li')
        panels = page.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," 1_2_div ")]')
        if len(tabs) == len(panels):
            for tab, panel in zip(tabs, panels):
                label = tab.text_content().strip()
                for node in panel.xpath('.//a[@href]'):
                    href = node.get("href")
                    url = urljoin(snapshot["url"], "/" + href if href.startswith("gb/") else href)
                    if url in entries and entries[url]["number"]:
                        entries[url]["event"] = label
                        if label == "最近废止":
                            entries[url]["validity_status"] = "repealed"
    for item in entries.values():
        item["industry_tags"] = interpretation(item["name"])["industry_tags"]
    return list(entries.values())


def mem_standard_pdf(snapshot, fetcher):
    parser = Links()
    parser.feed(decode(snapshot["raw"]))
    for href, _ in parser.links:
        url = urljoin(snapshot["url"], href)
        if url.startswith(MEM_STANDARDS) and urlsplit(url).path.lower().endswith('.pdf'):
            pdf = fetcher(url)
            if is_pdf(pdf):
                return pdf
    raise ValueError('标准发布页面未取得可解析的官方 PDF 正文')


# The permitted detail paths and article containers are specific to each site.
FUJIAN_RULES = "https://yjt.fujian.gov.cn/zwgk/zcfg/flfggz/"
GUANGZHOU_RULES = "https://yjglj.gz.gov.cn/zwgk/zcwj/flfg/"
SHENZHEN_RULES = "https://yjgl.sz.gov.cn/zwgk/xxgkml/zcfgjjd/zcfg/"
REGIONAL_RULES = {
    FUJIAN_RULES: (r"\d{6}/t\d{8}_\d+\.htm", "article_content"),
    GUANGZHOU_RULES: (r"content/post_\d+\.html", "article_con"),
    SHENZHEN_RULES: (r"content/post_\d+\.html", "view_box"),
}


def regional_link(directory, href):
    url = urljoin(directory, href)
    if directory not in REGIONAL_RULES:
        return url
    # The Guangzhou index uses absolute http links but serves the same articles
    # over HTTPS. Never fetch over HTTP or rewrite links from unrelated domains.
    if directory == GUANGZHOU_RULES and url.startswith(directory.replace("https:", "http:")):
        url = "https:" + url[len("http:"):]
    if url.startswith(directory) and re.fullmatch(REGIONAL_RULES[directory][0], url[len(directory):]):
        return url
    return ""


def regional_text(source, container):
    from lxml import html

    page = html.fromstring(source)
    roots = page.xpath(
        '//div[contains(concat(" ",normalize-space(@class)," "),concat(" ",$container," "))]',
        container=container,
    )
    if len(roots) != 1:
        raise ValueError("地方政策正文区未能唯一定位，已跳过该页面")
    root = roots[0]
    for node in root.xpath(".//script|.//style|.//noscript"):
        node.drop_tree()
    # Keep headings, paragraphs, unwrapped text and table cell text in DOM order.
    for node in root.xpath(".//br|.//p|.//div|.//li|.//tr|.//h1|.//h2|.//h3|.//h4"):
        node.tail = "\n" + (node.tail or "")
    for node in root.xpath(".//td|.//th"):
        node.tail = "\t" + (node.tail or "")
    return "\n".join(line.strip() for line in root.text_content().splitlines() if line.strip())


def listing_candidates(first, round_no):
    links = Links()
    links.feed(decode(first["raw"]))
    directory = first["url"].rstrip('/') + '/'
    items = {}
    for href, label in links.links:
        url = regional_link(first["url"], href)
        if not url or not label:
            continue
        try:
            parsed = official_url(url)
        except ValueError:
            continue
        if parsed.path.endswith(("/", "/index.html")) or "解读" in label or href.startswith("#"):
            continue
        if directory == MEM_STANDARDS:
            if not mem_standard_page(url):
                continue
        elif directory not in REGIONAL_RULES and not any(
            word in label for word in ("法", "规", "条例", "标准", "废止", "修订", "安全", "目录")
        ):
            continue
        if directory == "https://yjj.yantai.gov.cn/" and "/col41225/art/" not in url:
            continue
        if directory.startswith("https://yjgl.gd.gov.cn/gk/flfgbz/") and "/flfgbz/content/" not in url:
            continue
        if directory.startswith("https://www.mem.gov.cn/") and not (
                url.startswith(directory) and re.search(r"/t\d{8}_\d+\.shtml$", parsed.path)):
            # Do not treat JS-only NPC viewer shells or navigation links as rule text.
            continue
        if not standards_portal(url):
            items.setdefault(url, re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d$", "", label).strip())
    entries = list(items.items())
    limit = 5 if directory == MEM_STANDARDS else 20
    if len(entries) <= limit:
        return entries
    # Recheck the newest release every day and rotate through the rest of this listing page.
    tail = entries[1:]
    offset = (round_no * (limit - 1)) % len(tail)
    return entries[:1] + (tail[offset:] + tail[:offset])[:limit-1]


def publication_payload(snapshot, title, fetcher):
    """Resolve an intermediary ministry page to its own identified full text."""
    if mem_standard_page(snapshot["url"]):
        return source_title(snapshot, title), mem_standard_pdf(snapshot, fetcher)
    if snapshot["url"].startswith(MEM_RULES) and "html" in snapshot["content_type"]:
        from lxml import html
        page = html.fromstring(decode(snapshot["raw"]))
        editor = page.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," TRS_Editor ")]')
        if len(editor) == 1:
            title = source_title(snapshot, title)
            intro = editor[0].text_content().strip()
            if not re.search(r"第\s*一\s*条", intro) and "附件" in intro and len(intro) < 600:
                for node in page.xpath('//a[@href][normalize-space(.)="下载文字版"]'):
                    url = urljoin(snapshot["url"], node.get("href"))
                    if url.startswith(MEM_RULES) and urlsplit(url).path.lower().endswith(".pdf"):
                        pdf = fetcher(url)
                        if is_pdf(pdf):
                            return title, {**pdf, "intro": intro, "intro_url": snapshot["url"]}
    if snapshot["url"].startswith(MEM_LAWS):
        title = source_title(snapshot, title)
        links = Links()
        links.feed(decode(snapshot["raw"]))
        for href, label in links.links:
            if (canonical_title(label) == canonical_title(title)
                    and href.startswith("https://www.gov.cn/zhengce/content/")):
                return title, fetcher(href)
    return title, snapshot


def is_pdf(snapshot):
    return snapshot.get("raw", b"").startswith(b"%PDF")


def ministry_text_pdf(snapshot):
    """The ministry's text-only rule PDFs have artificial gaps under layout extraction."""
    import pypdfium2
    from .assets import PDF_LOCK
    from .enterprise_ingest import section_chunks
    blocks = []
    with PDF_LOCK, pypdfium2.PdfDocument(snapshot["raw"]) as doc:
        for n in range(len(doc)):
            page = doc[n]
            try:
                tp = page.get_textpage()
                try:
                    text = tp.get_text_bounded().strip()
                finally:
                    tp.close()
            finally:
                page.close()
            if text:
                blocks.append({"text": text, "locator": f"page[{n+1}]", "kind": "paragraph"})
    text = "\n".join(b["text"] for b in blocks)
    if not re.search(r"第\s*一\s*条", text):
        raise ValueError("应急管理部规章文字版未识别到正文，需核对附件")
    return text, section_chunks({"file": "official.pdf", "sha256": snapshot["sha256"],
                                "blocks": blocks}, pdf=True)


def provincial_document(snapshot):
    # This edition has a text layer, a full-width order number and pagination in the title.
    if snapshot["url"] != SHANDONG_PDF or not is_pdf(snapshot):
        raise ValueError("山东备用来源未返回指定的政府令 PDF")
    text, chunks = ministry_text_pdf(snapshot)
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    if ("第341号" not in compact[:160] or "山东省生产安全事故应急办法" not in compact[:160]
            or "第三十七条本办法自2021年4月1日起施行" not in compact):
        raise ValueError("山东省政府令标题、令号或末条与订阅版本不符，待人工核验")
    return text, chunks


def extract_document(snapshot):
    if snapshot.get("url") == SHANDONG_PDF:
        return provincial_document(snapshot)
    if is_pdf(snapshot):
        if snapshot.get("intro_url"):
            return ministry_text_pdf(snapshot)
        from .enterprise_ingest import parse
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="safety-public-") as tmp:
            p = Path(tmp) / "official.pdf"
            p.write_bytes(snapshot["raw"])
            chunks = parse(p)
        return "\n".join(c["text"] for c in chunks), chunks
    source = decode(snapshot["raw"])
    if "text/plain" in snapshot["content_type"]:
        text = source
    elif snapshot["url"].startswith(tuple(REGIONAL_RULES)):
        directory = next(d for d in REGIONAL_RULES if snapshot["url"].startswith(d))
        if not regional_link(directory, snapshot["url"]):
            raise ValueError("该地址不是地方政策正文页")
        text = regional_text(source, REGIONAL_RULES[directory][1])
    elif snapshot["url"].startswith("https://www.gov.cn/zhengce/content/"):
        # The generic readability fallback often chooses the accessibility/login navigation.
        from lxml import html
        page = html.fromstring(source)
        roots = page.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " trs_editor_view ")]')
        if len(roots) != 1:
            raise ValueError("中国政府网正文区未能唯一定位，未采集页面导航")
        text = "\n".join(node.text_content().strip() for node in roots[0].xpath(".//p|.//tr[not(.//p)]")
                         if node.text_content().strip())
    else:
        import trafilatura

        text = trafilatura.extract(
            source, include_tables=True, include_comments=False, favor_recall=True
        ) or ""
    if snapshot["url"].startswith((MEM_LAWS, MEM_RULES, "https://www.gov.cn/zhengce/content/")):
        if not re.search(r"第\s*(?:一|1)\s*条", text):
            raise ValueError("未发现法规条文，已排除目录、转发入口或导航页面")
    return text, [
        {"text": line, "locator": f"paragraph[{i + 1}]"}
        for i, line in enumerate(text.splitlines()) if line.strip()
    ]


def publication_status(text):
    # Only document metadata is authoritative. Quoted repeal notices and other
    # statutes in the body must not change the status of this publication.
    pattern = re.compile(
        r"(?:^|[\n\r\t |｜；;])(?:效力状态|有效性|时效性|标准状态|效力级别状态|文件状态|有效状态)"
        r"(?:\s*[:：]\s*|\s+)(现行有效|现行|有效|已废止|废止|已失效|失效|已修订|已被替代|被替代|尚未实施|即将实施)"
        r"(?=$|[\s。；;，,|｜])")
    statuses = {"现行有效": "current", "现行": "current", "有效": "current",
                "已废止": "repealed", "废止": "repealed", "已失效": "repealed",
                "失效": "repealed", "已修订": "revised", "已被替代": "superseded",
                "被替代": "superseded", "尚未实施": "upcoming", "即将实施": "upcoming"}
    matches = list(pattern.finditer(text[:2400]))
    found = {statuses[m[1]] for m in matches}
    return {"validity_status": found.pop() if len(found) == 1 else "unknown",
            "validity_evidence": " / ".join(dict.fromkeys(m[0].strip() for m in matches))[:320]}


def publication_dates(analysis, *sources):
    """Use labelled date fields, never dates mentioned in citations or old notices."""
    for key, labels in (("effective_date", "实施日期|施行日期|生效日期"),
                        ("effective_to", "有效截止日期|有效期至|有效期截止日")):
        pattern = re.compile(r"(?:^|[\n\r\t |｜；;])(?:" + labels + r")\s*[:：]?\s*"
                             r"(\d{4})[-年./](\d{1,2})[-月./](\d{1,2})日?(?=$|[\s。；;，,|｜])")
        values = set()
        for source in sources:
            matches = list(pattern.finditer(source[:2400]))
            if key == "effective_date":
                # A promulgation line before the first article can state the start date
                # without a labelled field. Ignore other regulations quoted in articles.
                intro = re.split(r"第[一1]条", source[:600], maxsplit=1)[0]
                matches.extend(re.finditer(
                    r"(?:公布|发布|颁布)[，,。 \t]*自\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*起(?:施\s*行|实\s*施)", intro))
            for match in matches:
                try:
                    values.add(date(*map(int, match.groups())).isoformat())
                except ValueError:
                    values.add(None)
        if not values:
            continue
        if len(values) == 1 and None not in values:
            analysis[key] = values.pop()
        else:
            analysis.pop(key, None)
            if analysis["validity_status"] not in {"repealed", "superseded", "revised"}:
                analysis["validity_status"] = "unknown"
            analysis["validity_evidence"] += " 日期冲突或无效，请核验原件。"


def official_interpretation(snapshot, text, chunks):
    analysis = interpretation(text, chunks)
    header = ""
    if "html" in snapshot["content_type"]:
        # Article extraction can discard the publisher's status table.
        from lxml import html
        page = html.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", decode(snapshot["raw"])))
        for node in page.xpath("//script|//style|//noscript|//nav|//footer"):
            node.drop_tree()
        header = "\n".join(t.strip() for t in page.itertext() if t.strip())[:2400]
        status = publication_status(header)
        if status["validity_evidence"]:
            if (analysis["validity_evidence"] and status["validity_status"] != analysis["validity_status"]):
                status["validity_status"] = "unknown"
                status["validity_evidence"] += " / " + analysis["validity_evidence"]
            analysis.update(status)
    publication_dates(analysis, header, text, snapshot.get("intro", ""))
    if is_pdf(snapshot):
        # Publication / implementation date pairs appear on the standards cover.
        # Full-width numerals and a legacy embedded-font dash occur in official AQ PDFs.
        cover = unicodedata.normalize("NFKC", text[:1000]).replace("\ue011", "-")
        stamp = r"(\d{4})[-—－](\d\d)[-—－](\d\d)"
        match = re.search(stamp + r"\s*发布\s*" + stamp + r"\s*实施", cover)
        if match:
            try:
                publication = date(*map(int, match.groups()[:3]))
                implementation = date(*map(int, match.groups()[3:]))
                if implementation >= publication and not analysis.get("effective_date"):
                    analysis["effective_date"] = implementation.isoformat()
                    analysis["publication_date"] = publication.isoformat()
            except ValueError:
                pass
    return analysis


def interpretation(text, chunks=None):
    from .regulation_guide import interpret_guide
    return {**interpret_guide(text, chunks), **publication_status(text)}


def install_regulations(store):
    with store.connect() as c:
        c.executescript("""
CREATE TABLE IF NOT EXISTS feeds(id TEXT PRIMARY KEY,name TEXT NOT NULL,url TEXT NOT NULL,kind TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,last_checked REAL NOT NULL DEFAULT 0,next_check REAL NOT NULL DEFAULT 0,error TEXT NOT NULL DEFAULT '',lease_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,feed_id TEXT NOT NULL,url TEXT NOT NULL,sha256 TEXT NOT NULL,at REAL NOT NULL,body BLOB NOT NULL,document_id TEXT NOT NULL DEFAULT '',changed INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS regulation_identity(issuer TEXT NOT NULL,identity TEXT NOT NULL,document_id TEXT NOT NULL,version_rank TEXT NOT NULL DEFAULT '',PRIMARY KEY(issuer,identity));
CREATE INDEX IF NOT EXISTS snapshot_url ON snapshots(url,at);
CREATE INDEX IF NOT EXISTS catalog_repeal_events ON audit(id DESC, target) WHERE action='official_repeal';
""")
        # Opt in per deployment. Admin edits, disabled feeds and existing subscriptions survive restarts.
        if os.getenv("ANSHE_OFFICIAL_DAILY") == "1":
            start = time.time() + (90 if store.realm == "internal" else 0)
            feeds = {item["url"]: item for item in RECOMMENDED_FEEDS}
            for offset, url in enumerate(DEFAULT_DAILY_SOURCES):
                item = feeds[url]
                fid = hashlib.sha256(f"daily:{store.realm}:{url}".encode()).hexdigest()[:32]
                c.execute("""INSERT OR IGNORE INTO feeds(id,name,url,kind,next_check)
                             SELECT ?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM feeds WHERE url=?)""",
                          (fid, item["name"], url, item["kind"], start + 180 * offset, url))


class RegulationsMixin:
    def feeds(self, u):
        self.admin(u)
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM feeds ORDER BY name")]

    def save_feed(self, u, name, url, kind="document", enabled=True, feed_id=None):
        self.admin(u)
        official_url(url)
        if standards_portal(url):
            kind = 'standard_catalog'
        if (kind not in {"document", "listing", "standard_catalog"}
                or (kind == 'standard_catalog' and not standards_portal(url))
                or not 1 <= len(name) <= 120):
            raise ValueError("订阅源参数无效")
        fid = feed_id or secrets.token_hex(16)
        with self.connect() as c:
            c.execute(
                "INSERT INTO feeds(id,name,url,kind,enabled) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,url=excluded.url,kind=excluded.kind,enabled=excluded.enabled,next_check=0",
                (fid, name, url, kind, int(enabled)),
            )
        self.audit(u["id"], "feed_save", fid)
        return {"id": fid}

    def _link_emergency_plans(self, u, did, matches):
        from .regulation_guide import match_emergency_plan

        # Matches depend on the requesting account. Never store these links or
        # snippets back in the public regulation's metadata.
        for match in matches:
            match["documents"] = []
        if not matches:
            return
        # A scan may have a generic file name. Its category can identify the
        # document type, but can never supply the scenario or grant access.
        with self.connect() as c:
            categorized = {row[0] for row in c.execute("""
                WITH RECURSIVE plans(id) AS (
                    SELECT id FROM categories WHERE name LIKE '%预案%'
                        OR name LIKE '%现场处置方案%' OR name LIKE '%应急处置方案%'
                    UNION
                    SELECT c.id FROM categories c JOIN plans p ON c.parent_id = p.id
                )
                SELECT document_id FROM document_details WHERE category_id IN (SELECT id FROM plans)
            """)}
        for plan in self.catalog(u):
            if plan["id"] == did or plan["status"] != "approved":
                continue
            if plan["id"] not in categorized and not re.search("预案|现场处置方案|应急处置方案", plan["name"]):
                continue
            try:
                readable = self.can_read_text(u, plan)
                chunks = self.revision(u, plan["id"], plan["current_revision"]) if readable else ()
                links = [match_emergency_plan(m, plan, chunks) for m in matches]
                if not any(links):
                    continue
                # The current revision or grant can change while matching.
                current = self.document(plan["id"])
                if (current["status"] != "approved" or current["current_revision"] != plan["current_revision"]
                        or self.mode(u, current) not in {"preview", "download"}):
                    continue
                allow_body = readable and self.can_read_text(u, current)
            except Forbidden:
                continue
            for match, link in zip(matches, links):
                if link and (link["match_type"] == "title" or allow_body):
                    match["documents"].append(link)
        for match in matches:
            match["documents"].sort(key=lambda d: (d["match_type"] != "body", d["keyword"] != match["basis"]))
            del match["documents"][5:]

    def reading_guide(self, u, did):
        doc = self.document(did)
        if doc["classification"] != "public_regulation" or self.mode(u, doc) not in {"preview", "download"}:
            raise Forbidden("没有法规预览权限")
        meta = self.document_metadata(u, did, doc["current_revision"])
        full = self.can_read_text(u, doc)
        from .regulation_guide import GUIDE_VERSION, interpret_guide
        if full and meta.get("guide_version") != GUIDE_VERSION:
            chunks = self.revision(u, did, doc["current_revision"])
            meta.update(interpret_guide("\n".join(c["text"] for c in chunks), chunks))
        guide = {"revision": doc["current_revision"], "status": self.regulation_status(meta),
                 "industry": meta.get("industry_tags", []), "text_access": full,
                 "fetched_at": meta.get("fetched_at"),
                 "effective_date": meta.get("effective_date") or meta.get("effective_from"),
                 "effective_to": meta.get("effective_to"),
                 "counts": {key: len(meta.get(key) or []) for key in
                            ("mandatory_clauses", "risk_prompts", "emergency_matches")}}
        if full:
            for key in ("applicability", "scope_clauses", "validity_evidence", "source_url",
                        "mandatory_clauses", "risk_prompts", "emergency_matches", "compliance_checks", "scenarios"):
                guide[key] = meta.get(key)
            if guide["emergency_matches"]:
                self._link_emergency_plans(u, did, guide["emergency_matches"])
            if u["role"] == "superadmin":
                guide["snapshot_id"] = meta.get("snapshot_id")
                guide["status_snapshot_id"] = meta.get("status_snapshot_id")
        self.audit(u["id"], "reading_guide", did)
        return guide

    def regulation_updates(self, u):
        self.admin(u)
        with self.connect() as c:
            records = c.execute("""
                SELECT s.id,s.url,s.at,s.document_id,f.name AS feed,d.name,d.current_revision,
                       x.deleted FROM snapshots s JOIN feeds f ON f.id=s.feed_id
                       LEFT JOIN documents d ON d.id=s.document_id
                       LEFT JOIN document_details x ON x.document_id=s.document_id
                WHERE s.changed=1 ORDER BY s.at DESC LIMIT 100
            """).fetchall()
            by_document = {}

            def revisions(did):
                # Restoring a prior edition reuses its snapshot. Keep the first revision
                # for each evidence link rather than the current document revision.
                if did not in by_document:
                    changes = by_document[did] = {}
                    for r in c.execute("""SELECT revision,body FROM document_metadata
                                        WHERE document_id=? ORDER BY revision""", (did,)):
                        aad = f"{self.realm}:metadata:{did}:{r['revision']}"
                        meta = json.loads(self.open(r["body"], aad))
                        sid = meta.get("status_snapshot_id") or meta.get("snapshot_id")
                        if sid:
                            changes.setdefault(sid, {
                                "revision": r["revision"], "validity": self.regulation_status(meta)})
                return by_document[did]

            # One catalogue snapshot can withdraw several editions, including a late
            # import matched on an unchanged poll. Keep the catalogue itself separate
            # from the affected documents. Existing installations already log their IDs.
            result = []
            affected = c.execute("""
                SELECT DISTINCT d.id AS document_id,d.name,d.current_revision,x.deleted
                FROM audit a JOIN documents d ON d.id=a.target
                LEFT JOIN document_details x ON x.document_id=d.id
                WHERE a.action='official_repeal' AND d.classification='public_regulation'
                      AND COALESCE(x.deleted,0)=0
                ORDER BY a.id DESC LIMIT 100
            """).fetchall()
            for doc in affected:
                for sid, change in revisions(doc["document_id"]).items():
                    if change["validity"] != "repealed":
                        continue
                    catalog = c.execute("""
                        SELECT s.id,s.url,s.at,f.name AS feed FROM snapshots s
                        JOIN feeds f ON f.id=s.feed_id WHERE s.id=? AND s.document_id=''
                    """, (sid,)).fetchone()
                    if catalog:
                        result.append({**catalog, **doc, **change})

            for row in records:
                item = dict(row)
                if row["document_id"] and not row["deleted"]:
                    item.update(revisions(row["document_id"]).get(row["id"], {}))
                result.append(item)
            result = sorted(result, key=lambda r: r["at"], reverse=True)[:100]
        self.audit(u["id"], "view_regulation_updates", str(len(result)))
        return result

    def snapshots(self, u, feed_id):
        self.admin(u)
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT id,feed_id,url,sha256,at,document_id,changed FROM snapshots WHERE feed_id=? ORDER BY at DESC LIMIT 200",
                    (feed_id,),
                )
            ]

    def snapshot_body(self, row):
        body = json.loads(self.open(row["body"], self.realm + ":snapshot:" + row["id"]))
        origin = body.get("original_snapshot_id")
        if not origin:
            return body
        with self.connect() as c:
            raw = c.execute("SELECT body FROM snapshots WHERE id=? AND url=? AND sha256=? AND document_id=?",
                            (origin, row["url"], row["sha256"], row["document_id"])).fetchone()
        if not raw:
            raise ValueError("历史快照原件缺失，请检查资料库备份")
        return {**json.loads(self.open(raw[0], self.realm + ":snapshot:" + origin)), **body}

    def snapshot(self, u, sid):
        self.admin(u)
        with self.connect() as c:
            r = c.execute("SELECT * FROM snapshots WHERE id=?", (sid,)).fetchone()
        if not r:
            raise ValueError("快照不存在")
        body = self.snapshot_body(r)
        self.audit(u["id"], "snapshot_read", sid)
        # Safe text snapshot; no active upstream HTML/scripts loaded in the browser.
        return {k: r[k] for k in ("id", "url", "at", "sha256", "document_id")} | {
            "text": body["text"],
            "interpretation": body["interpretation"],
            "catalog_entries": body.get("catalog_entries", []),
            "catalog_added": body.get("catalog_added", []),
            "catalog_removed": body.get("catalog_removed", []),
        }

    def save_standard_catalog_snapshot(self, feed_id, snapshot):
        entries = standard_catalog_links(snapshot)
        if not entries:
            raise ValueError('官方标准目录未识别到编号或备案公告，请从官方页面核对')
        sid = secrets.token_hex(16)
        body = {
            'text': '',
            'raw_base64': base64.b64encode(snapshot['raw']).decode(),
            'catalog_entries': entries,
            'interpretation': {'kind': 'standard_catalog'},
        }
        with self.connect() as c:
            previous = c.execute(
                "SELECT id,body FROM snapshots WHERE feed_id=? AND url=? ORDER BY at DESC LIMIT 1",
                (feed_id, snapshot['url']),
            ).fetchone()
            old_entries = (json.loads(self.open(previous['body'], self.realm + ':snapshot:' + previous['id']))
                           .get('catalog_entries', []) if previous else [])
            body["catalog_added"] = [e for e in entries if e not in old_entries]
            body["catalog_removed"] = [e for e in old_entries if e not in entries]
            c.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?)",
                (sid, feed_id, snapshot['url'], snapshot['sha256'], snapshot['at'],
                 self.seal(json.dumps(body, ensure_ascii=False).encode(), self.realm + ':snapshot:' + sid),
                 '', int(entries != old_entries)),
            )
        return len(entries)

    def mark_catalog_repeals(self, u, feed_id):
        """Only link explicit GB designations including edition. Never infer from disappearance."""
        latest = self.snapshots(u, feed_id)[0]
        snapshot = self.snapshot(u, latest["id"])
        def normalize(number):
            return re.sub(r"\s+", "", re.sub(r"[—–－]", "-", number.upper()))
        revoked = {normalize(e["number"]): e for e in snapshot["catalog_entries"]
                   if e.get("validity_status") == "repealed" and e.get("number")}
        if not revoked:
            return []
        updated = []
        with self.lock:
            for d in self.catalog(u):
                if d["classification"] != "public_regulation":
                    continue
                did = d["id"]
                meta = self.document_metadata(u, did)
                code = normalize(str(meta.get("version") or ""))
                if code not in revoked or meta.get("validity_status") == "repealed":
                    continue
                entry = revoked[code]
                meta.update(validity_status="repealed", validity_evidence="国家标准平台 · " + entry["event"] + " · " + entry["number"],
                            status_snapshot_id=latest["id"], status_source_url=entry["url"])
                self.ingest(u, d["name"], self.revision(u, did, download=True), self.revision(u, did),
                            d["department"], d["classification"], did, meta)
                self.audit(u["id"], "official_repeal", did)
                updated.append(did)
        return updated

    def poll_feed(self, u, feed_id, fetcher=fetch_official, checkpoint=None):
        self.admin(u)
        with self.lock, self.connect() as c:
            feed = c.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
            if not feed or not feed["enabled"]:
                raise ValueError("订阅源不存在或已停用")
            if feed["lease_until"] > time.time():
                raise ValueError("此来源正在检查中")
            c.execute(
                "UPDATE feeds SET lease_until=? WHERE id=?",
                (time.time() + 1800, feed_id),
            )
        added = []
        changed = []
        catalog_entries = 0
        failures = []
        processed = 0
        try:
            if checkpoint:
                checkpoint()
            try:
                first = fetcher(feed["url"])
            except TimeoutError:
                if feed["url"] != SHANDONG_RULE or feed["kind"] != "document":
                    raise
                # A timeout must never downgrade an already collected primary version.
                with self.connect() as c:
                    if c.execute("SELECT 1 FROM snapshots WHERE feed_id=? AND url!=? LIMIT 1",
                                 (feed_id, SHANDONG_PDF)).fetchone():
                        raise
                first = fetcher(SHANDONG_PDF)
                if first["url"] != SHANDONG_PDF or not is_pdf(first):
                    raise ValueError("备用源未返回省政府令原件")
                self.audit(u["id"], "feed_fallback", feed_id)
            candidates = [(feed["name"], first)]
            if feed["kind"] == "standard_catalog" or standards_portal(first["url"]):
                catalog_entries = self.save_standard_catalog_snapshot(feed_id, first)
                changed.extend(self.mark_catalog_repeals(u, feed_id))
                candidates = []
            elif feed["kind"] == "listing":
                with self.connect() as c:
                    checks = c.execute("SELECT COUNT(*) FROM audit WHERE action='feed_check' AND target=?",
                                       (feed_id,)).fetchone()[0]
                links = listing_candidates(first, checks)
                if not links:
                    raise ValueError("目录中未识别到可下载的官方正文")

                def stream_candidates():
                    for url, label in links:
                        if checkpoint:
                            checkpoint()
                        try:
                            snapshot = fetcher(url)
                            if not standards_portal(snapshot["url"]):
                                yield label, snapshot
                        except (ValueError, OSError, http.client.HTTPException) as exc:
                            failures.append(f"{label[:48]} · {exc}")

                candidates = stream_candidates()
            for title, snapshot in candidates:
                if checkpoint:
                    checkpoint()
                try:
                    title, snapshot = publication_payload(snapshot, title, fetcher)
                    with self.connect() as c:
                        old = c.execute(
                            "SELECT * FROM snapshots WHERE url=? ORDER BY at DESC LIMIT 1",
                            (snapshot["url"],),
                        ).fetchone()
                    # Do not repeatedly OCR the same PDF or save another copy of its megabytes.
                    if (old and old["document_id"] and old["sha256"] == snapshot["sha256"]
                            and is_pdf(snapshot)):
                        prior = self.snapshot_body(old)
                        if (prior.get("parser_version") == SNAPSHOT_PARSER
                                and prior.get("intro") == snapshot.get("intro")):
                            sid = secrets.token_hex(16)
                            pointer = {"original_snapshot_id": prior.get("original_snapshot_id", old["id"])}
                            with self.connect() as c:
                                c.execute(
                                    "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,0)",
                                    (sid, feed_id, snapshot["url"], snapshot["sha256"], snapshot["at"],
                                     self.seal(json.dumps(pointer).encode(), self.realm + ":snapshot:" + sid),
                                     old["document_id"]),
                                )
                            processed += 1
                            continue
                    text, chunks = extract_document(snapshot)
                except (ValueError, OSError, RuntimeError, http.client.HTTPException) as exc:
                    if feed["kind"] != "listing":
                        raise
                    failures.append(f"{title[:48]} · {exc}")
                    continue
                pdf = is_pdf(snapshot)
                if len(text.strip()) < 30:
                    if feed["kind"] == "document":
                        raise ValueError(
                            "官方页面未提取到正文，请改用全文或PDF附件地址"
                        )
                    failures.append(f"{title[:48]} · 无可提取正文")
                    continue
                sid = secrets.token_hex(16)
                analysis = official_interpretation(snapshot, text, chunks)
                title = source_title(snapshot, title)
                identity = canonical_title(title)
                issuer = urlsplit(snapshot["url"]).hostname
                if feed["url"] == SHANDONG_RULE and snapshot["url"] == SHANDONG_PDF:
                    # Keep a single history when the HTML source returns. The source URL
                    # and snapshot below always describe the bytes actually retrieved.
                    issuer = urlsplit(SHANDONG_RULE).hostname
                    title = identity = "山东省生产安全事故应急办法"
                rank = analysis.get("publication_date") or version_rank(snapshot.get("intro") or text)
                edition = EDITION.match(title)
                with self.connect() as c:
                    known = c.execute(
                        "SELECT * FROM regulation_identity WHERE issuer=? AND identity=?",
                        (issuer, identity),
                    ).fetchone()
                did = (
                    old["document_id"]
                    if old and old["document_id"]
                    else known["document_id"]
                    if known
                    else ""
                )
                is_changed = not old or old["sha256"] != snapshot["sha256"]
                if old:
                    previous = self.snapshot_body(old)
                    if previous["text"] == text and (not pdf or old["sha256"] == snapshot["sha256"]):
                        is_changed = previous.get("intro") != snapshot.get("intro") or any(
                                         previous["interpretation"].get(k) != analysis.get(k)
                                         for k in ("validity_status", "validity_evidence", "effective_date", "effective_to"))
                if (
                    known
                    and rank
                    and known["version_rank"]
                    and rank < known["version_rank"]
                ):
                    is_changed = False

                if is_changed:
                    original = snapshot["raw"] if pdf else text.encode()
                    extension = ".pdf" if pdf else ".txt"
                    result = self.ingest(
                        u,
                        re.sub(r"[/\\\x00-\x1f]", "_", title)[:160] + extension,
                        original,
                        chunks,
                        classification="public_regulation",
                        did=did or None,
                        metadata={
                            "source_attestation": self.public_attestation(
                                original, snapshot["url"]
                            ),
                            "source_url": snapshot["url"],
                            "fetched_at": snapshot["at"],
                            "snapshot_id": sid,
                            "source_sha256": snapshot["sha256"],
                            "regulation_title": title,
                            "version": edition.group() if edition else rank,
                            "version_rank": rank,
                            **analysis,
                        },
                    )
                    did = result["id"]
                    (changed if old or known else added).append(did)
                    with self.connect() as c:
                        c.execute(
                            "INSERT OR REPLACE INTO regulation_identity VALUES(?,?,?,?)",
                            (issuer, identity, did, rank),
                        )
                    # Never silently promote new rules to reviewed project compliance evidence.
                processed += 1
                body = {
                    "parser_version": SNAPSHOT_PARSER,
                    "intro": snapshot.get("intro"),
                    "intro_url": snapshot.get("intro_url"),
                    "text": text,
                    "raw_base64": base64.b64encode(snapshot["raw"]).decode(),
                    "interpretation": analysis,
                }
                with self.connect() as c:
                    c.execute(
                        "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?)",
                        (
                            sid,
                            feed_id,
                            snapshot["url"],
                            snapshot["sha256"],
                            snapshot["at"],
                            self.seal(
                                json.dumps(body, ensure_ascii=False).encode(),
                                self.realm + ":snapshot:" + sid,
                            ),
                            did,
                            int(is_changed),
                        ),
                    )
            if not processed and failures:
                raise ValueError(failures[0])
            with self.connect() as c:
                c.execute(
                    "UPDATE feeds SET last_checked=?,next_check=?,error=?,lease_until=0 WHERE id=?",
                    (time.time(), time.time() + (3600 if failures else 86400),
                     (f"{len(failures)} 项未完成 · " + failures[0])[:300] if failures else "", feed_id),
                )
            self.audit(u["id"], "feed_check", feed_id)
            return {
                "new": added,
                "updated": changed,
                "checked": processed + int(bool(catalog_entries)),
                "failures": failures[:20],
                "catalog_entries": catalog_entries,
                "review_required": bool(added or changed),
            }
        except Exception as e:
            with self.connect() as c:
                c.execute(
                    "UPDATE feeds SET error=?,last_checked=?,next_check=?,lease_until=0 WHERE id=?",
                    (str(e)[:300], time.time(), time.time() + 3600, feed_id),
                )
            raise


def source_title(snapshot, fallback):
    if "html" in snapshot["content_type"]:
        import trafilatura
        from lxml import html

        source = decode(snapshot["raw"])
        page = html.fromstring(source)
        title = page.xpath('string(//meta[@name="ArticleTitle"]/@content)').strip()
        if title:
            return title[:250]
        if snapshot["url"] == SHANDONG_RULE:
            title = page.xpath('string(//div[@class="wz_title"])').strip()
            if title:
                return title.split(" 山东省人民政府令")[0]
        if snapshot["url"].startswith("https://www.gov.cn/zhengce/content/"):
            title = page.xpath("string(//title)").split("_")[0].strip()
            if title:
                return title[:250]
        meta = trafilatura.extract_metadata(source)
        if meta and meta.title:
            return re.split(r"--|__|_中华人民共和国| - 中华人民共和国", meta.title)[
                0
            ].strip()
    return fallback


def canonical_title(title):
    title = re.sub(r"^中华人民共和国.*?令[（(]第[^）)]+[）)]", "", title)
    title = re.sub(r"[（(](?:官方全文|官方|\d{4}年?版?|修订版?|试行)[）)]", "", title)
    return re.sub(r"\s+", "", title).strip("《》 ·")


def version_rank(text):
    head = text[:700]
    dates = re.findall(
        r"(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日[^。\n]{0,90}?(?:修订|修正|公布|发布|施行)",
        head,
    )
    if not dates:
        dates = re.findall(
            r"(?:发布日期|发文日期|实施日期|施行日期)\s*[:：]?\s*(20\d{2})[-年.](\d{1,2})[-月.](\d{1,2})",
            head,
        )
    if not dates:
        dates = re.findall(r"(20\d{2})[-－—](\d{1,2})[-－—](\d{1,2})\s*发布", head)
    return max(
        (
            f"{int(y):04}-{int(m):02}-{int(d):02}"
            for y, m, d in dates
            if 1 <= int(m) <= 12 and 1 <= int(d) <= 31
        ),
        default="",
    )


RECOMMENDED_FEEDS = [
    {"name": "应急管理部 · 行政法规", "url": MEM_LAWS, "kind": "listing"},
    {"name": "应急管理部 · 中华人民共和国安全生产法", "url": "https://www.mem.gov.cn/fw/flfgbz/fg/202107/t20210716_416558.shtml", "kind": "document"},
    {"name": "广东省应急管理厅 · 政策法规", "url": "https://yjgl.gd.gov.cn/gk/flfgbz/index.html", "kind": "listing"},
    {"name": "福建省应急管理厅 · 法律法规规章", "url": FUJIAN_RULES, "kind": "listing"},
    {"name": "广州市应急管理局 · 法律法规", "url": GUANGZHOU_RULES, "kind": "listing"},
    {"name": "深圳市应急管理局 · 政策法规", "url": SHENZHEN_RULES, "kind": "listing"},
    {"name": "烟台市应急管理局 · 政策文件", "url": "https://yjj.yantai.gov.cn/", "kind": "listing"},
    {"name": "设备安全标准 · 电镀生产装备安全技术条件", "url": EQUIPMENT_STANDARD, "kind": "document"},
    {
        "name": "全国标准信息公共服务平台 · 国家标准",
        "url": "https://std.samr.gov.cn/gb/",
        "kind": "standard_catalog",
    },
    {
        "name": "全国标准信息公共服务平台 · 行业标准",
        "url": "https://std.samr.gov.cn/hb/",
        "kind": "standard_catalog",
    },
    {
        "name": "AQ 3066—2025 危险化学品建设项目安全设施设计专篇编制导则",
        "url": "https://www.mem.gov.cn/fw/flfgbz/bz/bzwb/202601/W020260115567701443853.pdf",
        "kind": "document",
    },
    {
        "name": "应急管理部 · 标准文本发布目录",
        "url": MEM_STANDARDS,
        "kind": "listing",
    },
    {
        "name": "山东省生产安全事故应急办法",
        "url": SHANDONG_RULE,
        "kind": "document",
    },
    {
        "name": "应急管理部规章发布目录",
        "url": MEM_RULES,
        "kind": "listing",
    },
    {
        "name": "工贸企业重大事故隐患判定标准",
        "url": "https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/202305/t20230523_451578.shtml",
        "kind": "document",
    },
    {
        "name": "工贸企业有限空间作业安全规定",
        "url": "https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/202312/t20231208_471426.shtml",
        "kind": "document",
    },
    {
        "name": "安全评价检测检验机构管理办法",
        "url": "https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/202605/t20260528_605390.shtml",
        "kind": "document",
    },
]


def discover_from_official_directory(query, fetcher=fetch_official):
    """Keep discovery useful when the web search provider is unavailable."""
    from .documents import tokens
    from collections import Counter

    query_words = Counter(tokens(query))
    candidates = {item["url"]: dict(item) for item in RECOMMENDED_FEEDS if item["kind"] == "document"}
    for feed in RECOMMENDED_FEEDS:
        if feed["kind"] != "listing":
            continue
        try:
            snapshot = fetcher(feed["url"])
            parser = Links()
            parser.feed(decode(snapshot["raw"]))
            for href, label in parser.links:
                if len(label) < 8 or not any(word in label for word in ("办法", "条例", "标准", "规定", "规范", "法律")):
                    continue
                url = regional_link(snapshot["url"], href)
                if not url:
                    continue
                try:
                    official_url(url)
                except ValueError:
                    continue
                kind = "standard_catalog" if standards_portal(url) else "document"
                candidates.setdefault(url, {"name": label[:120], "url": url, "kind": kind})
        except (ValueError, OSError, http.client.HTTPException):
            continue

    def relevance(item):
        overlap = Counter(tokens(item["name"])) & query_words
        return sum(len(word) for word in overlap.elements())

    matches = sorted(candidates.values(), key=relevance, reverse=True)
    return [item for item in matches if relevance(item) >= 4][:6]
