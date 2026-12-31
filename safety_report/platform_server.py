"""One platform, existing report engine, canonical ACL libraries and account login.

The report process is isolated per account; workers never share DATA globals.
Separate library domains remain a backend concern, not separate user products.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit, parse_qs
from . import platform_centers as centers
from . import deployed_qa, enterprise_mail_relay
from .assets import VIDEO, VIDEO_LIMIT, PROJECT_FILE_LIMIT

from .enterprise_store import EnterpriseStore, Forbidden

ROOT = Path(__file__).resolve().parents[1]
COOKIE = 'anshe_platform_session'
LOOPBACK_HOST = re.compile(r'(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?', re.IGNORECASE)
PROXY_HEADERS = ('Forwarded', 'X-Forwarded-For', 'X-Forwarded-Host', 'X-Forwarded-Proto',
                 'X-Forwarded-Port', 'X-Real-IP', 'Via')
REPORT_UPLOAD = re.compile(r'/api/projects/[0-9a-f]{24}/(upload|template-upload)')


# Customer integrations use API keys, never browser session cookies or report workers.
CUSTOMER_API = '/commercial/v1'
CUSTOMER_METHODS = {
    'GET': frozenset(('/api/me', '/api/documents', '/api/categories', '/api/jobs',
                      '/api/job-result', '/api/preview', '/api/page', '/api/preview-status',
                      '/api/reading-guide', '/api/download')),
    'POST': frozenset(('/api/search', '/api/ask', '/api/compose', '/api/cancel-job')),
}


class PlatformHTTPServer(ThreadingHTTPServer):
    # A cold workspace requests scripts, styles and fonts concurrently.
    request_queue_size = 64


class LoginRateLimited(Exception):
    pass


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.chmod(0o600)
    temporary.replace(path)


def migrate_knowledge(store, legacy_data):
    """Idempotently retire the old mutable store without deleting source/history.

    Imported records retain their existing review states; no automatic approval
    or claim of current validity. Only the internal domain receives old content.
    """
    source = legacy_data / 'knowledge-base.json'
    if store.realm != 'internal' or not source.exists():
        return {'imported': 0}
    checkpoint = store.root / 'legacy-knowledge-migration.json'
    mapped = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    records = json.loads(source.read_text()).get('records', [])
    with store.connect() as c:
        actor = dict(c.execute("SELECT * FROM users WHERE role='superadmin' ORDER BY rowid LIMIT 1").fetchone())
    count = 0
    for record in records:
        rid = record.get('id')
        if not rid or rid in mapped or not record.get('content'):
            continue
        content = record['content']
        raw = (rid + '\n' + content).encode()
        digest = hashlib.sha256(raw).hexdigest()
        with store.connect() as c:
            existing = c.execute('SELECT document_id FROM revisions WHERE sha256=? LIMIT 1', (digest,)).fetchone()
        if existing:
            did = existing[0]
        else:
            metadata = {k: record.get(k, '') for k in ('source', 'source_url', 'applicability', 'version', 'effective_from', 'effective_to', 'validity_status')}
            metadata.update(legacy_record=record, knowledge_category=record.get('category'), migrated_from='原报告工作台知识库')
            item = store.ingest(actor, (record.get('title') or '历史知识')[:180] + '.txt', raw,
                [{'text': content, 'locator': record.get('source') or '原知识条目:' + rid}],
                classification='public_regulation' if record.get('category') == 'regulation' else 'internal', metadata=metadata)
            did = item['id']
            if record.get('status') == 'approved':
                store.approve(actor, did)
            elif record.get('status') == 'retired':
                store.change_documents(actor, [did], 'retire')
        mapped[rid] = did
        atomic_json(checkpoint, mapped)
        count += 1
    return {'imported': count, 'total': len(mapped)}


class Platform:
    def __init__(self, root=ROOT, home=None, legacy_data=None, realm="local"):
        self.root = Path(root)
        self.transfer_session = secrets.token_hex(16)
        self.home = Path(home or self.root / '.enterprise')
        self.legacy_data = Path(legacy_data or self.root / 'data')
        self.lock = threading.RLock()
        self.sessions = {}
        self.stores = {}
        self.owners = {}
        self.libraries = {}
        self.workers = {}
        self.children = []
        self.login_attempts = {}
        self.local_login_lock = threading.Lock()
        self.base_url = ''
        self.trusted_proxies = frozenset(
            str(ipaddress.ip_address(value.strip()))
            for value in os.environ.get('ANSHE_PLATFORM_TRUSTED_PROXY', '').split(',')
            if value.strip()
        )
        selected_realms = ('internal', 'commercial') if realm == 'local' else (realm,)
        self.runtime_mode = realm
        if any(item not in {'internal', 'commercial'} for item in selected_realms):
            raise ValueError('部署域无效')
        for realm in selected_realms:
            keys = self.home / realm / 'keys'
            keys.mkdir(parents=True, exist_ok=True)
            key = keys / 'storage.key'
            if not key.exists():
                fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(secrets.token_bytes(32))
            store = EnterpriseStore(self.home / realm / 'data', realm, key.read_bytes())
            with store.connect() as c:
                exists = c.execute('SELECT 1 FROM users').fetchone()
            if not exists:
                atomic_json(keys / 'storage.admin.json', store.bootstrap())
            self.stores[realm] = store
            with store.connect() as c:
                self.owners[realm] = dict(c.execute("SELECT * FROM users WHERE role='superadmin' ORDER BY rowid LIMIT 1").fetchone())['id']
        self.migration = (migrate_knowledge(self.stores['internal'], self.legacy_data)
                          if 'internal' in self.stores else {'imported': 0})
        enterprise_mail_relay.setup_platform(self)

    def pending_setup(self):
        if self.runtime_mode != 'local':
            return []
        pending = []
        for realm, store in self.stores.items():
            with store.connect() as c:
                if c.execute("SELECT 1 FROM users WHERE id=? AND password IS NULL AND disabled=0",
                             (self.owners[realm],)).fetchone():
                    pending.append(realm)
        return pending

    def setup_owner(self, values, ip, device):
        import sqlite3
        from .enterprise_security import password_hash
        realm = values.get('realm')
        if realm not in self.pending_setup():
            raise Forbidden('该账号类型已完成初始化，请直接登录')
        denied = Forbidden('首次设置链接已失效，请重新双击启动工作台')
        proof = values.get('proof')
        if not isinstance(proof, str) or not re.fullmatch(r'[0-9]{10}\.[0-9a-f]{64}', proof):
            raise denied
        issued, signature = proof.split('.')
        if not 0 <= time.time() - int(issued) <= 600:
            raise denied
        try:
            token = json.loads((self.home / realm / 'keys/storage.admin.json').read_text())['token']
        except (OSError, ValueError, KeyError, TypeError):
            raise denied
        message = f'initial-setup:{realm}:{issued}'.encode()
        if not hmac.compare_digest(signature, hmac.new(token.encode(), message, hashlib.sha256).hexdigest()):
            raise denied
        name, password = values.get('username'), values.get('password')
        if not isinstance(name, str) or not 2 <= len(name.strip()) <= 80 or not name.strip().isprintable():
            raise ValueError('登录名需 2–80 个可见字符')
        name = name.strip()
        if name == password or any(ch.isspace() for ch in name):
            raise ValueError('登录名不能含空格或与密码相同')
        digest = password_hash(password)
        uid, store = self.owners[realm], self.stores[realm]
        try:
            with store.connect() as c:
                # Consume the original credential atomically, even across simultaneous tabs.
                changed = c.execute("""UPDATE users SET username=?,password=?,token_hash=?
                    WHERE id=? AND role='superadmin' AND disabled=0 AND password IS NULL AND token_hash=?""",
                    (name, digest, secrets.token_hex(32), uid, hashlib.sha256(token.encode()).hexdigest()))
                if changed.rowcount != 1:
                    raise denied
                c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
        except sqlite3.IntegrityError as exc:
            raise ValueError('登录名已被使用，请更换') from exc
        store.audit(uid, 'owner_setup', realm, ip=ip, device=device)
        return dict(realm=realm, username=name, password=password)

    def login(self, values, ip, device=''):
        if self.runtime_mode == 'local' and ip == '127.0.0.1':
            with self.local_login_lock:
                return self._login(values, ip, device, local=True)
        return self._login(values, ip, device, local=False)

    def _login(self, values, ip, device, local):
        realm = values.get('realm', 'internal')
        if not isinstance(realm, str) or realm not in self.stores:
            raise ValueError('账号类型无效')
        if any(not isinstance(values.get(key, ''), str) for key in ('username', 'password', 'credential')):
            raise ValueError('登录字段必须为文本')
        now = time.time()
        with self.lock:
            self.login_attempts = {address: [at for at in attempts if now - at < 300]
                                   for address, attempts in self.login_attempts.items()
                                   if any(now - at < 300 for at in attempts)}
            attempts = self.login_attempts.setdefault(ip, [])
            if local:
                del attempts[:-5]
            elif len(attempts) >= 8:
                self.stores[realm].audit('anonymous', 'login_rate_limit', realm, 'denied', ip, device)
                raise LoginRateLimited('登录尝试过多，请5分钟后重试')
            # Concurrent password checks must reserve a slot before verifying credentials.
            attempts.append(now)
        if local and len(attempts) > 5:
            time.sleep(0.75)
        store = self.stores[realm]
        try:
            with store.request_context(ip, device):
                token = values.get('credential') or store.login(values.get('username', ''), values.get('password', ''))['token']
            user = store.auth(token, allow_expired=True)
            if user.get('_scopes') is not None:
                raise Forbidden('API密钥不能用于交互登录')
        except (Forbidden, ValueError):
            store.audit('anonymous', 'login_denied', realm, outcome='denied', ip=ip, device=device)
            raise Forbidden('登录失败，请核对账号类型、登录名和密码；首次使用可填写该账号类型的初始化凭证')
        # The test reverse proxy uses the prefix only for routing. The complete
        # opaque session must still exist in this service's own session store.
        sid = realm + '_' + secrets.token_urlsafe(36)
        with self.lock:
            attempts = self.login_attempts.get(ip, [])
            if local:
                attempts.clear()
            elif now in attempts:
                attempts.remove(now)
            for old in [k for k,v in self.sessions.items() if v['expires'] < now]:
                self.sessions.pop(old, None)
            self.sessions[sid] = {'realm': realm, 'token': token, 'expires': now+8*3600, 'user': user,
                                  'origin': (ip, device)}
        store.audit(user['id'], 'platform_login', realm, ip=ip, device=device)
        return sid

    def session(self, cookie):
        parsed = SimpleCookie()
        try:
            parsed.load(cookie)
        except Exception:
            raise Forbidden('请重新登录')
        sid = parsed.get(COOKIE)
        with self.lock:
            entry = self.sessions.get(sid.value) if sid else None
        if not entry or entry['expires'] <= time.time():
            raise Forbidden('请登录综合平台')
        entry['user'] = self.stores[entry['realm']].auth(entry['token'], allow_expired=True)
        return entry

    def report_access(self, entry):
        if entry['expires'] <= time.time():
            raise Forbidden('请重新登录')
        store = self.stores[entry['realm']]
        entry['user'] = store.auth(entry['token'])
        if not store.workspace_access(entry['user']):
            raise Forbidden('账号访问期限已结束，请联系管理员')

    def storage_isolation(self, entry):
        if entry['user']['role'] != 'superadmin':
            raise Forbidden('仅主管理员可以查看本域存储状态')
        realm = entry['realm']
        realms = list(self.stores) if realm == 'internal' and self.runtime_mode == 'local' else [realm]
        storage = []
        for domain in realms:
            store = self.stores[domain]
            storage.append({
                'realm': domain,
                'database_ready': store.db.is_file(),
                'index_directory_ready': store.index.is_dir(),
                'originals_directory_ready': store.blobs.is_dir(),
                'key_file_ready': (self.home / domain / 'keys' / 'storage.key').is_file(),
            })
        return {'mode': self.runtime_mode, 'storage': storage}

    def workspace(self, realm, uid):
        if realm == 'internal' and uid == self.owners[realm]:
            return self.legacy_data
        if realm not in self.stores or not all(c in '0123456789abcdef' for c in uid) or len(uid) != 32:
            raise ValueError('工作空间无效')
        return self.home / realm / 'reports' / uid

    def spawn(self, cmd, env):
        process = subprocess.Popen(cmd, cwd=self.root, env=env, stdin=subprocess.DEVNULL)
        self.children.append(process)
        return process

    @staticmethod
    def wait_ready(port, process):
        for _ in range(100):
            if process.poll() is not None:
                raise ValueError('后台模块启动失败，请查看工作台日志')
            try:
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
                c.request('GET', '/')
                r = c.getresponse()
                r.read()
                c.close()
                if r.status == 200:
                    return
            except OSError:
                pass
            time.sleep(.1)
        raise ValueError('后台模块启动超时，请查看依赖和日志')

    def library(self, realm):
        with self.lock:
            if realm in self.libraries and self.libraries[realm]['process'].poll() is None:
                return self.libraries[realm]['port']
            port = free_port()
            runtime = self.root / '.venv-enterprise/bin/python'
            if os.name == 'nt':
                runtime = self.root / '.venv-enterprise/Scripts/python.exe'
            env = {**os.environ, 'ENTERPRISE_TRUSTED_PROXY': '127.0.0.1'}
            if deployed_qa.enabled():
                deployed_qa.configure_child(env)
            enterprise_mail_relay.library_environment(self, realm, env)
            if (realm == 'commercial' and self.runtime_mode == 'local'
                    and self.home.resolve() == (ROOT / '.enterprise').resolve()):
                for name in ('alipay', 'wechat'):
                    image = Path.home() / '.anshe-payments' / (name + '.jpg')
                    if image.is_file():
                        env.setdefault(f'MANUAL_{name.upper()}_QR_FILE', str(image))
            command = [str(runtime), '-m', 'safety_report.enterprise_server', '--realm', realm,
                '--data', str(self.home/realm/'data'), '--key-file', str(self.home/realm/'keys/storage.key'), '--port', str(port)]
            process = self.spawn(command, env)
            self.wait_ready(port, process)
            self.libraries[realm] = {'port': port, 'process': process}
            return port

    def worker(self, entry):
        realm, uid = entry['realm'], entry['user']['id']
        key = (realm, uid)
        with self.lock:
            existing = self.workers.get(key)
            if existing and existing['process'].poll() is None:
                if entry:
                    existing['entry'] = entry
                return existing
            if sum(w['process'].poll() is None for w in self.workers.values()) >= 12:
                raise ValueError('本机同时运行的报告工作区已达上限，请管理员安排服务器容量')
            port, secret = free_port(), secrets.token_urlsafe(48)
            runtime = self.root / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
            env = {**os.environ, 'SAFETY_PLATFORM_BRIDGE': self.base_url, 'SAFETY_PLATFORM_WORKER': secret}
            env['SAFETY_PLATFORM_PRIVATE_MODEL'] = '1' if self.runtime_mode != 'local' else '0'
            for name in list(env):
                if name.startswith(('ALIPAY_', 'WX_', 'MANUAL_WECHAT_', 'MANUAL_ALIPAY_', 'ANSHE_SMTP_', 'ANSHE_MAIL_')):
                    env.pop(name)
            for name in ('APP_PASSWORD', 'APP_HOST', 'APP_PORT', 'DATA_DIR'):
                env.pop(name, None)
            owner = key == ('internal', self.owners.get('internal'))
            if not owner:
                for name in list(env):
                    if name.startswith(('LLM_', 'OPENAI_', 'DEEPSEEK_', 'AMAP_')):
                        env.pop(name, None)
            if deployed_qa.enabled():
                deployed_qa.configure_child(env)
            elif not owner:
                store = self.stores[realm]
                model_file = store.root / 'model-config.aesgcm'
                if model_file.exists():
                    model = json.loads(store.open(model_file.read_bytes(), realm + ':model-config'))
                    env.update(LLM_BASE_URL=model['url'], LLM_MODEL=model['model'], LLM_JSON_MODE='1')
            models = Path(env.get("ENTERPRISE_MODELS_DIR", self.root / ".enterprise/models"))
            if (models / "rapidocr").is_dir():
                env.setdefault("SAFETY_OCR_MODELS_DIR", str(models / "rapidocr"))
            env.setdefault("ENTERPRISE_ASR_MODEL", str(models / "whisper-small"))
            process = self.spawn([str(runtime), str(self.root/'tools/run_report_worker.py'), '--port', str(port), '--data', str(self.workspace(realm, uid))], env)
            self.wait_ready(port, process)
            item = {'port': port, 'secret': secret, 'entry': entry, 'process': process}
            self.workers[key] = item
            return item

    def report_entry(self, secret):
        worker = next((w for w in list(self.workers.values())
                       if hmac.compare_digest(w['secret'].encode(), secret)), None)
        if not worker or not worker['entry']:
            raise Forbidden('报告知识调用未授权')
        return worker['entry']

    def evidence(self, entry, values):
        self.report_access(entry)
        store = self.stores[entry['realm']]
        filters = {'classification':'public_regulation'} if values.get('public_only', True) else {}
        if values.get('revision_only'):
            with store.connect() as conn:
                rows = [dict(row) for row in conn.execute("SELECT * FROM documents WHERE status='approved' ORDER BY id")]
            snapshot = [(row['id'], row['current_revision']) for row in rows
                if (not filters or row['classification'] == 'public_regulation')
                and store.can_reuse(entry['user'], row, report=True)]
            return {'revision':hashlib.sha256(json.dumps(snapshot).encode()).hexdigest()}
        return store.search(entry['user'], values.get('query', ''), filters=filters,
            limit=values.get('limit', 5), reusable=True, report=values.get('purpose', 'report') == 'report')

    def close(self):
        if self.mail_relay:
            self.mail_relay.close()
            self.mail_relay = None
        for child in reversed(self.children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(self.children):
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()


def make_handler(platform):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value, status=200, mime='application/json; charset=utf-8', headers=None):
            if getattr(self, "_transfer", None):
                self.finish_transfer(status, value)
            audit = getattr(self, "_project_audit", None)
            if audit:
                self._project_audit = None
                store, uid, action, target = audit
                outcome = "ok" if status < 400 else "denied" if status in (401, 402, 403, 429) else "failed"
                store.audit(uid, action, target, outcome, self.remote_ip(), self.headers.get("User-Agent", ""))
            raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            for k,v in {'Content-Type': mime, 'Content-Length': str(len(raw)), 'Cache-Control':'no-store',
                'X-Content-Type-Options':'nosniff', 'X-Frame-Options':'SAMEORIGIN', **(headers or {})}.items():
                self.send_header(k,v)
            self.end_headers()
            self.wfile.write(raw)

        def remote_ip(self):
            direct = self.client_address[0]
            forwarded = self.headers.get_all('X-Forwarded-For', [])
            if platform.runtime_mode != 'local' and direct in platform.trusted_proxies and len(forwarded) == 1:
                try:
                    return str(ipaddress.ip_address(forwarded[0].strip()))
                except ValueError:
                    pass
            return direct

        def body(self, max_bytes, stream=False):
            if self.headers.get('Transfer-Encoding'):
                raise ValueError('不接受分块请求')
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) > 1:
                raise ValueError('请求长度重复')
            size = int(lengths[0]) if lengths else 0
            if not 0 <= size <= max_bytes:
                raise ValueError('请求过大')
            origin = self.headers.get('Origin')
            if ((origin and urlsplit(origin).netloc != self.headers.get('Host'))
                    or self.headers.get('Sec-Fetch-Site') == 'cross-site'):
                raise Forbidden('禁止跨站操作')
            self.connection.settimeout(60)
            if stream:
                def blocks():
                    remaining = size
                    while remaining:
                        block = self.rfile.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError("文件未完整上传")
                        remaining -= len(block)
                        yield block
                return blocks()
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError('请求体不完整')
            return data

        def input_json(self, max_bytes):
            value = json.loads(self.body(max_bytes))
            if not isinstance(value, dict):
                raise ValueError('请求须为 JSON 对象')
            return value

        def proxy(self, port, path, body, extra=None, transform=None):
            headers = {k:v for k,v in self.headers.items() if k.lower() in {'content-type', 'user-agent', 'accept'}}
            if self.command == "POST" and not isinstance(body, bytes):
                headers["Content-Length"] = self.headers.get("Content-Length", "0")
            headers.update(extra or {})
            synchronous_qa = self.command == 'POST' and urlsplit(path).path in {'/api/ask', '/api/compose'}
            timeout = deployed_qa.TIMEOUT + 30 if synchronous_qa and deployed_qa.enabled() else 180
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
            try:
                c.request(self.command, path, body=body if self.command=='POST' else None, headers=headers)
                r = c.getresponse()
                raw = r.read()
                mime = r.getheader('Content-Type', 'application/octet-stream')
                if transform and r.status == 200:
                    raw = transform(raw)
                forwarded = {k:v for k,v in r.getheaders() if k.lower() in {'content-disposition','x-total-pages','x-page-count','x-document-revision','referrer-policy','retry-after'}}
                if path.startswith('/workspace/library') or r.getheader('Content-Security-Policy'):
                    policy = r.getheader('Content-Security-Policy')
                    if policy:
                        forwarded['Content-Security-Policy'] = policy.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
                return self.reply(raw, r.status, mime, forwarded)
            finally:
                c.close()

        def do_GET(self):
            self.run_request()

        def do_POST(self):
            self.run_request()

        def start_transfer(self, entry, pid, kind):
            folder = platform.workspace(entry["realm"], entry["user"]["id"]) / pid
            if folder.is_symlink() or not (folder / "state.json").is_file():
                return
            log = folder / "transfer-history.json"
            row = {"created":time.time(), "kind":kind, "state":"running",
                   "session":platform.transfer_session, "progress":"正在处理"}
            with platform.lock:
                tasks = centers.read_json(log) if log.exists() else []
                tasks.append(row)
                atomic_json(log, tasks)
                self._transfer = log, len(tasks)-1, row

        def finish_transfer(self, status, result):
            log, index, row = self._transfer
            self._transfer = None
            if not log.exists():
                return
            try:
                response = json.loads(result) if isinstance(result, bytes) else result
                with platform.lock:
                    tasks = centers.read_json(log)
                    if tasks[index] != row:
                        return
                    if status >= 400:
                        tasks[index].update(state="failed", progress=str(response.get("error","处理失败"))[:200])
                    elif row["kind"] == "upload-file" and response.get("file_id") and not response.get("duplicate"):
                        # The active file row carries its current parsing status.
                        tasks[index].update(state="completed", file_id=response["file_id"], progress="上传完成")
                    else:
                        message = "已跳过重复文件" if response.get("duplicate") else response.get("message")
                        tasks[index].update(state="completed", progress=message or (
                            "已纳入内部知识库，待审核" if row["kind"]=="share" else "模板已更新"))
                    atomic_json(log, tasks)
            except (OSError, ValueError, IndexError, AttributeError):
                logging.warning("项目任务状态未能同步")

        def run_request(self):
            self._project_audit = None
            path = ''
            try:
                if platform.runtime_mode == 'local' and (
                    not LOOPBACK_HOST.fullmatch(self.headers.get('Host', ''))
                    or any(header in self.headers for header in PROXY_HEADERS)
                ):
                    return self.reply({'error': '本机联合调试入口仅接受直接回环访问'}, 403)
                path = urlsplit(self.path).path
                if path in {'/platform.js','/platform.css'} and self.command=='GET':
                    return self.reply((platform.root/'web'/path[1:]).read_bytes(), mime='text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8')
                if path == '/api/platform/login-options' and self.command == 'GET':
                    commercial = platform.stores.get('commercial')
                    return self.reply({'realms': ['internal','commercial'] if os.environ.get('ANSHE_TEST_ROUTER')=='1' else list(platform.stores), 'setup': platform.pending_setup(),
                                       'registration_enabled': bool(commercial and commercial.registration_enabled())})
                if path.startswith(CUSTOMER_API + '/'):
                    target = path[len(CUSTOMER_API):]
                    if ('commercial' not in platform.stores
                            or target not in CUSTOMER_METHODS.get(self.command, ())):
                        return self.reply({'error': '此入口不提供该接口'}, 404)
                    auth = self.headers.get_all('Authorization', [])
                    if len(auth) != 1 or not re.fullmatch(r'Bearer api_[A-Za-z0-9_-]{43}', auth[0]):
                        return self.reply({'error': '请使用商用 API 密钥'}, 401,
                                          headers={'WWW-Authenticate': 'Bearer'})
                    body = self.body(2_000_000) if self.command == 'POST' else None
                    query = urlsplit(self.path).query
                    return self.proxy(platform.library('commercial'), target + ('?' + query if query else ''),
                                      body, {'Authorization': auth[0], 'X-Forwarded-For': self.remote_ip(),
                                             'X-Anshe-Customer-API': '1'})
                if path in ('/api/recovery/request', '/api/recovery/reset') and self.command == 'POST':
                    values = self.input_json(16_000)
                    realm = values.get('realm')
                    selected = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get('realm')
                    if (not isinstance(realm, str) or realm not in platform.stores
                            or (selected is not None and selected != [realm])):
                        raise ValueError('请核对账号类型')
                    return self.proxy(platform.library(realm), path, json.dumps(values, ensure_ascii=False).encode(),
                                      {'X-Forwarded-For': self.remote_ip()})
                if path == '/api/register' and self.command == 'POST':
                    commercial = platform.stores.get('commercial')
                    if not commercial or not commercial.registration_enabled():
                        return self.reply({'error': '当前入口未开放订阅注册'}, 404)
                    body = self.body(16_000)
                    return self.proxy(platform.library('commercial'), path, body,
                                      {'X-Forwarded-For': self.remote_ip()})
                if path in ('/api/login', '/api/platform/setup') and self.command == 'POST':
                    values = self.input_json(16_000)
                    device = self.headers.get('User-Agent', '')
                    if path == '/api/platform/setup':
                        if (platform.runtime_mode != 'local' or self.client_address[0] != '127.0.0.1'
                                or self.headers.get('Origin') != 'http://' + self.headers.get('Host', '')
                                or self.headers.get_content_type() != 'application/json'):
                            raise Forbidden('仅允许通过本机启动器首次设置')
                        values = platform.setup_owner(values, self.remote_ip(), device)
                    sid = platform.login(values, self.remote_ip(), device)
                    secure = '; Secure' if os.environ.get('COOKIE_SECURE')=='1' else ''
                    return self.reply({'ok': True}, headers={'Set-Cookie': f'{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800{secure}'})
                if path == '/api/platform/report-evidence' and self.command=='POST':
                    entry = platform.report_entry(self.headers.get('X-Report-Worker', '').encode('latin-1'))
                    store = platform.stores[entry["realm"]]
                    with store.request_context(*entry.get("origin", (self.remote_ip(), "report-worker"))):
                        return self.reply(platform.evidence(entry, self.input_json(16_000)))
                if path in ('/api/payment/notify', '/api/payment/wechat/notify') and self.command=='POST':
                    if 'commercial' not in platform.stores:
                        return self.reply({'error': '支付接口仅在商用域启用'}, 404)
                    extra = {'X-Forwarded-For': self.remote_ip()}
                    if path == '/api/payment/wechat/notify':
                        for key in ('Wechatpay-Serial','Wechatpay-Signature','Wechatpay-Timestamp',
                                    'Wechatpay-Nonce','Wechatpay-Signature-Type'):
                            if key in self.headers:
                                if len(self.headers.get_all(key)) != 1:
                                    raise ValueError('重复支付通知头')
                                extra[key] = self.headers[key]
                    body = self.body(64_000)
                    return self.proxy(platform.library('commercial'), path, body, extra)
                is_library = path.startswith('/workspace/library/')
                is_static = self.command=='GET' and not path.startswith(('/api/','/workspace/'))
                if is_static:
                    web_root = (platform.root/'web').resolve()
                    asset = (web_root / ('index.html' if path == '/' else path.lstrip('/'))).resolve()
                    if not asset.is_relative_to(web_root) or asset.suffix not in {'.html','.js','.css','.svg','.ttf','.otf','.woff2','.webmanifest','.png','.ico'} or not asset.is_file():
                        return self.reply({'error':'页面不存在'},404)
                    raw = asset.read_bytes()
                    if path == '/':
                        raw = raw.replace(b'</head>', b'<link rel="stylesheet" href="/platform.css"><script src="/registration.js" defer></script><script src="/platform.js" defer></script></head>')
                    return self.reply(raw, mime=mimetypes.guess_type(asset)[0] or 'application/octet-stream')
                entry = platform.session(self.headers.get('Cookie',''))
                if not is_library:
                    action = "project_view" if self.command == "GET" else "project_change"
                    if "/download/" in path:
                        action = "report_export"
                    elif path.endswith("/knowledge-qa"):
                        action = "project_qa"
                    elif path.endswith("/preview"):
                        action = "project_preview"
                    # Paths identify projects and operations. Never record bodies, cookies or query text.
                    self._project_audit = (platform.stores[entry["realm"]], entry["user"]["id"],
                                           action, self.command + " " + path[:300])
                if path == '/api/platform/isolation' and self.command == 'GET':
                    return self.reply(platform.storage_isolation(entry))
                if path == '/api/platform/security-center' and self.command == 'GET':
                    platform.report_access(entry)
                    return self.reply(centers.security_center(platform, entry))
                if path == '/api/platform/me' and self.command == 'GET':
                    user = entry['user']
                    store = platform.stores[entry['realm']]
                    return self.reply({'name': user['name'], 'id': user['id'], 'role': user['role'], 'department': user.get('department',''), 'realm': entry['realm'], 'username': user.get('username'),
                        'report_access': store.workspace_access(user), 'free_tier': store.free_customer(user),
                        'legacy_workspace': entry['realm']=='internal' and user['id']==platform.owners['internal']})
                if path == '/api/logout' and self.command=='POST':
                    self.body(16_000)
                    store = platform.stores[entry['realm']]
                    with store.request_context(self.remote_ip(), self.headers.get('User-Agent', '')):
                        store.logout(entry['user'], entry['token'])
                    entry['expires'] = 0
                    with platform.lock:
                        for sid in [sid for sid,v in platform.sessions.items() if v is entry]:
                            platform.sessions.pop(sid,None)
                    return self.reply({'ok':True}, headers={'Set-Cookie':f'{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
                if is_library:
                    target = self.path.removeprefix('/workspace/library')
                    if urlsplit(target).path in ('/api/recovery/request', '/api/recovery/reset'):
                        return self.reply({'error': '请从登录页找回密码'}, 404)
                    if urlsplit(target).path == '/api/register':
                        return self.reply({'error': '请从登录页注册订阅账号'}, 404)
                    is_upload = self.command == 'POST' and path in {
                        '/workspace/library/api/upload', '/workspace/library/api/bulk-update'
                    }
                    if is_upload:
                        platform.stores[entry['realm']].auth(entry['token'])
                    is_video = path == "/workspace/library/api/upload-video" and self.command == "POST"
                    if is_video:
                        if entry["realm"] != "internal":
                            raise Forbidden("商用法规库不接收内部视频")
                        department = parse_qs(urlsplit(target).query).get("department", [""])[0]
                        platform.stores["internal"].admin(entry["user"], department)
                    maximum = VIDEO_LIMIT if is_video else 280_000_000 if is_upload else 2_000_000
                    body = self.body(maximum, stream=is_video) if self.command == 'POST' else None
                    def embed(raw):
                        if path == '/workspace/library/':
                            raw = raw.replace(b'href="/console.css"', b'href="console.css"').replace(b'src="/console.js"', b'src="console.js"').replace(b'src="/assets/', b'src="assets/')
                        return raw
                    return self.proxy(platform.library(entry['realm']), target, body,
                        {'Authorization':'Bearer '+entry['token'], 'X-Forwarded-For':self.remote_ip()}, embed)
                platform.report_access(entry)
                if platform.stores[entry['realm']].free_customer(entry['user']):
                    export = self.command == 'GET' and re.fullmatch(r'/api/projects/[a-f0-9]{24}/download/.*', path)
                    question = self.command == 'POST' and re.fullmatch(r'/api/projects/[a-f0-9]{24}/knowledge-qa', path)
                    if export or question:
                        return self.reply({'error': '导出文件需要开通订阅' if export else '知识问答需要开通订阅',
                                           'code': 'subscription_required'}, 402)
                if path.startswith('/api/platform/project-'):
                    user = entry['user']
                    root = platform.workspace(entry['realm'], user['id'])
                    if path == '/api/platform/project-center' and self.command == 'GET':
                        return self.reply(centers.project_center(root, platform.transfer_session))
                    m = re.fullmatch(r'/api/platform/project-file/([a-f0-9]{24})/([a-f0-9]{16})/(share|preview|preview-status|page|video|frame-text|video-match)', path)
                    if not m or self.command != ('POST' if m[3] in ('share', 'video-match') else 'GET'):
                        return self.reply({'error':'接口不存在'}, 404)
                    store = platform.stores[entry['realm']]
                    params = self.input_json(4000) if self.command == 'POST' else {
                        k:v[0] for k,v in parse_qs(urlsplit(self.path).query).items()}
                    if m[3] == "share":
                        self.start_transfer(entry, m[1], "share")
                    with store.request_context(self.remote_ip(), self.headers.get('User-Agent', '')):
                        result = centers.project_file(root, *m.groups(), user, store, params)
                    if isinstance(result, tuple):
                        return self.reply(result[0], mime=result[1], headers=result[2])
                    return self.reply(result)
                if path == '/api/knowledge/discover' and entry['user']['role'] != 'superadmin':
                    raise Forbidden('仅主管理员可以联网查找入库候选')
                if self.command == 'POST' and path.startswith('/api/settings/') and deployed_qa.enabled():
                    raise Forbidden(deployed_qa.LOCKED)
                if self.command == 'POST' and (path.startswith('/api/settings/') or path.endswith(('/geocode','/map'))):
                    if entry['realm'] != 'internal' or entry['user']['id'] != platform.owners['internal']:
                        raise Forbidden('此配置由平台管理员维护')
                # Canonical knowledge is maintained in one center. Old write
                # endpoints are closed rather than silently maintaining two DBs.
                if self.command=='POST' and path.startswith('/api/knowledge'):
                    return self.reply({'error':'知识维护已统一到左侧“资料与知识中心”，请在那里上传、审核和授权。'},409)
                maximum = 4_000_000
                if self.command == "POST" and (match := REPORT_UPLOAD.fullmatch(path)):
                    self.start_transfer(entry, path.split("/")[3], "upload-file" if match[1]=="upload" else "template-upload")
                    name = parse_qs(urlsplit(self.path).query).get("name", [""])[0]
                    maximum = (VIDEO_LIMIT if Path(name).suffix.lower() in VIDEO else PROJECT_FILE_LIMIT
                               ) if match[1] == 'upload' else 20_000_000
                body = self.body(maximum, stream=maximum == VIDEO_LIMIT) if self.command == 'POST' else None
                worker = platform.worker(entry)
                return self.proxy(worker['port'], self.path, body, {'X-Report-Worker':worker['secret']})
            except Forbidden as exc:
                status = 401 if not self.headers.get('Cookie') or str(exc).startswith(('请登录','请重新登录','鉴权')) else 403
                self.reply({'error':str(exc), 'login_required':status==401}, status)
            except LoginRateLimited as exc:
                self.reply({'error': str(exc)}, 429, headers={'Retry-After': '300'})
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                self.reply({'error':str(exc)[:300]},400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except TimeoutError:
                self.close_connection = True
                self.reply({'error': '等待请求或后台响应超时，请查看处理进度。'}, 504)
            except Exception:
                logging.exception('综合平台请求失败，路径：%s', path)
                self.reply({'error':'平台处理未完成，请查看启动日志；项目资料和已有版本保留。'},500)
            finally:
                if getattr(self, "_transfer", None):
                    self.finish_transfer(500, {"error":"传输中断"})
    return Handler


def main():
    parser = argparse.ArgumentParser(description='安设智编综合报告平台')
    parser.add_argument('--port',type=int,default=int(os.environ.get('APP_PORT','8765')))
    parser.add_argument('--host',default=os.environ.get('APP_HOST','127.0.0.1'))
    parser.add_argument('--realm', choices=['local', 'internal', 'commercial'],
                        default=os.environ.get('AN_SHE_REALM', 'local'))
    parser.add_argument('--enterprise-home', type=Path, default=os.environ.get('ENTERPRISE_HOME'))
    parser.add_argument('--report-data', type=Path, default=os.environ.get('DATA_DIR'))
    args = parser.parse_args()
    if args.realm == 'local' and os.environ.get('COOKIE_SECURE') == '1':
        parser.error('HTTPS部署应指定单一 --realm，不能公开本机联合调试入口')
    if args.host != '127.0.0.1':
        parser.error('综合平台监听本机地址，外部入口由部署网关提供')
    model_root = Path(os.environ.get('ENTERPRISE_MODELS_DIR', ROOT / '.enterprise/models'))
    os.environ.setdefault('SAFETY_OCR_MODELS_DIR', str(model_root / 'rapidocr'))
    os.environ.setdefault('FASTEMBED_CACHE_PATH', str(model_root / 'embeddings'))
    os.environ['SAFETY_LOCAL_EMBEDDINGS_ONLY'] = '1'
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'
    platform = Platform(home=args.enterprise_home, legacy_data=args.report_data, realm=args.realm)
    server = PlatformHTTPServer((args.host,args.port),make_handler(platform))
    server.daemon_threads = True
    platform.base_url = f'http://127.0.0.1:{server.server_port}'
    stopping = False
    def stop(*_):
        nonlocal stopping
        if not stopping:
            stopping=True
            raise KeyboardInterrupt
    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    print(f'安设智编综合平台 http://{args.host}:{args.port}；报告、知识、账号与订阅统一入口',flush=True)
    try:
        # A subscribed realm needs its scheduler even before the first browser login.
        for realm, store in platform.stores.items():
            with store.connect() as db:
                enabled = db.execute("SELECT 1 FROM feeds WHERE enabled=1 LIMIT 1").fetchone()
            if enabled:
                platform.library(realm)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        platform.close()


if __name__=='__main__':
    main()
