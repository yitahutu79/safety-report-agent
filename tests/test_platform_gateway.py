import http.client
from http.server import ThreadingHTTPServer
from safety_report.platform_server import PlatformHTTPServer
import json
import threading
from types import SimpleNamespace

import pytest

from safety_report.platform_server import Platform, make_handler
from safety_report.enterprise_server import handler


@pytest.fixture
def gateway(tmp_path):
    platform = Platform(home=tmp_path / 'enterprise', legacy_data=tmp_path / 'reports')
    with PlatformHTTPServer(('127.0.0.1', 0), make_handler(platform)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield platform, server.server_port
        finally:
            server.shutdown()
            thread.join()
            platform.close()


def request(port, method, path, body=None, **headers):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), json.loads(response.read())
    finally:
        connection.close()


def admin_token(platform, realm):
    return json.loads((platform.home / realm / 'keys' / 'storage.admin.json').read_text())['token']


def login(port, realm, token):
    status, headers, _ = request(port, 'POST', '/api/login', json.dumps({
        'realm': realm, 'credential': token,
    }))
    assert status == 200
    return headers['Set-Cookie'].split(';', 1)[0]


@pytest.mark.parametrize('headers', [
    {'Host': 'test.example'},
    {'X-Forwarded-For': '198.51.100.10'},
    {'Forwarded': 'proto=https'},
])
def test_joint_mode_rejects_reverse_proxy_headers(gateway, headers):
    _, port = gateway
    assert request(port, 'GET', '/api/platform/login-options', **headers)[0] == 403
    assert request(port, 'GET', '/api/platform/login-options')[2]['realms'] == ['internal', 'commercial']


@pytest.mark.parametrize('path', [
    '/workspace/library/api/upload',
    '/api/projects/0123456789abcdef01234567/upload',
    '/api/platform/report-evidence',
])
def test_auth_rejection_only_requires_headers(gateway, path):
    _, port = gateway
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        connection.putrequest('POST', path)
        connection.putheader('Content-Length', '2000')
        connection.endheaders()
        # The caller hasn't started sending the upload yet.
        assert connection.getresponse().status == 401
    finally:
        connection.close()


def test_isolation_status_uses_session_role_and_realm(gateway):
    platform, port = gateway
    route = '/api/platform/isolation'
    assert request(port, 'GET', route)[0] == 401
    internal, commercial = 'internal', 'commercial'
    for realm, expected in [(internal, [internal, commercial]), (commercial, [commercial])]:
        cookie = login(port, realm, admin_token(platform, realm))
        status, _, payload = request(port, 'GET', route, Cookie=cookie)
        assert status == 200
        assert [row['realm'] for row in payload['storage']] == expected
        assert all(row['database_ready'] and row['index_directory_ready']
                   and row['originals_directory_ready'] and row['key_file_ready']
                   for row in payload['storage'])
        assert str(platform.home) not in json.dumps(payload)
    store = platform.stores[internal]
    admin = store.auth(admin_token(platform, internal))
    employee = store.create_user(admin, name='测试员工', role='employee')
    cookie = login(port, internal, employee['token'])
    assert request(port, 'GET', route, Cookie=cookie)[0] == 403


def test_authenticated_upload_validation_does_not_revoke_session(gateway):
    platform, port = gateway
    cookie = login(port, 'internal', admin_token(platform, 'internal'))
    assert request(port, 'POST', '/api/logout', b'{}',
                   Cookie=cookie, Origin='https://test.example')[0] == 403
    assert request(port, 'GET', '/api/platform/me', Cookie=cookie)[0] == 200


def test_login_rate_limit_and_failed_attempt_audit(gateway):
    platform, port = gateway
    platform.runtime_mode = 'internal'
    for _ in range(2):
        login(port, 'internal', admin_token(platform, 'internal'))
    invalid = json.dumps({'realm': 'internal', 'credential': 'incorrect'})
    for _ in range(8):
        assert request(port, 'POST', '/api/login', invalid)[0] == 401
    status, headers, _ = request(port, 'POST', '/api/login', invalid)
    assert status == 429 and headers['Retry-After'] == '300'
    store = platform.stores['internal']
    admin = store.auth(admin_token(platform, 'internal'))
    rows = store.audit_export(admin)['rows']
    assert sum(row['action'] == 'login_denied' for row in rows) == 8


@pytest.fixture
def commercial_gateway(gateway, monkeypatch):
    platform, port = gateway
    monkeypatch.setenv('ANSHE_CUSTOMER_REGISTRATION', '1')
    with ThreadingHTTPServer(('127.0.0.1', 0), handler(platform.stores['commercial'])) as library:
        def commercial_only(realm):
            assert realm == 'commercial'
            return library.server_port

        monkeypatch.setattr(platform, 'library', commercial_only)
        thread = threading.Thread(target=library.serve_forever, daemon=True)
        thread.start()
        try:
            yield platform, port, library.server_port
        finally:
            library.shutdown()
            thread.join()


SIGNUP = {'username': '订阅用户', 'password': 'TestAccountOnly_2026'}


def test_registration_opens_workspace_but_charges_at_export_or_qa(commercial_gateway):
    platform, port, _ = commercial_gateway
    assert request(port, 'GET', '/api/platform/login-options')[2]['registration_enabled']
    status, headers, result = request(port, 'POST', '/api/register', json.dumps(SIGNUP))
    assert status == 201 and result == {'ok': True, 'activation_required': True}
    assert 'Set-Cookie' not in headers
    assert request(port, 'POST', '/api/register', json.dumps(SIGNUP))[0] == 400
    with platform.stores['internal'].connect() as c:
        assert c.execute('SELECT count(*) FROM users').fetchone()[0] == 1
    store = platform.stores['commercial']
    with store.connect() as c:
        user = dict(c.execute("SELECT * FROM users WHERE role='customer'").fetchone())
        assert user['password'] != SIGNUP['password'].encode()
        assert not any(user[k] for k in ('department', 'parent_id', 'org_id', 'plan'))
        assert not store.entitlement(user)
    status, headers, _ = request(port, 'POST', '/api/login', json.dumps(dict(SIGNUP, realm='commercial')))
    assert status == 200
    cookie = {'Cookie': headers['Set-Cookie'].split(';', 1)[0]}
    me = request(port, 'GET', '/api/platform/me', **cookie)[2]
    assert me['report_access'] and me['free_tier']
    prefix = '/workspace/library/api/'
    for path in ['documents', 'categories', 'jobs', 'api-keys', 'messages']:
        assert request(port, 'GET', prefix + path, **cookie)[0] == 200
    assert request(port, 'GET', prefix + 'users', **cookie)[0] == 403
    assert request(port, 'GET', prefix + 'status', **cookie)[2]['free_tier']
    project = '/api/projects/' + '1' * 24
    for method, path in [('GET', project + '/download/report.docx'),
                         ('GET', project + '/download/report.pdf?version=1'),
                         ('GET', project + '/download/report.json'),
                         ('POST', project + '/knowledge-qa'),
                         ('POST', prefix + 'ask'), ('POST', prefix + 'compose'),
                         ('GET', prefix + 'download?id=any')]:
        status, _, data = request(port, method, path, b'{}', **cookie)
        assert status == 402 and data['code'] == 'subscription_required'
    assert not platform.workers
    assert request(port, 'POST', prefix + 'search', b'{"query":"test"}', **cookie)[0] == 200
    assert request(port, 'GET', prefix + 'plans', **cookie)[2][0]['id'] == 'basic'
    status, _, order = request(port, 'POST', prefix + 'orders', json.dumps({
        'plan_id': 'basic', 'period': 'monthly',
    }), **cookie)
    assert status == 200 and order['status'] == 'pending'
    assert request(port, 'GET', '/api/platform/me', **cookie)[2]['free_tier']
    store.paid_notification(SimpleNamespace(verify=lambda _: True), {
        'out_trade_no': order['id'], 'trade_no': 'test-only', 'total_amount': '50.00',
        'trade_status': 'TRADE_SUCCESS',
    })
    assert not request(port, 'GET', '/api/platform/me', **cookie)[2]['free_tier']
    assert request(port, 'GET', prefix + 'documents', **cookie)[0] == 200
    admin = store.auth(admin_token(platform, 'commercial'))
    events = store.audit_export(admin)['rows']
    assert sum(row['action'] == 'customer_register' for row in events) == 1
    assert SIGNUP['password'] not in json.dumps(events)


def test_registration_input_and_rate_limit(commercial_gateway):
    platform, port, library_port = commercial_gateway
    assert request(port, 'POST', '/api/register', b'{}', Origin='https://test.example')[0] == 401
    for changes in [{'role': 'employee'}, {'realm': 'internal'}, {'expires': 0},
                    {'password': '123'}, {'username': '   '}]:
        assert request(port, 'POST', '/api/register', json.dumps(dict(SIGNUP, **changes)))[0] == 400
    assert request(library_port, 'POST', '/api/register', json.dumps(SIGNUP))[0] == 429
    status, headers, _ = request(port, 'POST', '/api/register', json.dumps(SIGNUP))
    assert status == 429 and headers['Retry-After'] == '300'
    with platform.stores['commercial'].connect() as c:
        assert c.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 1


def test_registration_can_close_without_disabling_login(commercial_gateway, monkeypatch):
    platform, port, library_port = commercial_gateway
    assert not platform.stores['internal'].registration_enabled()
    assert request(library_port, 'POST', '/api/register', json.dumps(SIGNUP))[0] == 201
    monkeypatch.setenv('ANSHE_CUSTOMER_REGISTRATION', '0')
    for entry, options in [(port, '/api/platform/login-options'), (library_port, '/api/login-options')]:
        assert not request(entry, 'GET', options)[2]['registration_enabled']
        assert request(entry, 'POST', '/api/register', json.dumps(SIGNUP))[0] == 404
    assert request(library_port, 'POST', '/api/login', json.dumps(SIGNUP))[0] == 200


def test_report_evidence_and_export_audit(gateway, monkeypatch):
    platform, port = gateway
    store = platform.stores["internal"]
    admin = store.auth(admin_token(platform, "internal"))
    employee = store.create_user(admin, name="员工", role="employee")
    doc = store.ingest(admin, "验收.txt", b"restricted", [{"text": "内部资料的关键参数"}])
    store.approve(admin, doc["id"])
    cookie = login(port, "internal", employee["token"])
    entry = platform.session(cookie)
    original = store.search
    monkeypatch.setattr(store, "search", lambda *a, **kw: original(*a, semantic=False, **kw))
    values = {"query": "内部资料", "public_only": False}
    for mode in ("preview", "deny", "qa", "download"):
        store.grant(admin, doc["id"], employee["id"], mode)
        result = platform.evidence(entry, values)["results"]
        assert bool(result) == (mode == "download")
    # Exercise the authenticated gateway's denial path without starting a report worker.
    from safety_report.enterprise_store import Forbidden
    def deny(_):
        raise Forbidden("未授权")
    monkeypatch.setattr(platform, "worker", deny)
    path = "/api/projects/" + "a" * 24 + "/download/report.docx"
    assert request(port, "GET", path + "?unused=private", Cookie=cookie,
                   **{"User-Agent": "demo-client"})[0] == 403
    assert any(r["action"] == "report_export" and r["outcome"] == "denied"
               and r["target"] == "GET " + path and r["ip"] == "127.0.0.1"
               and r["device"] == "demo-client" for r in store.logs(admin))


def test_security_center_realm_counts_and_denials(gateway):
    import sqlite3
    platform, port = gateway
    store = platform.stores['internal']
    admin = store.auth(admin_token(platform, 'internal'))
    staff = store.create_user(admin, name='员工', role='employee')
    private = store.ingest(admin, 'private.txt', b'private', [])
    store.approve(admin, private['id'])
    index = store.index / ('a' * 64) / 'collection/project_evidence'
    index.mkdir(parents=True)
    with sqlite3.connect(index / 'storage.sqlite') as db:
        db.execute('CREATE TABLE points(id TEXT PRIMARY KEY,point BLOB)')
        db.executemany('INSERT INTO points(id) VALUES(?)', [('1',), ('2',)])
    path = '/api/platform/security-center'
    assert request(port,'GET',path)[0] == 401
    assert request(port,'GET',path,Cookie=login(port,'internal',staff['token']))[0] == 403
    status, _, result = request(port,'GET',path,Cookie=login(port,'internal',admin_token(platform,'internal')))
    assert status == 200
    internal, external = result['storage']
    assert internal['documents'] == internal['approved'] == 1
    assert internal['vectors'] == 2 and internal['collections'] == 1
    assert external['vectors'] == external['documents'] == 0
    assert any(e['account']=='员工' for e in result['events'])
    assert 'private.txt' not in json.dumps(result)
    status, _, result = request(port,'GET',path+'?realm=internal',Cookie=login(port,'commercial',admin_token(platform,'commercial')))
    assert status == 200 and result['storage'] == [external]
    assert result['allowed'] == ['public_regulation'] and result['events'] == []


def test_project_center_private_preview_and_authorized_share(gateway):
    import hashlib
    platform,port = gateway
    store=platform.stores['internal']
    admin=store.auth(admin_token(platform,'internal'))
    user=store.create_user(admin,name='员工',role='employee')
    pid, fid = '8'*24, 'a'*16
    folder = platform.legacy_data/pid
    (folder/'uploads').mkdir(parents=True)
    data=b'original'
    digest=hashlib.sha256(data).hexdigest()
    f=dict(id=fid, name='source.mov',stored=fid+'_source.mov',role='source',sha256=digest,read_status='抽帧 1 张')
    source=folder/'uploads'/f['stored']
    source.write_bytes(data)
    (folder/'state.json').write_text(json.dumps(dict(id=pid,name='本机项目',files=[f])))
    chunks=[dict(text='视频内容',locator='video[20s]/frame-ocr')]
    doc=dict(file=f['stored'],sha256=digest,video=dict(frames=1),chunks=chunks)
    (folder/'analysis.json').write_text(json.dumps(dict(documents=[doc])))
    center='/api/platform/project-center'
    url=f'/api/platform/project-file/{pid}/{fid}/'
    payload=json.dumps(dict(sha256=digest,department='不接受客户端指定部门',classification='public_regulation'))
    for account in [login(port,'internal',user['token']),login(port,'commercial',admin_token(platform,'commercial'))]:
        assert request(port,'GET',center,Cookie=account)[2]['projects'] == []
        assert request(port,'GET',url+'preview',Cookie=account)[0]==403
        assert request(port,'POST',url+'share',payload,Cookie=account)[0]==403
    owner = login(port,'internal',admin_token(platform,'internal'))
    assert request(port,'GET',center,Cookie=owner)[2]['projects'][0]['files'][0]['video']
    assert request(port,'GET',url+'preview',Cookie=owner)[2]['blocks']==chunks
    assert request(port,'POST',url+'share','{}',Cookie=owner)[0]==400
    source.write_bytes(b'changed')
    assert request(port,'POST',url+'share',payload,Cookie=owner)[0]==400
    source.write_bytes(data)
    status,_,result=request(port,'POST',url+'share',payload,Cookie=owner)
    assert status==200 and result['status']=='draft'
    assert request(port,'POST',url+'share',payload,Cookie=owner)[2]['duplicate']
    item,=store.catalog(admin)
    assert item['classification']=='internal' and item['department']==admin['department']
    assert store.document_metadata(admin,item['id'])['video']==doc['video']
    assert store.revision(admin,item['id'],1)==chunks
    assert not store.catalog(store.auth(user['token']))


def test_task_history_and_timed_search():
    from safety_report.server import record_task
    from safety_report.rag_workbench import search_project
    state={}
    for end in [dict(error='读取失败'),dict(message='已停止生成'),dict(message='本次内容已暂存')]:
        record_task(state,dict(busy=True,current_operation='generate',message='处理中'))
        record_task(state,dict(busy=False,**end))
    assert [t['state'] for t in state['task_history']]==['failed','cancelled','completed']
    chunks=[dict(locator=x) for x in ['body[1]','video[12s]/frame-ocr','video[19s-21s]/asr','video[20s]/frame-ocr']]
    results,mode,_=search_project(chunks,None,'视频第20秒附近说了什么？',10)
    assert mode=='video_time' and [s['locator'] for s in results]==[s['locator'] for s in chunks[2:]]


def test_project_upload_task_and_new_file_share(gateway):
    import hashlib
    platform, port = gateway
    cookie = login(port, 'internal', admin_token(platform, 'internal'))
    pid = 'b'*24
    target = platform.legacy_data/pid
    (target/'uploads').mkdir(parents=True)
    raw = '流程验证'.encode()
    f = dict(id='f'*16,stored='f'*16+'_share.txt',name='share.txt',role='source',
             sha256=hashlib.sha256(raw).hexdigest())
    (target/'uploads'/f['stored']).write_bytes(raw)
    (target/'state.json').write_text(json.dumps(dict(id=pid,name='test',files=[f])))
    url = f'/api/platform/project-file/{pid}/{f["id"]}/share'
    assert request(port,'POST',url,json.dumps(dict(sha256=f['sha256'])), Cookie=cookie)[0]==200
    assert request(port,'POST',f'/api/projects/{pid}/upload?name=large.txt',
                   b'', Cookie=cookie, **{'Content-Length':'90000000'})[0]==400
    item = request(port,'GET','/api/platform/project-center',Cookie=cookie)[2]['projects'][0]
    assert [(t['kind'],t['state']) for t in item['tasks']]==[('share','completed'),('upload-file','failed')]
    assert 'session' not in item['tasks'][0]


def test_first_setup(gateway):
    from urllib.parse import parse_qs, urlsplit
    from tools.setup_link import setup_url
    platform, port = gateway
    url = f'http://127.0.0.1:{port}'
    path = '/api/platform/setup'
    options = '/api/platform/login-options'
    old = admin_token(platform, 'internal')
    link = setup_url(url, platform.home)
    assert old not in link
    proofs = parse_qs(urlsplit(link).fragment.removeprefix('setup?'))
    assert set(proofs) == {'internal', 'commercial'}
    headers = {'Origin': url, 'Content-Type': 'application/json'}
    values = dict(realm='internal', username='manager', password='123456', proof=proofs['internal'][0])

    def submit(**changes):
        return request(port, 'POST', path, json.dumps({**values, **changes}), **headers)[0]

    assert request(port, 'POST', path, json.dumps(values))[0] == 401
    assert submit(proof='') == 401
    assert submit(realm='commercial') == 401
    assert submit(password='12345') == 400
    assert submit() == 200
    assert submit(password='another') == 401
    assert request(port, 'POST', '/api/login', json.dumps(dict(realm='internal',credential=old)))[0] == 401
    assert request(port, 'GET', options)[2]['setup'] == ['commercial']
    assert submit(realm='commercial', proof=proofs['commercial'][0]) == 200
    assert setup_url(url, platform.home) == url
    assert request(port, 'POST', '/api/login', json.dumps(dict(username='manager', password='123456')))[0] == 200


def test_local_retry_without_lockout(gateway):
    platform, port = gateway
    store = platform.stores['internal']
    admin = store.auth(admin_token(platform, 'internal'))
    store.set_password(admin, admin['id'], 'local-admin', 'abcdef')
    for _ in range(9):
        assert request(port, 'POST', '/api/login', json.dumps(dict(username='local-admin', password='wrong')))[0] == 401
    assert request(port, 'POST', '/api/login', json.dumps(dict(username='local-admin', password='abcdef')))[0] == 200
    assert not platform.login_attempts.get('127.0.0.1')


@pytest.mark.parametrize('realm,other', [('commercial', 'internal'), ('internal', 'commercial')])
def test_test_router_does_not_grant_other_realm(tmp_path, monkeypatch, realm, other):
    monkeypatch.setenv('ANSHE_TEST_ROUTER', '1')
    p = Platform(home=tmp_path / 'kb', legacy_data=tmp_path / 'reports', realm=realm)
    with PlatformHTTPServer(('127.0.0.1', 0), make_handler(p)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_port
        try:
            assert set(p.stores) == {realm}
            assert request(port, 'GET', '/api/platform/login-options')[2]['realms'] == ['internal', 'commercial']
            status, headers, _ = request(port, 'POST', '/api/login?realm=' + realm,
                                         json.dumps(dict(realm=realm, credential=admin_token(p, realm))))
            assert status == 200
            cookie = headers['Set-Cookie'].split(';')[0]
            assert cookie.startswith('anshe_platform_session=' + realm + '_')
            assert request(port, 'GET', '/api/platform/me', Cookie=cookie)[2]['realm'] == realm
            changed = cookie.replace('=' + realm + '_', '=' + other + '_')
            assert request(port, 'GET', '/api/platform/me', Cookie=changed)[0] == 401
        finally:
            server.shutdown()
            thread.join()
            p.close()


def test_customer_api_v1_uses_only_commercial_customer_keys(commercial_gateway):
    import time
    platform, port, _ = commercial_gateway
    store = platform.stores["commercial"]
    assert request(port, 'POST', '/api/register', json.dumps(SIGNUP))[0] == 201
    _, headers, _ = request(port, 'POST', '/api/login', json.dumps(dict(SIGNUP, realm='commercial')))
    cookie = {'Cookie': headers['Set-Cookie'].split(';', 1)[0]}
    prefix = '/commercial/v1/api/'
    assert request(port, 'GET', prefix+'me', **cookie)[0] == 401
    payload = json.dumps(dict(scopes=['search','ask'], label='验收', expires=time.time()+3600))
    status, _, key = request(port, 'POST', '/workspace/library/api/api-keys', payload, **cookie)
    assert status == 200
    auth = {'Authorization': 'Bearer ' + key['token']}
    assert request(port, 'GET', prefix+'me', **auth)[2]['role'] == 'customer'
    query = json.dumps({'query': '有限空间'})
    assert request(port, 'POST', prefix+'search', query, **auth)[0] == 200
    assert request(port, 'POST', prefix+'ask', query, **auth)[0] == 402
    assert request(port, 'GET', prefix+'documents', **auth)[0] == 403
    assert request(port, 'GET', prefix+'users', **auth)[0] == 404
    assert request(port, 'GET', prefix+'search', **auth)[0] == 404
    admin = store.auth(admin_token(platform, 'commercial'))
    admin_key = store.create_api_key(admin, '后台', ['search'], time.time()+3600)
    assert request(port, 'GET', prefix+'me', Authorization='Bearer '+admin_key['token'])[0] == 403
    assert any(r['action'] == 'api_request' for r in store.audit_export(admin)['rows'])
    assert request(port, 'POST', '/workspace/library/api/revoke-key',
                   json.dumps({'id':key['id']}), **cookie)[0] == 200
    assert request(port, 'GET', prefix+'me', **auth)[0] == 403


def test_recovery_unavailable_and_route_selection(commercial_gateway, monkeypatch):
    _, port, _ = commercial_gateway
    monkeypatch.delenv("ANSHE_SMTP_HOST", raising=False)
    data = json.dumps(dict(realm="commercial", username=SIGNUP["username"], email="person@example.org"))
    endpoint = "/api/recovery/request?realm="
    assert request(port, "POST", endpoint + "internal", data)[0] == 400
    assert request(port, "POST", endpoint + "commercial&realm=internal", data)[0] == 400
    assert request(port, "POST", endpoint + "commercial", data, Origin="https://example.org")[0] == 401
    status, _, payload = request(port, "POST", endpoint + "commercial", data)
    assert status == 503 and "未配置" in payload["error"]


def test_recover_free_account_through_gateway(commercial_gateway, monkeypatch):
    from queue import Queue
    from safety_report import enterprise_recovery as recovery

    _, port, _ = commercial_gateway
    messages = Queue()
    monkeypatch.setattr(recovery, "smtp_settings", lambda: object())
    monkeypatch.setattr(recovery, "send_recovery_email",
                        lambda _, email, realm, purpose, code: messages.put((realm, purpose, code)))
    path = "/workspace/library/api/"
    assert request(port, "POST", "/api/register", json.dumps(SIGNUP))[0] == 201

    def post(url, data, **headers):
        return request(port, "POST", url, json.dumps(data), **headers)

    credentials = dict(SIGNUP, realm="commercial")
    cookie = post("/api/login", credentials)[1]["Set-Cookie"].split(";")[0]
    assert request(port, "GET", path+"recovery/info", Cookie=cookie)[2] == {
        "configured": True, "has_password": True, "email_masked": "",
    }
    assert post(path+"password", dict(SIGNUP, password="Changed_2026"), Cookie=cookie)[0] == 403
    address = "member@example.org"
    bind = {"email": address, "current_password": SIGNUP["password"]}
    assert post(path+"recovery/bind-request", bind, Cookie=cookie)[0] == 200
    realm, purpose, code = messages.get(timeout=3)
    assert (realm, purpose) == ("commercial", "bind")
    assert post(path+"recovery/bind-confirm", dict(email=address, code=code), Cookie=cookie)[0] == 200
    assert request(port, "GET", path+"recovery/info", Cookie=cookie)[2]["email_masked"] == "m***@example.org"
    account = dict(realm=realm, username=SIGNUP["username"], email=address)
    start = "/api/recovery/request?realm=commercial"
    assert post(start, dict(account, username="missing"))[2] == {"ok": True}
    assert post(start, account)[2] == {"ok": True}
    realm, purpose, code = messages.get(timeout=3)
    assert (realm, purpose) == ("commercial", "reset")
    finish = "/api/recovery/reset?realm=commercial"
    reset = dict(account, code=code, password="New_Test_Password_2026")
    assert post(finish, reset)[0] == 200
    assert post(finish, reset)[0] == 400
    assert request(port, "GET", path+"me", Cookie=cookie)[0] in {401, 403}
    assert post("/api/login", credentials)[0] in {401, 403}
    assert post("/api/login", dict(credentials, password=reset["password"]))[0] == 200
