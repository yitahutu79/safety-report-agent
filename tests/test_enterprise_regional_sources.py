"""Offline DOM regressions for regional official source listings and article extraction."""
import hashlib

import pytest

from safety_report.enterprise_regulations import (
    FUJIAN_RULES,
    GUANGZHOU_RULES,
    SHENZHEN_RULES,
    RECOMMENDED_FEEDS,
    extract_document,
    listing_candidates,
)
from safety_report.enterprise_store import EnterpriseStore


@pytest.mark.parametrize(("directory", "href", "container"), [
    (FUJIAN_RULES, "./202406/t20240611_6462795.htm", "article_content article_content_01 font_family_cn"),
    (GUANGZHOU_RULES, "http://yjglj.gz.gov.cn/zwgk/zcwj/flfg/content/post_9178621.html", "article_con"),
    (SHENZHEN_RULES, "content/post_13129638.html", "view_box"),
])
def test_regional_feed_uses_https_and_only_the_published_body(tmp_path, directory, href, container):
    feed = next(item for item in RECOMMENDED_FEEDS if item["url"] == directory)
    assert feed["kind"] == "listing"
    listing = f"""
      <a href="{href}">法规正文</a><a href="{href}">重复列出的法规</a>
      <a href="{href}#toc">法规目录</a>
      <a href="http://www.mem.gov.cn/flfg/">站外法规</a>
      <a href="https://www.mem.gov.cn/test.htm">站外安全规定</a>
      <a href="../elsewhere/content/post_111.html">其他栏目规定</a>
      <a href="./index.html">安全文件目录</a>"""
    article = f"""
       <div>顶部导航</div>
       <div class="{container}"><p>法规正文标题</p>
        <script>不应出现脚本内容</script>
        <p>第一条 测试法规正文的段落提取与原始来源定位。</p>
        <p>第二条 测试同页链接去重和详情页边界。</p>
       </div>
       <div>页脚链接</div>"""
    links = listing_candidates({"url": directory, "raw": listing.encode()}, 0)
    assert len(links) == 1
    url, label = links[0]
    assert label == "法规正文"
    assert url.startswith(directory)
    assert url.endswith(href.split("/")[-1])

    def fetch(target):
        assert target in {url, directory}
        raw = (listing if target == directory else article).encode()
        return dict(url=target, raw=raw, content_type="text/html",
                    sha256=hashlib.sha256(raw).hexdigest(), at=1)

    store = EnterpriseStore(tmp_path, "internal", b"r" * 32)
    admin = store.auth(store.bootstrap()["token"])
    fid = store.save_feed(admin, **feed)["id"]
    result = store.poll_feed(admin, fid, fetch)
    assert len(result["new"]) == 1 and not result["failures"]
    snapshot = store.snapshot(admin, store.snapshots(admin, fid)[0]["id"])
    assert snapshot["url"] == url
    assert snapshot["text"].splitlines() == [
        "法规正文标题", "第一条 测试法规正文的段落提取与原始来源定位。", "第二条 测试同页链接去重和详情页边界。"
    ]


def test_regional_article_never_uses_navigation_on_layout_change():
    snapshot = dict(url=SHENZHEN_RULES + "content/post_13129638.html",
                    raw="<div>安全生产导航</div>".encode(), content_type="text/html")
    with pytest.raises(ValueError, match="未能唯一定位"):
        extract_document(snapshot)
