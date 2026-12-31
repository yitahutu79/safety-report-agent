"""Isolated enterprise realm. No imports of legacy DATA/settings or cross-realm routes."""

from __future__ import annotations
from datetime import date, datetime, timezone, timedelta
import re
import unicodedata
from contextvars import ContextVar
import base64, contextlib, hashlib, hmac, ipaddress, json, os, secrets, sqlite3, threading, time
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from .enterprise_security import Forbidden
from .enterprise_accounts import AccountsMixin, install_schema
from .enterprise_library import LibraryMixin
from .enterprise_billing import BillingMixin, install_billing
from .enterprise_regulations import RegulationsMixin, install_regulations

_origin = ContextVar("audit_origin", default=("", ""))

MODES = {"deny", "preview", "download", "qa"}
ROLES = {"superadmin", "department_admin", "employee", "customer"}


def private_model_url(url):
    p = urlsplit(url)
    if (
        p.scheme not in {"http", "https"}
        or p.username
        or p.password
        or p.query
        or p.fragment
    ):
        raise ValueError("模型地址必须为无凭据的内网HTTP(S)地址")
    host = p.hostname
    if host == "localhost":
        host = "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("模型必须使用固定内网IP，禁止公有服务及DNS重绑定")
    networks = [
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::1/128",
        "fc00::/7",
    ]
    if not any(ip in ipaddress.ip_network(n) for n in networks):
        raise ValueError("禁止发送到公有模型")
    return url.rstrip("/")


class EnterpriseStore(AccountsMixin, LibraryMixin, BillingMixin, RegulationsMixin):
    def __init__(self, root, realm, key):
        if realm not in {"internal", "commercial"}:
            raise ValueError("必须固定选择内部或商用部署域")
        if len(key) != 32:
            raise ValueError("需要独立的32字节AES256密钥")
        self.root = Path(root).resolve()
        self.realm = realm
        self.cipher = AESGCM(key)
        self._blob_algorithm = algorithms.AES(key)
        self.audit_key = hashlib.sha256(key + b":audit-integrity").digest()
        self.lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        marker = self.root / "realm.json"
        identity = {"realm": realm, "key_fingerprint": hashlib.sha256(key).hexdigest()}
        try:
            with marker.open("x") as f:
                json.dump(identity, f)
        except FileExistsError:
            if json.loads(marker.read_text()) != identity:
                raise ValueError("目录已绑定其他部署域或加密密钥，禁止混用")
        self.blobs = self.root / "encrypted-files"
        self.blobs.mkdir(exist_ok=True)
        self.index = self.root / "vector-index"
        self.index.mkdir(exist_ok=True)
        self.db = self.root / "catalog.sqlite3"
        with self.connect() as c:
            c.executescript("""
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,name TEXT NOT NULL,role TEXT NOT NULL,department TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,disabled INTEGER DEFAULT 0,expires REAL NOT NULL,plan TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,name TEXT NOT NULL,department TEXT NOT NULL,classification TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'draft',current_revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS revisions(document_id TEXT NOT NULL,revision INTEGER NOT NULL,blob TEXT NOT NULL,sha256 TEXT NOT NULL,body BLOB NOT NULL,created REAL NOT NULL,PRIMARY KEY(document_id,revision));
CREATE TABLE IF NOT EXISTS document_metadata(document_id TEXT NOT NULL,revision INTEGER NOT NULL,body BLOB NOT NULL,PRIMARY KEY(document_id,revision));
CREATE TABLE IF NOT EXISTS grants(document_id TEXT NOT NULL,user_id TEXT NOT NULL,mode TEXT NOT NULL,PRIMARY KEY(document_id,user_id));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,target TEXT NOT NULL,outcome TEXT NOT NULL,ip TEXT NOT NULL,device TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,name TEXT NOT NULL,price_cents INTEGER NOT NULL,days INTEGER NOT NULL);
""")
        os.chmod(self.db, 0o600)
        install_schema(self)
        install_billing(self)
        install_regulations(self)
        with self.lock, self.connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS audit_seals(audit_id INTEGER PRIMARY KEY,previous TEXT NOT NULL,digest TEXT NOT NULL)"
            )
            # Existing logs get a migration baseline, not a claim of prior tamper protection.
            missing = c.execute(
                "SELECT * FROM audit WHERE id NOT IN (SELECT audit_id FROM audit_seals) ORDER BY id"
            ).fetchall()
            tip = c.execute(
                "SELECT digest FROM audit_seals ORDER BY audit_id DESC LIMIT 1"
            ).fetchone()
            previous = tip[0] if tip else "0" * 64
            for row in missing:
                digest = self.audit_digest(dict(row), previous)
                c.execute(
                    "INSERT INTO audit_seals VALUES(?,?,?)",
                    (row["id"], previous, digest),
                )
                previous = digest

    @contextlib.contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=20)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys=ON")
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def seal(self, content, aad):
        nonce = secrets.token_bytes(12)
        return nonce + self.cipher.encrypt(nonce, content, aad.encode())

    def open(self, content, aad):
        return self.cipher.decrypt(content[:12], content[12:], aad.encode())

    def _write_original(self, target, raw, aad):
        """Stream large originals in the same nonce | ciphertext | tag format as seal()."""
        block_size = 1024 * 1024
        if not isinstance(raw, Path) and len(raw) <= block_size:
            target.write_bytes(self.seal(raw, aad))
            return hashlib.sha256(raw).hexdigest()
        nonce = secrets.token_bytes(12)
        writer = Cipher(self._blob_algorithm, modes.GCM(nonce)).encryptor()
        writer.authenticate_additional_data(aad.encode())
        digest = hashlib.sha256()
        with contextlib.ExitStack() as stack:
            if isinstance(raw, Path):
                source = stack.enter_context(raw.open("rb"))
                blocks = iter(lambda: source.read(block_size), b"")
            else:
                view = memoryview(raw)
                blocks = (view[i:i + block_size] for i in range(0, len(view), block_size))
            stream = stack.enter_context(target.open("xb"))
            try:
                stream.write(nonce)
                for block in blocks:
                    digest.update(block)
                    stream.write(writer.update(block))
                stream.write(writer.finalize())
                stream.write(writer.tag)
            except BaseException:
                stream.close()
                target.unlink(missing_ok=True)
                raise
        return digest.hexdigest()

    def _decrypt_original(self, blob, aad, destination):
        """Use only a private temporary sink. Do not read it until authentication completes."""
        with (self.blobs / blob).open("rb") as source:
            size = source.seek(0, os.SEEK_END)
            if size < 28:
                raise ValueError("原件不完整")
            source.seek(-16, os.SEEK_END)
            tag = source.read(16)
            source.seek(0)
            reader = Cipher(self._blob_algorithm, modes.GCM(source.read(12), tag)).decryptor()
            reader.authenticate_additional_data(aad.encode())
            remaining = size - 28
            while remaining:
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    raise ValueError("原件不完整")
                remaining -= len(block)
                destination.write(reader.update(block))
            destination.write(reader.finalize())

    def original_bytes(self, blob, aad):
        if (self.blobs / blob).stat().st_size <= 4 * 1024 * 1024:
            return self.open((self.blobs / blob).read_bytes(), aad)
        import tempfile
        with tempfile.TemporaryFile() as output:
            self._decrypt_original(blob, aad, output)
            output.seek(0)
            return output.read()

    @contextlib.contextmanager
    def request_context(self, ip, device):
        token = _origin.set((ip, device))
        try:
            yield
        finally:
            _origin.reset(token)

    def audit(self, actor, action, target="", outcome="ok", ip="", device=""):
        origin_ip, agent = _origin.get()
        ip, device = ip or origin_ip, device or agent
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            cursor = c.execute(
                "INSERT INTO audit(at,actor,action,target,outcome,ip,device) VALUES(?,?,?,?,?,?,?)",
                (time.time(), actor, action, target, outcome, ip[:100], device[:300]),
            )
            row = dict(
                c.execute(
                    "SELECT * FROM audit WHERE id=?", (cursor.lastrowid,)
                ).fetchone()
            )
            tip = c.execute(
                "SELECT digest FROM audit_seals ORDER BY audit_id DESC LIMIT 1"
            ).fetchone()
            previous = tip[0] if tip else "0" * 64
            c.execute(
                "INSERT INTO audit_seals VALUES(?,?,?)",
                (row["id"], previous, self.audit_digest(row, previous)),
            )

    def audit_digest(self, row, previous):
        return hmac.new(
            self.audit_key,
            (
                previous
                + json.dumps(
                    row, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
            ).encode(),
            hashlib.sha256,
        ).hexdigest()

    def verify_audit(self, u):
        self.admin(u)
        previous = "0" * 64
        count = 0
        with self.connect() as c:
            c.execute("BEGIN")
            rows = c.execute("SELECT * FROM audit ORDER BY id").fetchall()
            seals = {
                r["audit_id"]: dict(r) for r in c.execute("SELECT * FROM audit_seals")
            }
        for row in rows:
            r = seals.get(row["id"])
            if (
                not r
                or r["previous"] != previous
                or not hmac.compare_digest(
                    r["digest"], self.audit_digest(dict(row), previous)
                )
            ):
                return {"valid": False, "first_invalid": row["id"], "checked": count}
            previous = r["digest"]
            count += 1
        return {"valid": len(seals) == count, "checked": count, "tip": previous}

    def bootstrap(self):
        with self.lock, self.connect() as c:
            if c.execute("SELECT 1 FROM users").fetchone():
                raise ValueError("已有账号，禁止重复初始化")
            return self._create_user(c, "主管理员", "superadmin", "", 0, "")

    def _create_user(self, c, name, role, department, expires, plan):
        if not isinstance(department, str) or len(department) > 120:
            raise ValueError("部门名称应在120字以内")
        if role == "department_admin" and not department.strip():
            raise ValueError("部门管理员必须指定部门")
        if role not in ROLES:
            raise ValueError("角色无效")
        if self.realm == "commercial" and role not in {"superadmin", "customer"}:
            raise ValueError("商用域不允许员工角色")
        if self.realm == "internal" and role == "customer":
            raise ValueError("内部域不允许客户账号")
        if role == "customer" and expires <= time.time():
            raise ValueError("客户必须设置未来到期时间")
        token = secrets.token_urlsafe(32)
        uid = secrets.token_hex(16)
        c.execute(
            "INSERT INTO users(id,name,role,department,token_hash,expires,plan) VALUES(?,?,?,?,?,?,?)",
            (
                uid,
                name[:120],
                role,
                department[:120],
                hashlib.sha256(token.encode()).hexdigest(),
                expires,
                plan,
            ),
        )
        return {"id": uid, "token": token}

    def auth(self, token, allow_expired=False):
        if not token or len(token) > 200:
            raise Forbidden("鉴权失败")
        digest = hashlib.sha256(token.encode()).hexdigest()
        scopes = None
        with self.connect() as c:
            if token.startswith("session_"):
                session = c.execute(
                    "SELECT user_id FROM sessions WHERE token_hash=? AND expires>?",
                    (digest, time.time()),
                ).fetchone()
                r = (
                    c.execute(
                        "SELECT * FROM users WHERE id=?", (session["user_id"],)
                    ).fetchone()
                    if session
                    else None
                )
            elif token.startswith("api_"):
                key = c.execute(
                    "SELECT * FROM api_keys WHERE token_hash=? AND disabled=0 AND expires>?",
                    (digest, time.time()),
                ).fetchone()
                r = (
                    c.execute(
                        "SELECT * FROM users WHERE id=?", (key["user_id"],)
                    ).fetchone()
                    if key
                    else None
                )
                scopes = json.loads(key["scopes"]) if key else []
            else:
                r = c.execute(
                    "SELECT * FROM users WHERE token_hash=?", (digest,)
                ).fetchone()
            if (
                not r
                or r["disabled"]
                or (not allow_expired and r["expires"] and r["expires"] <= time.time()
                    and not self.free_customer(r))
            ):
                raise Forbidden("账号无效、已禁用或已到期")
            result = dict(r)
            if r["parent_id"]:
                parent = c.execute(
                    """SELECT u.disabled, u.expires, u.role, u.plan, s.expires AS paid_until
                       FROM users u LEFT JOIN subscriptions s ON s.user_id=u.id
                       WHERE u.id=?""", (r["parent_id"],)
                ).fetchone()
                if (
                    not parent
                    or parent["disabled"]
                    or (parent["expires"] and parent["expires"] <= time.time())
                    or (parent["role"] == "customer" and (parent["paid_until"] or 0) <= time.time())
                ):
                    raise Forbidden("主账号已停用或到期")
                if parent["role"] == "customer":
                    result["expires"] = min(
                        expiry for expiry in (r["expires"], parent["expires"], parent["paid_until"])
                        if expiry
                    )
                    result["plan"] = parent["plan"]
        result.pop("password", None)
        result.pop("token_hash", None)
        if result["role"] == "department_admin" and not result["department"].strip():
            raise Forbidden("请主账户先指定管理部门")
        result["_scopes"] = scopes
        return result

    def admin(self, u, department=None):
        if u["role"] == "superadmin":
            return
        if (
            u["role"] == "department_admin"
            and u["department"].strip()
            and u["department"] == department
        ):
            return
        raise Forbidden("管理权限不足")

    def create_user(self, u, **v):
        if u["role"] == "department_admin":
            if v["role"] != "employee" or v.get("department", "") != u["department"]:
                raise Forbidden("部门管理员只能新建本部门员工")
        else:
            self.admin(u)
        username = v.get("username")
        digest = None
        if username is not None:
            from .enterprise_security import password_hash

            if not isinstance(username, str) or not 2 <= len(username.strip()) <= 80:
                raise ValueError("登录名需2—80字")
            digest = password_hash(v.get("password"))
        try:
            with self.connect() as c:
                r = self._create_user(
                    c,
                    v["name"],
                    v["role"],
                    v.get("department", ""),
                    float(v.get("expires", 0)),
                    v.get("plan", ""),
                )
                if username is not None:
                    c.execute(
                        "UPDATE users SET username=?,password=?,token_hash=? WHERE id=?",
                        (
                            username.strip(),
                            digest,
                            hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                            r["id"],
                        ),
                    )
                    r.pop("token", None)
        except sqlite3.IntegrityError as e:
            raise ValueError("登录名已使用或账号信息无效") from e
        self.audit(u["id"], "user_create", r["id"])
        return r

    def set_account(self, u, uid, disabled=None, expires=None):
        if u["role"] == "department_admin":
            with self.connect() as c:
                target = c.execute(
                    "SELECT role,department FROM users WHERE id=?", (uid,)
                ).fetchone()
            if (
                not target
                or target["role"] != "employee"
                or target["department"] != u["department"]
            ):
                raise Forbidden("不能更改此账号")
        else:
            self.admin(u)
        if uid == u["id"] and disabled:
            raise ValueError("不能禁用自己")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            current = c.execute(
                "SELECT archived_at,offboarded_at,org_id,disabled,expires FROM users WHERE id=?",
                (uid,),
            ).fetchone()
            if not current or current["archived_at"]:
                raise Forbidden("不能修改已归档或不存在的账号")
            if current["offboarded_at"] and (disabled is not False or expires is not None):
                raise Forbidden("离职账号只可归档或恢复为空账号")
            if current["org_id"]:
                now = time.time()
                until = current["expires"] if expires is None else float(expires)
                inactive = current["disabled"] or (current["expires"] and current["expires"] <= now)
                enabled = not (current["disabled"] if disabled is None else disabled)
                if inactive and enabled and (not until or until > now):
                    self._available_member_slot(c, current["org_id"], now, u)
            if disabled is not None:
                c.execute("UPDATE users SET disabled=?,offboarded_at=0 WHERE id=?", (int(bool(disabled)), uid))
                if disabled:
                    c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            if expires is not None:
                c.execute(
                    "UPDATE users SET expires=? WHERE id=?", (float(expires), uid)
                )
        action = "account_update" if disabled is None else ("account_disable" if disabled else "account_enable")
        self.audit(u["id"], action, uid)

    @property
    def allowed_classifications(self):
        return ("internal", "public_regulation") if self.realm == "internal" else ("public_regulation",)

    def mode(self, u, d):
        with self.connect() as c:
            deleted = c.execute(
                "SELECT deleted FROM document_details WHERE document_id=?", (d["id"],)
            ).fetchone()
        if deleted and deleted[0]:
            return "deny"
        if d["classification"] not in self.allowed_classifications:
            return "deny"
        if not self.free_customer(u) and not self.entitlement(u, d):
            return "deny"
        if u["role"] == "superadmin":
            return "download"
        if u["role"] == "department_admin":
            return "download" if u["department"].strip() and u["department"] == d["department"] else "deny"
        if d["status"] != "approved":
            return "deny"
        with self.connect() as c:
            r = c.execute(
                "SELECT mode FROM grants WHERE document_id=? AND user_id=?",
                (d["id"], u["id"]),
            ).fetchone()
        if r:
            return r["mode"]
        if self.realm == "commercial" and u["role"] == "customer":
            return "download"
        return "deny"

    def can_read_text(self, u, d):
        # Text, diffs and reusable evidence are equivalent to an original download.
        return (self.mode(u, d) == "download" and not self.free_customer(u)
                and (u.get("_scopes") is None or "download" in u["_scopes"])
                and self.entitlement(u, operation="download"))

    def can_reuse(self, u, d, report=False):
        # The free commercial editor may still cite official public sources.
        # An explicit preview-only grant never permits reuse, even on public files.
        if (report and self.realm == "commercial" and d["classification"] == "public_regulation"
                and self.free_customer(u) and u.get("_scopes") is None):
            return self.mode(u, d) == "download"
        return self.can_read_text(u, d)

    def document(self, did):
        with self.connect() as c:
            d = c.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
        if not d:
            raise Forbidden("资料不可访问")
        with self.connect() as c:
            deleted = c.execute(
                "SELECT deleted FROM document_details WHERE document_id=?", (did,)
            ).fetchone()
        if deleted and deleted[0]:
            raise Forbidden("资料不可访问")
        return dict(d)

    def grant(self, u, did, uid, mode):
        if mode not in MODES:
            raise ValueError("权限无效")
        d = self.document(did)
        self.admin(u, d["department"])
        with self.connect() as c:
            target = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not target or target["disabled"] or target["role"] not in {"employee", "customer"}:
                raise Forbidden("只能为员工或客户设置文件权限")
            if (
                u["role"] == "department_admin"
                and target["department"] != u["department"]
            ):
                raise Forbidden("禁止跨部门授权")
            c.execute("INSERT OR REPLACE INTO grants VALUES(?,?,?)", (did, uid, mode))
        self.audit(u["id"], "grant", did + ":" + uid + ":" + mode)

    def public_attestation(self, raw, url):
        # Only trusted server-side fetch code calls this; HTTP clients cannot mint it.
        message = "official-source:" + str(url) + ":" + hashlib.sha256(raw).hexdigest()
        return hmac.new(self.audit_key, message.encode(), hashlib.sha256).hexdigest()

    def ingest(
        self,
        u,
        name,
        raw,
        chunks,
        department="",
        classification="internal",
        did=None,
        metadata=None,
    ):
        self.admin(u, department)
        if classification not in {"internal", "public_regulation"}:
            raise ValueError("资料密级无效")
        if classification not in self.allowed_classifications:
            raise Forbidden("商用域只接受公开法规标准")
        if not name or Path(name).name != name or len(name) > 200:
            raise ValueError("文件名无效")
        metadata = {**(metadata or {}), "original_name": name}
        if classification == "public_regulation":
            from .enterprise_regulations import interpretation, publication_dates, standards_portal

            if standards_portal(str(metadata.get("source_url") or "")):
                raise ValueError("标准目录与信息页只作为来源线索；请提供依法可使用的标准正文及其正文来源")

            text = "\n".join(c.get("text", "") for c in chunks)
            analysis = interpretation(text, chunks)
            if not metadata.get("snapshot_id") and not metadata.get("effective_from"):
                publication_dates(analysis, text)
            metadata = {**analysis, **metadata}
            for key in ("guide_version", "industry_tags", "scope_clauses", "scenarios", "mandatory_clauses",
                        "risk_prompts", "emergency_matches", "compliance_checks"):
                metadata[key] = analysis[key]
        if classification == "public_regulation" and self.realm == "commercial":
            source = urlsplit(str(metadata.get("source_url", "")))
            if (
                source.scheme != "https"
                or not source.hostname
                or not source.hostname.endswith(".gov.cn")
                or source.username
                or source.password
            ):
                raise ValueError(
                    "商用法规入库必须提供白名单内HTTPS政府来源；其他来源需先扩充经审定的白名单"
                )
            if not hmac.compare_digest(
                str(metadata.get("source_attestation", "")),
                self.public_attestation(raw, metadata.get("source_url", "")),
            ):
                raise Forbidden(
                    "商用资料必须经服务端核对官方来源，禁止仅填写网址后发布任意上传内容"
                )
        if did:
            old = self.document(did)
            self.admin(u, old["department"])
            if (
                old["department"] != department
                or old["classification"] != classification
            ):
                raise Forbidden("版本不能更改资料归属")
        did = did or secrets.token_hex(16)
        with self.lock, self.connect() as c:
            old = c.execute(
                "SELECT current_revision FROM documents WHERE id=?", (did,)
            ).fetchone()
            revision = old[0] + 1 if old else 1
            aad = f"{self.realm}:{did}:{revision}"
            blob = secrets.token_hex(24) + ".aesgcm"
            original_digest = self._write_original(self.blobs / blob, raw, aad)
            os.chmod(self.blobs / blob, 0o600)
            body = self.seal(json.dumps(chunks, ensure_ascii=False).encode(), aad)
            c.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?)",
                (
                    did,
                    revision,
                    blob,
                    original_digest,
                    body,
                    time.time(),
                ),
            )
            c.execute(
                "INSERT OR REPLACE INTO document_metadata VALUES(?,?,?)",
                (
                    did,
                    revision,
                    self.seal(
                        json.dumps(metadata, ensure_ascii=False).encode(),
                        self.realm + ":metadata:" + did + ":" + str(revision),
                    ),
                ),
            )
            c.execute(
                "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?,?)",
                (did, name, department, classification, "draft", revision),
            )
        self.audit(u["id"], "ingest", did)
        return {"id": did, "revision": revision, "status": "draft"}

    def approve(self, u, did):
        d = self.document(did)
        self.admin(u, d["department"])
        with self.connect() as c:
            c.execute("UPDATE documents SET status='approved' WHERE id=?", (did,))
        self.audit(u["id"], "approve", did)

    def catalog(self, u):
        with self.connect() as c:
            rows = [dict(x) for x in c.execute("SELECT * FROM documents")]
        free = self.free_customer(u)
        visible = []
        for d in rows:
            permission = self.mode(u, d)
            if permission not in {"preview", "download"}:
                continue
            if free and permission == "download":
                d["download_requires_subscription"] = True
                permission = "preview"
            visible.append({**d, "permission": permission})
        return visible

    def revision(self, u, did, number=None, download=False):
        d = self.document(did)
        if download and not self.entitlement(u, operation="download"):
            raise Forbidden("套餐下载额度不足或已到期")
        if not self.can_read_text(u, d):
            raise Forbidden("资料不可访问")
        number = int(number or d["current_revision"])
        with self.connect() as c:
            r = c.execute(
                "SELECT * FROM revisions WHERE document_id=? AND revision=?",
                (did, number),
            ).fetchone()
        if not r:
            raise Forbidden("资料不可访问")
        aad = f"{self.realm}:{did}:{number}"
        content = (
            self.original_bytes(r["blob"], aad)
            if download
            else json.loads(self.open(r["body"], aad))
        )
        self.audit(u["id"], "download" if download else "preview", f"{did}:v{number}")
        return content

    def history(self, u, did):
        d = self.document(did)
        if not self.can_read_text(u, d):
            raise Forbidden("资料不可访问")
        self.audit(u["id"], "history", did)
        with self.connect() as c:
            return [
                dict(x)
                for x in c.execute(
                    "SELECT revision,sha256,created FROM revisions WHERE document_id=? ORDER BY revision DESC",
                    (did,),
                )
            ]

    def rollback(self, u, did, number):
        d = self.document(did)
        self.admin(u, d["department"])
        raw = self.revision(u, did, number, True)
        chunks = self.revision(u, did, number)
        with self.connect() as c:
            r = c.execute(
                "SELECT body FROM document_metadata WHERE document_id=? AND revision=?",
                (did, int(number)),
            ).fetchone()
        metadata = (
            json.loads(
                self.open(r[0], self.realm + ":metadata:" + did + ":" + str(number))
            )
            if r
            else {}
        )
        # Restoring a file cannot undo official withdrawal of the same edition.
        if d["classification"] == "public_regulation":
            current = self.document_metadata(u, did)
            if current.get("validity_status") in {"repealed", "superseded", "revised"}:
                if current.get("version") == metadata.get("version"):
                    for key in ("validity_status", "validity_evidence", "status_snapshot_id", "status_source_url"):
                        if key in current:
                            metadata[key] = current[key]
                elif metadata.get("validity_status") == "current":
                    metadata.update(validity_status="unknown", validity_evidence="恢复历史版本，请重新核验效力")
        metadata["restored_from"] = int(number)
        result = self.ingest(
            u,
            self.revision_filename(d, raw, metadata),
            raw,
            chunks,
            d["department"],
            d["classification"],
            did,
            metadata,
        )
        self.audit(u["id"], "rollback", f"{did}:v{number}->v{result['revision']}")
        return result

    @staticmethod
    def revision_filename(document, raw, metadata):
        if metadata.get("original_name"):
            return metadata["original_name"]
        if metadata.get("snapshot_id") and not raw.startswith(b"%PDF"):
            return Path(document["name"]).with_suffix(".txt").name
        return document["name"]

    @staticmethod
    def regulation_status(meta):
        status = meta.get("validity_status") or "unknown"
        if status in {"repealed", "superseded", "revised"}:
            return status
        today = datetime.now(timezone(timedelta(hours=8))).date()
        try:
            start = date.fromisoformat(meta.get("effective_date") or meta.get("effective_from") or "0001-01-01")
            end = date.fromisoformat(meta.get("effective_to") or "9999-12-31")
        except (TypeError, ValueError):
            return "unknown"
        if end < start:
            return "unknown"
        if today > end:
            return "expired"
        if today < start:
            return "upcoming"
        return status

    @classmethod
    def report_regulation_eligible(cls, meta):
        return cls.regulation_status(meta) == "current"

    def source_available(self, user, ident, revision=None):
        try:
            document = self.document(ident)
        except Forbidden:
            return False
        return (document["status"] == "approved"
                and (revision is None or document["current_revision"] == revision)
                and self.mode(user, document) in {"qa", "download"})

    def search(self, u, query, qa=False, semantic=True, filters=None, limit=8, report=False, reusable=False):
        limit = max(1, min(int(limit), 20))
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
            raise ValueError("问题长度1—1000字")
        if qa and not self.entitlement(u, operation="ask"):
            raise Forbidden("套餐问答额度不足或已到期")
        from .documents import HybridEvidenceIndex

        with self.connect() as c:
            docs = [
                dict(x)
                for x in c.execute("SELECT * FROM documents WHERE status='approved'")
            ]
        chunks = []
        if filters is not None and not isinstance(filters, dict):
            raise ValueError("请检查检索筛选条件")
        filters = dict(filters or {})
        for key in ("match", "filename", "extension", "department", "classification", "category_id",
                    "validity", "industry"):
            if filters.get(key) is not None and not isinstance(filters[key], str):
                raise ValueError("检索筛选项须为文本")
        if not isinstance(filters.get("ids", []), list) or not all(isinstance(i, str) for i in filters.get("ids", [])):
            raise ValueError("指定资料须为编号列表")
        if self.realm == "commercial":
            if filters.get("classification") == "internal":
                raise Forbidden("订阅账号仅可检索公开法规")
            filters["classification"] = "public_regulation"
        match_mode = filters.get("match") or "hybrid"
        if match_mode not in {"hybrid", "phrase", "all"}:
            raise ValueError("检索方式无效")

        def normalize(value):
            return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

        terms = normalize(query).split() if match_mode == "all" else [normalize(query)]
        file_filter = normalize(filters.get("filename") or "")
        category_ids = {filters.get("category_id")} if filters.get("category_id") else set()
        if category_ids:
            categories = self.categories(u)
            while True:
                children = {c["id"] for c in categories if c["parent_id"] in category_ids}
                if children <= category_ids:
                    break
                category_ids.update(children)
        # Time-bound questions must not silently fall back to unrelated parts of the file.
        from .video_search import prioritize_video, question_time, single_character_matches, time_distance
        at = question_time(query) if match_mode == "hybrid" else None
        fact_qa = qa and not reusable and not report and match_mode == "hybrid" and at is None
        engine = "native"
        if fact_qa and self.realm == "internal":
            from .qa_openrag import profile
            engine = profile()
            if engine != "native" and os.getenv("ANSHE_QA_RERANK_DIR"):
                raise ValueError("启用开源检索对照时需关闭旧的独立重排开关")
        trace = {"engine": engine}
        allowed_ids = set(filters.get("ids", []))
        for d in docs:
            if allowed_ids and d["id"] not in allowed_ids:
                continue
            if any(
                filters.get(k) and d.get(k) != filters[k]
                for k in ("department", "classification")
            ):
                continue
            if file_filter and file_filter not in normalize(d["name"]):
                continue
            if filters.get("extension") and Path(d["name"]).suffix.lower().lstrip(".") != filters["extension"].lower().lstrip("."):
                continue
            if category_ids:
                with self.connect() as c:
                    category = c.execute(
                        "SELECT category_id FROM document_details WHERE document_id=?",
                        (d["id"],),
                    ).fetchone()
                if not category or category[0] not in category_ids:
                    continue
            if self.mode(u, d) not in (
                {"download", "qa"} if qa else {"preview", "download"}
            ):
                continue
            if reusable and not self.can_reuse(u, d, report):
                continue
            with self.connect() as c:
                r = c.execute(
                    "SELECT body,sha256 FROM revisions WHERE document_id=? AND revision=?",
                    (d["id"], d["current_revision"]),
                ).fetchone()
            aad = f"{self.realm}:{d['id']}:{d['current_revision']}"
            with self.connect() as c:
                m = c.execute(
                    "SELECT body FROM document_metadata WHERE document_id=? AND revision=?",
                    (d["id"], d["current_revision"]),
                ).fetchone()
            meta = (
                json.loads(
                    self.open(
                        m[0],
                        self.realm
                        + ":metadata:"
                        + d["id"]
                        + ":"
                        + str(d["current_revision"]),
                    )
                )
                if m
                else {}
            )
            status = self.regulation_status(meta)
            if filters.get("industry") and filters["industry"] not in (meta.get("industry_tags") or []):
                continue
            if filters.get("validity") and (d["classification"] != "public_regulation" or status != filters["validity"]):
                continue
            if d["classification"] == "public_regulation":
                if status in {"repealed", "superseded", "revised", "expired", "upcoming"}:
                    continue
                if report and status != "current":
                    continue
            doc_chunks = json.loads(self.open(r[0], aad))
            if fact_qa:
                # Bind parent context only inside one approved document revision.
                from .enterprise_ingest import qa_context
                # Context references must use the same revision-scoped IDs as the
                # search output, not the parser's local block fingerprints.
                doc_chunks = qa_context([
                    {**part, "id": f"{d['id']}:{d['current_revision']}:{pos}"}
                    for pos, part in enumerate(doc_chunks)
                ])
            for i, ch in enumerate(doc_chunks):
                if at is not None:
                    gap = time_distance(ch, at)
                    if gap is None:
                        continue
                    ch["time_distance"] = gap
                if match_mode != "hybrid":
                    content = normalize(ch.get("text", ""))
                    if not all(term in content for term in terms):
                        continue
                chunks.append(
                    {
                        **ch,
                        "id": f"{d['id']}:{d['current_revision']}:{i}",
                        "source": d["name"],
                        "sha256": r["sha256"],
                        "document_revision": d["current_revision"],
                        "document_id": d["id"],
                        "library": "internal" if d["classification"] == "internal" else "public",
                        "source_url": meta.get("source_url", ""),
                        "validity_status": status,
                        "applicability": meta.get("applicability", ""),
                        "corpus": "approved_knowledge"
                        if d["classification"] == "public_regulation"
                        else "project",
                    }
                )
        computed = None
        planning_pool = ()
        if engine == "open":
            from .qa_docling import apply_docling_context
            from .qa_openrag import structured_review
            enriched = apply_docling_context(chunks)
            trace["docling_records"] = sum(
                old.get("source_heading") != new.get("source_heading") or old["text"] != new["text"]
                for old, new in zip(chunks, enriched, strict=True)
            )
            chunks = enriched
            if structured_review():
                from .qa_openrag import compute_answer
                # Keep distinct rows until key uniqueness has been checked.
                planning_pool = chunks
                computed = compute_answer(query, chunks, limit)
        seen = set()
        unique = []
        for chunk in chunks:
            # Two libraries may contain the same official revision.
            locator = chunk.get("locator") or ""
            # Identical PDF lines can belong to different tables or transport
            # modes, even on one page. Retain positions inside each QA revision.
            position = locator if locator.startswith(("video[", "xl/worksheets/", "CAD/")) or (
                reusable and locator.startswith("body[")
            ) else ""
            if fact_qa and chunk.get("library") == "internal" and locator.startswith("page["):
                position = (locator, chunk.get("offset", chunk["id"]))
            key = (chunk.get("source_url") or chunk["document_id"], chunk.get("source_heading"),
                   chunk.get("text", ""), position)
            if key not in seen:
                seen.add(key)
                unique.append(chunk)
        chunks = unique
        literal = single_character_matches(chunks, query, limit) if match_mode == "hybrid" else None
        from .knowledge_qa import article_matches
        articles = article_matches(query, chunks) if match_mode == "hybrid" and at is None and not report else None
        from .rag_workbench import spreadsheet_matches
        cells = (spreadsheet_matches(query, chunks)
                 if match_mode == "hybrid" and at is None and not report and articles is None else None)
        if cells is not None:
            result, mode, warning = cells[:limit], "spreadsheet", ""
        elif articles is not None:
            result, mode, warning = articles[:limit], "article", ""
        elif literal is not None:
            result, mode, warning = literal, "literal", ""
        elif at is not None:
            result = sorted(chunks, key=lambda c: c["time_distance"])[:limit]
            mode, warning = "video_time", ""
        elif match_mode != "hybrid":
            result, mode, warning = chunks[:limit], match_mode, ""
        elif computed is not None:
            from .qa_openrag import ComputedRows
            mode, answer = computed
            result, warning = ComputedRows(query, answer), ""
        else:
            originals = {c["id"]: c for c in chunks}
            indexed = [{**c, "text": c["source_heading"] + "\n" + c["text"]}
                       if c.get("source_heading") else c for c in chunks]
            digest = hashlib.sha256(
                json.dumps(
                    [(c["id"], c.get("text", "")) for c in indexed], ensure_ascii=False
                ).encode()
            ).hexdigest()
            # ACL is applied BEFORE indexing, not after model invocation. No cross-realm fallback.
            with self.lock:
                index = HybridEvidenceIndex(
                    indexed, self.index / digest if semantic else None
                )
                try:
                    from .rag_workbench import expand_source_context

                    options = {}
                    if engine == "open":
                        from .qa_openrag import fusion
                        options["fusion"] = fusion(query, trace)
                    result = expand_source_context(
                        chunks, [originals[c["id"]] for c in index.search(query, max(limit * 3, 20), **options)],
                        query, limit
                    )
                    mode = (
                        "hybrid" if index.client and not index.semantic_error else "keyword"
                    )
                    warning = index.semantic_error
                finally:
                    index.close()
        if fact_qa and mode in {"hybrid", "keyword"}:
            from .qa_ranking import rerank
            notices = []
            result = rerank(query, chunks, result, limit, warnings=notices)
            if engine != "native":
                from .qa_openrag import balance_sources, rerank_local
                if engine == "open":
                    result = balance_sources(query, chunks, result, limit, trace)
                result = rerank_local(query, result, trace)
                if engine == "open" and structured_review():
                    from .qa_followup import period_evidence, supplement
                    from .qa_links import linked_rows
                    result = supplement(query, chunks, result, limit, trace)
                    result = period_evidence(query, chunks, result, limit, trace)
                    result = linked_rows(query, chunks, result, limit, trace)
            if notices:
                warning = " ".join(filter(None, [warning, *notices]))
        if computed is None and not report and not reusable and match_mode == 'hybrid' and at is None and literal is None and articles is None and cells is None:
            result = prioritize_video(chunks, result, query, limit)
        audited = result
        if fact_qa and planning_pool and computed is None and mode in {"hybrid", "keyword"}:
            from .qa_adaptive import select_project
            from .qa_plan_rows import PlanRows, attach
            project = select_project(query, planning_pool, result, allowed_ids, trace)
            if project is not None and not all(
                self.can_read_text(u, self.document(row["document_id"])) for row in project.scope
            ):
                trace.pop("adaptive", None)
                project = None
            result = attach(query, planning_pool, result, limit, trace, entity_titles=project is not None)
            if project is not None:
                project.ranked = result
                result = project
                audited = project.scope
            elif isinstance(result, PlanRows):
                audited = [*result, *result.sources.values()]
            else:
                from .qa_linked_evidence import linked_evidence
                linked = linked_evidence(query, planning_pool, result, limit)
                if linked and linked.readable(self, u):
                    result = audited = linked
                    trace["linked_evidence"] = len(linked)
        refs = sorted({f"{x['document_id']}:v{x['document_revision']}" for x in audited})
        self.audit(u["id"], "qa_retrieve" if qa else "search", ",".join(refs) or "0")
        if not qa:
            # Only the trusted Q&A service may consume restricted chunks in memory.
            modes = {}
            visible = []
            safe_keys = ("id", "document_id", "document_revision", "library", "source", "locator")
            for hit in result:
                did = hit["document_id"]
                if did not in modes:
                    current = self.document(did)
                    modes[did] = (self.mode(u, current), self.can_reuse(u, current, reusable and report),
                                  current["current_revision"], current["status"])
                access, raw, revision, status = modes[did]
                if (access not in {"download", "preview"} or status != "approved"
                        or revision != hit["document_revision"]):
                    continue
                if raw:
                    visible.append(hit)
                elif not reusable:
                    visible.append({k: hit[k] for k in safe_keys if k in hit})
            result = visible
        if engine != "native":
            trace.setdefault("skip", "" if trace.get("bge_pairs") else mode)
            return {"results": result, "mode": mode, "warning": warning, "retrieval_trace": trace}
        return {"results": result, "mode": mode, "warning": warning}

    def audit_page(self, u, filters):
        self.admin(u)
        where, params = ["1=1"], []
        for field in ("action", "actor"):
            if filters.get(field):
                where.append(f"a.{field}=?")
                params.append(filters[field])
        zone = timezone(timedelta(hours=8))
        for field, op in (("start", ">="), ("end", "<")):
            if filters.get(field):
                day = date.fromisoformat(filters[field])
                where.append(f"a.at {op} ?")
                params.append(datetime(day.year, day.month, day.day, tzinfo=zone).timestamp()
                              + (86400 if field == "end" else 0))
        if filters.get("start") and filters.get("end") and filters["start"] > filters["end"]:
            raise ValueError("结束日期不能早于开始日期")
        if filters.get("before"):
            where.append("a.id < ?")
            params.append(int(filters["before"]))
        with self.connect() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT a.*,coalesce(u.username,u.name,a.actor) AS account FROM audit a "
                "LEFT JOIN users u ON a.actor=u.id WHERE " + " AND ".join(where) +
                " ORDER BY a.id DESC LIMIT 51", params)]
            actors = [dict(r) for r in c.execute(
                "SELECT DISTINCT a.actor,coalesce(u.username,u.name,a.actor) AS account,u.name FROM audit a "
                "LEFT JOIN users u ON u.id=a.actor ORDER BY account")]
            actions = [r[0] for r in c.execute("SELECT DISTINCT action FROM audit ORDER BY action")]
            ids = {key for r in rows for key in re.findall(r"\b[a-f0-9]{32}\b", r["target"])}
            docs = {}
            while ids:
                batch = [ids.pop() for _ in range(min(400, len(ids)))]
                docs.update(c.execute("SELECT id,name FROM documents WHERE id IN (" +
                                      ",".join("?" for _ in batch) + ")", batch))
        names = {a["actor"]: a["account"] for a in actors}
        for r in rows:
            keys = re.findall(r"\b[a-f0-9]{32}\b", r["target"])
            r["files"] = list(dict.fromkeys(docs[key] for key in keys if key in docs))
            r["subject"] = next((names[k] for k in keys if k in names), "")
        return {"rows": rows[:50], "more": len(rows) > 50, "actors": actors, "actions": actions}

    def logs(self, u):
        self.admin(u)
        with self.connect() as c:
            return [
                dict(x)
                for x in c.execute("SELECT a.*, coalesce(u.username,u.name,a.actor) AS account FROM audit a LEFT JOIN users u ON a.actor=u.id ORDER BY a.id DESC LIMIT 10000")
            ]
