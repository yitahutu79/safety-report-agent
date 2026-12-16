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
