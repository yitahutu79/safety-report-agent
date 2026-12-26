import hashlib

import pytest

from safety_report.enterprise_regulations import MEM_STANDARDS, official_url
from safety_report.enterprise_store import EnterpriseStore


@pytest.mark.parametrize('path,href,label,expected_number', [
    ('gb/', 'gb/search/gbDetailed?id=1', 'GB/T 12345.1-2026 示例标准', 'GB/T 12345.1-2026'),
    ('hb/', 'http://std.sacinfo.org.cn/gnocHb/queryInfo?id=1', '行业标准备案公告', ''),
])
def test_standard_catalog_snapshots_are_separate_from_evidence(tmp_path, path, href, label, expected_number):
    store = EnterpriseStore(tmp_path, 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    url = 'https://std.samr.gov.cn/' + path
    # Legacy/misconfigured document subscriptions on the portal are still catalogue-only.
    feed = store.save_feed(admin, '标准目录测试', url, kind='document')['id']
    clock = 1

    def fetch(requested):
        assert requested == url
        raw = (f'<a href="{href}">{label}</a>'
               '<a href="https://example.test/forged">GB 42-2026 伪造目录</a>'
               '<a href="javascript:alert(1)">GB 42-2026 错误链接</a>'
               f'<!-- snapshot {clock} -->').encode()
        return {'url': url, 'raw': raw, 'content_type': 'text/html',
                'sha256': hashlib.sha256(raw).hexdigest(), 'at': clock}

    assert store.poll_feed(admin, feed, fetcher=fetch)['catalog_entries'] == 1
    clock += 1
    assert store.poll_feed(admin, feed, fetcher=fetch)['new'] == []
    snapshots = store.snapshots(admin, feed)
    assert [row['changed'] for row in snapshots] == [0, 1]
    snapshot = store.snapshot(admin, snapshots[0]['id'])
    assert snapshot['catalog_entries'][0]['number'] == expected_number
    assert snapshot['catalog_entries'][0]['name'] == label
    assert snapshot['catalog_entries'][0]['url'].startswith('https://')
    if expected_number:
        assert snapshot['catalog_entries'][0]['url'] == 'https://std.samr.gov.cn/gb/search/gbDetailed?id=1'
    assert snapshot['document_id'] == ''
    catalog = fetch(url)['raw']
    with pytest.raises(ValueError, match='标准目录'):
        store.ingest(admin, '目录.txt', catalog, [{'text': label}],
                     classification='public_regulation', metadata={
                         'source_url': url, 'source_attestation': store.public_attestation(catalog, url),
                     })
    with store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 0


def test_industry_notice_link_does_not_extend_network_allowlist():
    with pytest.raises(ValueError, match='政府域名'):
        official_url('https://std.sacinfo.org.cn/gnocHb/queryInfo?id=1')


def test_official_pdf_keeps_original_and_page_locator(tmp_path, monkeypatch):
    store = EnterpriseStore(tmp_path, 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    url = 'https://www.mem.gov.cn/fixture.pdf'
    feed = store.save_feed(admin, '测试标准 PDF', url)['id']
    raw = b'%PDF-1.7 technical test fixture'
    monkeypatch.setattr('safety_report.enterprise_ingest.parse', lambda _: [
        {'text': '2025-12-13 发布\n第 5.2 条 试验文字足以用于验证原件与页码保留。', 'locator': 'page[2]'},
    ])
    snapshot = {'url': url, 'raw': raw, 'content_type': 'application/pdf',
                'sha256': hashlib.sha256(raw).hexdigest(), 'at': 1}
    did = store.poll_feed(admin, feed, fetcher=lambda _: snapshot)['new'][0]
    assert store.document(did)['status'] == 'draft'
    assert store.document(did)['name'].endswith('.pdf')
    assert store.revision(admin, did, download=True) == raw
    assert store.revision(admin, did)[0]['locator'] == 'page[2]'
    assert store.document_metadata(admin, did)['version'] == '2025-12-13'


def test_ministry_standard_listing_follows_full_text_attachment(tmp_path, monkeypatch):
    store = EnterpriseStore(tmp_path, 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    detail = '202601/t20260115_123456.shtml'
    pdf = '202601/standard.pdf'
    responses = {
        MEM_STANDARDS: (f'<a href="/xw/announcement">安全生产新闻</a>'
                        f'<a href="./{detail}">AQ 1234—2025 示例</a>').encode(),
        MEM_STANDARDS + detail: b'<a href="./standard.pdf">PDF</a>',
        MEM_STANDARDS + pdf: b'%PDF-1.7 test fixture for Ministry listing',
    }
    monkeypatch.setattr('safety_report.enterprise_ingest.parse', lambda _: [
        {'text': '2025-12-13 发布\n5.2 本句用于测试官方发布页与 PDF 文件的关联。', 'locator': 'page[1]'},
    ])

    def fetch(url):
        raw = responses[url]
        return {'url': url, 'raw': raw, 'content_type': 'application/pdf' if url.endswith('.pdf') else 'text/html',
                'sha256': hashlib.sha256(raw).hexdigest(), 'at': 1}

    feed = store.save_feed(admin, '应急管理部标准文本发布目录', MEM_STANDARDS, kind='listing')['id']
    result = store.poll_feed(admin, feed, fetcher=fetch)
    assert result['checked'] == 1
    document = result['new'][0]
    assert store.document_metadata(admin, document)['source_url'] == MEM_STANDARDS + pdf
    assert store.revision(admin, document, download=True) == responses[MEM_STANDARDS + pdf]


def test_daily_sources_stagger_and_respect_existing_feeds(tmp_path, monkeypatch):
    from safety_report.enterprise_regulations import DEFAULT_DAILY_SOURCES, SHANDONG_RULE, install_regulations
    monkeypatch.delenv("ANSHE_OFFICIAL_DAILY", raising=False)
    store = EnterpriseStore(tmp_path / 'commercial', 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    assert store.feeds(admin) == []
    store.save_feed(admin, '保留已停用的人工订阅', SHANDONG_RULE, enabled=False)
    monkeypatch.setenv("ANSHE_OFFICIAL_DAILY", "1")
    monkeypatch.setattr("safety_report.enterprise_regulations.time.time", lambda: 2000000000)
    install_regulations(store)
    original = store.feeds(admin)
    assert len(original) == len(DEFAULT_DAILY_SOURCES)
    assert next(f for f in original if f['url'] == SHANDONG_RULE)['enabled'] == 0
    earliest = min(f['next_check'] for f in original if f['enabled'])
    assert earliest == 2000000000
    install_regulations(store)
    assert store.feeds(admin) == original
    other = EnterpriseStore(tmp_path / 'internal', 'internal', b'b' * 32)
    other_admin = other.auth(other.bootstrap()['token'])
    feeds = other.feeds(other_admin)
    assert sorted(f['next_check'] for f in feeds) == [
        earliest + 90 + 180 * i for i in range(len(DEFAULT_DAILY_SOURCES))]
    assert {f['id'] for f in feeds}.isdisjoint(f['id'] for f in original)


@pytest.mark.parametrize("label,expected", [("现行", "current"), ("即将实施", "upcoming"), ("废止", "repealed")])
def test_single_edition_samr_detail_does_not_replace_with_linked_editions(label, expected):
    from safety_report.enterprise_regulations import standard_catalog_links
    raw = f'''<div class="page-header"><h4>示例标准</h4>
              <span class="s-status label">国家标准</span><span class="s-status label">{label}</span></div>
              <div>被以下标准替代</div><div><a href="/gb/search/gbDetailed?id=2">GB/T 99-2026</a></div>
              <dl><dt>标准号</dt><dd>GB/T 99-2020</dd></dl>'''.encode()
    url = "https://std.samr.gov.cn/gb/search/gbDetailed?id=1"
    entries = standard_catalog_links(dict(url=url, raw=raw))
    assert len(entries) == 1 and entries[0]['url'] == url
    assert entries[0]['number'] == 'GB/T 99-2020' and entries[0]['validity_status'] == expected
    assert 'GB/T 99-2026' in entries[0]['event']


def test_government_order_resolves_exact_official_link_and_excludes_menus(tmp_path):
    from safety_report.enterprise_regulations import MEM_LAWS, extract_document
    store = EnterpriseStore(tmp_path, 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    feed = store.save_feed(admin, "行政法规", MEM_LAWS, kind="listing")["id"]
    link = "https://www.gov.cn/zhengce/content/202610/content_100000.htm"
    detail = '202610/t20261010_100000.shtml'
    material = {
        MEM_LAWS: f'<a href="./{detail}">某条例<span>2026-10-10 12:12</span></a>',
        MEM_LAWS + detail: f'<a href="https://www.gov.cn/zhengce/content/other.htm">其他文件</a>'
                          f'<a href="{link}">某条例</a>',
        link: '<header>登录个人中心</header><div class="trs_editor_view trs_web">'
              '<p>某条例已经通过，现予公布，自2099年1月1日起施行。</p><p>第一条 为技术测试，禁止采集无关导航。</p></div>',
    }

    def fetch(url):
        raw = material[url].encode()
        return dict(url=url, raw=raw, content_type='text/html', sha256=hashlib.sha256(raw).hexdigest(), at=100)
    result = store.poll_feed(admin, feed, fetch)
    doc = result['new'][0]
    assert store.document_metadata(admin, doc)['source_url'] == link
    assert store.reading_guide(admin, doc)['status'] == 'upcoming'
    assert '登录个人中心' not in store.snapshot(admin, store.snapshots(admin, feed)[0]['id'])['text']
    with pytest.raises(ValueError, match='正文区'):
        extract_document(dict(url=link, raw=b'<html><header>Login</header></html>', content_type='text/html'))


def test_official_rules_resolve_pdf_and_deduplicate_original_and_parse(tmp_path, monkeypatch):
    from safety_report.enterprise_regulations import MEM_RULES
    store = EnterpriseStore(tmp_path, 'internal', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    url = MEM_RULES + '202610/t20261010_100000.shtml'
    feed = store.save_feed(admin, '测试规章', url)['id']
    clock = [1]
    raw = b'%PDF-1.7' + b'x' * 10000
    page = ('<div class="TRS_Editor">应急管理部令第1号公布，自2098年3月1日起施行。附件：测试规章</div>'
            '<a href="./image.pdf">下载图片版</a><a href="./rule.pdf">下载文字版</a>').encode()
    def fetch(target):
        assert target in {url, MEM_RULES + '202610/rule.pdf'}
        data = page if target == url else raw
        return dict(url=target, raw=data, content_type='text/html' if target == url else 'application/pdf',
                    sha256=hashlib.sha256(data).hexdigest(), at=clock[0])
    text = '第一条 用于验证应急管理部规章文字版附件及正文快照的重复抓取和原文定位。'
    calls = []
    def parse(snapshot):
        calls.append(snapshot['url'])
        return text, [{'text': text, 'locator': 'page[2]'}]
    monkeypatch.setattr('safety_report.enterprise_regulations.ministry_text_pdf', parse)
    doc = store.poll_feed(admin, feed, fetch)['new'][0]
    for i in (2, 3):
        clock[0] = i
        assert store.poll_feed(admin, feed, fetch)['updated'] == []
    snapshots = store.snapshots(admin, feed)
    assert len(calls) == 1 and len(snapshots) == 3
    assert [s['changed'] for s in snapshots] == [0, 0, 1]
    assert store.snapshot(admin, snapshots[0]['id'])['text'] == text
    assert store.document_metadata(admin, doc)['effective_date'] == '2098-03-01'
    assert store.revision(admin, doc, download=True) == raw
    with store.connect() as db:
        sizes = [r[0] for r in db.execute("SELECT length(body) FROM snapshots ORDER BY at")]
    assert sizes[0] > 10000 and max(sizes[1:]) < 500


def test_standard_publication_cover_dates_and_rotating_listing():
    from safety_report.enterprise_regulations import official_interpretation, listing_candidates
    text = "２０２６\ue011１１\ue011１０发布   ２０２８\ue011０１\ue011０１实施"
    meta = official_interpretation(dict(raw=b'%PDF', content_type='application/pdf'), text, [])
    assert meta['effective_date'] == '2028-01-01' and meta['publication_date'] == '2026-11-10'
    links = ''.join(f'<a href="./202612/t20261212_{i}.shtml">标准{i}</a>' for i in range(12))
    snapshot = dict(url=MEM_STANDARDS, raw=links.encode())
    batches = [listing_candidates(snapshot, i) for i in range(3)]
    assert all(len(batch) == 5 and batch[0][1] == '标准0' for batch in batches)
    assert len({u for batch in batches for u, _ in batch}) == 12


def test_provincial_timeout_fallback_retains_real_provenance(tmp_path, monkeypatch):
    import safety_report.enterprise_regulations as reg
    store = EnterpriseStore(tmp_path, 'commercial', b'a' * 32)
    admin = store.auth(store.bootstrap()['token'])
    fid = store.save_feed(admin, '山东省生产安全事故应急办法', reg.SHANDONG_RULE)['id']
    text = "第３４１号 山东省生产安全事故应急办法 公布,自２０２１年４月１日起施\n行。第一条 … 第三十七条 本办法自２０２１年４月１日起施行。"
    def fetch(url):
        if url == reg.SHANDONG_RULE:
            raise TimeoutError()
        assert url == reg.SHANDONG_PDF
        raw = b"%PDF-local-test"
        return dict(url=url, raw=raw, sha256=hashlib.sha256(raw).hexdigest(), content_type='application/pdf', at=1)
    monkeypatch.setattr(reg, 'ministry_text_pdf', lambda s: (text, [dict(text=text, locator='page[1]')]))
    doc = store.poll_feed(admin, fid, fetcher=fetch)['new'][0]
    meta = store.document_metadata(admin, doc)
    assert meta['source_url'] == reg.SHANDONG_PDF and meta['effective_date'] == '2021-04-01'
    assert store.document(doc)['status'] == 'draft'
    assert store.snapshots(admin, fid)[0]['url'] == reg.SHANDONG_PDF
    assert not store.poll_feed(admin, fid, fetcher=fetch)['new']
    text = text.replace('３４１', '３４２')
    with pytest.raises(ValueError, match='令号'):
        reg.extract_document(fetch(reg.SHANDONG_PDF))


def test_catalog_updates_link_each_repealed_edition_to_status_snapshot(tmp_path):
    """A catalogue can change several documents without supplying any new body."""
    key = b'a' * 32
    store = EnterpriseStore(tmp_path, 'internal', key)
    token = store.bootstrap()['token']
    admin = store.auth(token)
    url = 'https://std.samr.gov.cn/gb/'
    fid = store.save_feed(admin, '国标', url)['id']
    raw = ('<ul id="ul_1_2"><li>最近废止</li></ul><div class="1_2_div">'
           '<a href="gb/search/gbDetailed?id=1">GB/T 1234-2020 示例一</a>'
           '<a href="gb/search/gbDetailed?id=2">GB/T 1235-2020 示例二</a></div>').encode()
    clock = 1

    def poll():
        return store.poll_feed(admin, fid, lambda u: dict(
            url=u, raw=raw, content_type="text/html", at=clock,
            sha256=hashlib.sha256(raw).hexdigest()))

    def add(code):
        return store.ingest(admin, code.replace('/', '_') + '.txt', b'test',
                            [{'text': '标准正文', 'locator': 'paragraph[1]'}],
                            classification='public_regulation',
                            metadata={'version': code, 'validity_status': 'current'})['id']

    old = [add('GB/T 1234—2020'), add('GB/T 1235—2020')]
    newer = add('GB/T 1234—2026')
    assert set(poll()['updated']) == set(old)
    initial = store.snapshots(admin, fid)[0]['id']
    store.rollback(admin, old[0], 1)
    # A newly imported matching edition can be affected even when the catalogue is unchanged.
    late = add('GB/T 1234—2020')
    clock += 1
    assert poll()['updated'] == [late]
    latest = store.snapshots(admin, fid)[0]
    assert not latest['changed']
    clock += 1
    assert not poll()['updated']
    store = EnterpriseStore(tmp_path, 'internal', key)
    admin = store.auth(token)
    logs = store.regulation_updates(admin)
    assert [r['id'] for r in logs if not r['document_id']] == [initial]
    links = [r for r in logs if r['document_id']]
    assert len(links) == 3
    assert links[0]['document_id'] == late
    assert {r['document_id']: r['id'] for r in links} == {
        old[0]: initial, old[1]: initial, late: latest['id']}
    assert store.document(newer)['current_revision'] == 1
    for r in links:
        assert r['revision'] == 2 and r['validity'] == 'repealed'
        assert r['url'] == url and r['name'] == store.document(r['document_id'])['name']
        diff = store.compare(admin, r['document_id'], r['revision'] - 1, r['revision'])
        assert any(m['label'] == '有效状态' and m['after'] == 'repealed' for m in diff['metadata_changes'])
    store.change_documents(admin, [late], 'delete')
    assert all(r['document_id'] != late for r in store.regulation_updates(admin))
