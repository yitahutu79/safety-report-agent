"""Accounts, ephemeral login sessions, revocable API keys and organizations."""

import hashlib, json, math, os, secrets, sqlite3, time
from .enterprise_recovery import RecoveryMixin, install_recovery
from .enterprise_security import Forbidden, password_hash, check_password

SCOPES = {"search", "ask", "preview", "download", "documents", "manage"}
# Existing self-registered customers use the free tier until activation.
# Zero remains an unlimited administrator-provisioned account.
PENDING_ACTIVATION = -1


def install_schema(store):
    with store.connect() as c:
        columns = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        for name, definition in [
            ("offboarded_at", "REAL NOT NULL DEFAULT 0"),
            ("archived_at", "REAL NOT NULL DEFAULT 0"),
            ("username", "TEXT"),
            ("password", "BLOB"),
            ("org_id", "TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "TEXT NOT NULL DEFAULT ''"),
        ]:
            if name not in columns:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
        if "offboarded_at" not in columns:
            # A disabled flag alone cannot establish that an employee left.
            for row in c.execute("SELECT at,target FROM audit WHERE action='employee_offboard' AND outcome='ok' ORDER BY id"):
                try:
                    uid = json.loads(row["target"])["user_id"]
                except (ValueError, TypeError, KeyError):
                    continue
                c.execute("UPDATE users SET offboarded_at=? WHERE id=? AND disabled=1 AND password IS NULL",
                          (row["at"], uid))
        c.executescript("""
CREATE UNIQUE INDEX IF NOT EXISTS users_username ON users(username) WHERE username IS NOT NULL;
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,label TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,scopes TEXT NOT NULL,expires REAL NOT NULL,disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS organizations(id TEXT PRIMARY KEY,name TEXT NOT NULL,owner_id TEXT NOT NULL,seats INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS categories(id TEXT PRIMARY KEY,name TEXT NOT NULL,parent_id TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS document_details(document_id TEXT PRIMARY KEY,category_id TEXT NOT NULL DEFAULT '',deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,title TEXT NOT NULL,content TEXT NOT NULL,audience TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,author_id TEXT NOT NULL,content TEXT NOT NULL,reply TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,progress TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL);
""")
        install_recovery(c)


class AccountsMixin(RecoveryMixin):
    def registration_enabled(self):
        if self.realm != "commercial" or os.environ.get("ANSHE_CUSTOMER_REGISTRATION", "1") != "1":
            return False
        with self.connect() as c:
            return bool(c.execute("SELECT 1 FROM users WHERE role='superadmin' LIMIT 1").fetchone())

    def register_customer(self, values, ip="", device=""):
        if not self.registration_enabled():
            raise Forbidden("当前入口未开放订阅注册")
        if set(values) != {"username", "password"}:
            raise ValueError("注册只需填写登录名和密码")
        username, password = values["username"], values["password"]
        if not isinstance(username, str) or not 2 <= len(username.strip()) <= 80:
            raise ValueError("登录名需 2–80 个字符")
        username = username.strip()
        if not username.isprintable() or any(ch.isspace() for ch in username):
            raise ValueError("登录名不能包含空格或控制字符")
        if not isinstance(password, str) or not password.strip() or password == username:
            raise ValueError("密码不能为空或与登录名相同")
        digest = password_hash(password)
        uid = secrets.token_hex(16)
        try:
            with self.connect() as c:
                # One atomic insert. No initial access token, department, seat or plan.
                c.execute(
                    """INSERT INTO users(id,name,username,password,token_hash,role,department,expires)
                       VALUES(?,?,?,?,?,'customer','',?)""",
                    (uid, username, username, digest, secrets.token_hex(32), PENDING_ACTIVATION),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("该登录名不可用，请换一个或返回登录") from exc
        self.audit(uid, "customer_register", uid, ip=ip, device=device)
        return {"ok": True, "activation_required": True}

    def set_password(self, actor, uid, username, password, current_password=None):
        if actor["id"] == uid:
            old = self._self_password(actor)
            if old and not check_password(current_password, old):
                raise Forbidden("请输入正确的当前密码")
        else:
            if actor["role"] == "department_admin":
                with self.connect() as c:
                    target = c.execute(
                        "SELECT role,department FROM users WHERE id=?", (uid,)
                    ).fetchone()
                if (
                    not target
                    or target["role"] != "employee"
                    or target["department"] != actor["department"]
                ):
                    raise Forbidden("不能重置此账号")
            else:
                self.admin(actor)
        if not isinstance(username, str) or not 2 <= len(username.strip()) <= 80:
            raise ValueError("登录名需2—80字")
        if password == username.strip():
            raise ValueError("密码不能与登录名相同")
        digest = password_hash(password)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            account = c.execute(
                "SELECT password FROM users WHERE id=? AND offboarded_at=0", (uid,)
            ).fetchone()
            if not account:
                raise ValueError("账号不存在")
            if actor["id"] == uid and account["password"] != old:
                raise Forbidden("账号已变更，请重新登录")
            c.execute(
                "UPDATE users SET username=?,password=?,token_hash=? WHERE id=?",
                (
                    username.strip(),
                    digest,
                    hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                    uid,
                ),
            )
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        self.audit(actor["id"], "password_reset", uid)

    def _self_password(self, actor):
        with self.connect() as c:
            return self._self_account(c, actor)["password"]

    def login(self, username, password):
        with self.connect() as c:
            u = c.execute(
                "SELECT * FROM users WHERE username=?", (username,)
            ).fetchone()
        # Constant expensive path also for unknown usernames.
        valid = check_password(password, u["password"] if u else b"0" * 48)
        if not u or not valid or u["disabled"]:
            raise Forbidden("登录失败，请核对账号、密码及有效期")
        token = "session_" + secrets.token_urlsafe(32)
        expiry = time.time() + 8 * 3600
        with self.connect() as c:
            # A concurrent reset must not allow a new session using the old digest.
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM users WHERE id=? AND username=? AND password=? AND disabled=0",
                (u["id"], username, u["password"]),
            ).fetchone():
                raise Forbidden("账号已变更，请重新登录")
            c.execute("DELETE FROM sessions WHERE expires<?", (time.time(),))
            c.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), u["id"], expiry),
            )
        self.audit(u["id"], "login")
        return {"token": token, "expires": expiry, "name": u["name"], "role": u["role"]}

    def logout(self, u, token):
        with self.connect() as c:
            c.execute(
                "DELETE FROM sessions WHERE token_hash=?",
                (hashlib.sha256(token.encode()).hexdigest(),),
            )
        self.audit(u["id"], "logout")

    def create_api_key(self, u, label, scopes, expires):
        if not isinstance(scopes, list) or not scopes or not set(scopes) <= SCOPES:
            raise ValueError("API权限范围无效")
        if u.get("_scopes") is not None and not set(scopes) <= set(u["_scopes"]):
            raise Forbidden("API密钥不能扩大现有权限")
        if "manage" in scopes and u["role"] != "superadmin":
            raise Forbidden("管理范围仅主账户可授予")
        expires = float(expires)
        if not time.time() < expires <= time.time() + 366 * 86400:
            raise ValueError("API凭据有效期应在一年以内")
        token = "api_" + secrets.token_urlsafe(32)
        kid = secrets.token_hex(16)
        with self.connect() as c:
            c.execute(
                "INSERT INTO api_keys VALUES(?,?,?,?,?,?,0)",
                (
                    kid,
                    u["id"],
                    str(label)[:100],
                    hashlib.sha256(token.encode()).hexdigest(),
                    json.dumps(scopes),
                    expires,
                ),
            )
        self.audit(u["id"], "api_key_create", kid)
        return {"id": kid, "token": token, "scopes": scopes, "expires": expires}

    def api_keys(self, u):
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT id,label,scopes,expires,disabled FROM api_keys WHERE user_id=?",
                    (u["id"],),
                )
            ]

    def revoke_api_key(self, u, kid):
        with self.connect() as c:
            key = c.execute(
                "SELECT user_id FROM api_keys WHERE id=?", (kid,)
            ).fetchone()
            if not key or (key["user_id"] != u["id"] and u["role"] != "superadmin"):
                raise Forbidden("密钥不可访问")
            c.execute("UPDATE api_keys SET disabled=1 WHERE id=?", (kid,))
        self.audit(u["id"], "api_key_revoke", kid)

    def organization(self, u, name, seats):
        if u["role"] != "superadmin":
            sub = self.subscription(u)
            if (
                u["role"] != "customer"
                or u.get("parent_id")
                or not sub
                or sub["expires"] <= time.time()
            ):
                raise Forbidden("需要有效企业订阅")
            seats = min(int(seats), json.loads(sub["entitlements"]).get("seats", 1))
        if not 1 <= int(seats) <= 1000:
            raise ValueError("组织席位需1—1000")
        oid = secrets.token_hex(16)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if u["role"] != "superadmin" and c.execute(
                "SELECT 1 FROM organizations WHERE owner_id=?", (u["id"],)
            ).fetchone():
                raise ValueError("主账户已有企业空间，请在现有空间管理成员")
            c.execute(
                "INSERT INTO organizations VALUES(?,?,?,?)",
                (oid, str(name)[:120], u["id"], int(seats)),
            )
        self.audit(u["id"], "organization_create", oid)
        return {"id": oid}

    @staticmethod
    def _available_member_slot(c, oid, now, actor):
        """Check seats during both creation and reactivation, inside the write lock."""
        org = c.execute(
            """SELECT o.owner_id, o.seats, u.role, u.expires, u.disabled, u.plan,
                      s.expires AS paid_until, s.entitlements
               FROM organizations o JOIN users u ON u.id=o.owner_id
               LEFT JOIN subscriptions s ON s.user_id=u.id WHERE o.id=?""",
            (oid,),
        ).fetchone()
        if not org or (org["owner_id"] != actor["id"] and actor["role"] != "superadmin"):
            raise Forbidden("组织不可访问")
        limit = org["seats"]
        if org["role"] == "customer":
            if (org["disabled"] or (org["expires"] and org["expires"] <= now)
                    or not org["paid_until"] or org["paid_until"] <= now):
                raise Forbidden("请先恢复主账号的有效订阅")
            limit = min(limit, json.loads(org["entitlements"]).get("seats", 1))
        occupied = c.execute(
            """SELECT COUNT(*) FROM users WHERE org_id=? AND disabled=0
               AND (expires=0 OR expires>?)""", (oid, now)
        ).fetchone()[0]
        if occupied >= limit:
            raise ValueError("组织席位已满")
        return org

    def add_org_member(self, u, oid, name, expires):
        if self.realm != "commercial":
            raise ValueError("企业客户子账号仅商用域适用")
        expiry = float(expires)
        if not math.isfinite(expiry):
            raise ValueError("请填写有效的成员到期时间")
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            org = self._available_member_slot(c, oid, time.time(), u)
            # Preserve the explicit member deadline. auth() caps it by the live parent
            # subscription. Existing stored deadlines stay unchanged across renewals.
            parent_id = org["owner_id"] if org["role"] == "customer" else ""
            result = self._create_user(c, name, "customer", "", expiry, org["plan"])
            c.execute(
                "UPDATE users SET org_id=?,parent_id=? WHERE id=?",
                (oid, parent_id, result["id"]),
            )
        self.audit(u["id"], "organization_member_create", result["id"])
        return result

    def offboard(self, actor, uid):
        """Revoke the employee identity while retaining projects and audit history."""
        if self.realm != "internal" or actor["id"] == uid:
            raise Forbidden("仅可回收其他内部员工的权限")
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            target = c.execute("SELECT role,department FROM users WHERE id=?", (uid,)).fetchone()
            if not target or target["role"] not in {"employee", "department_admin"}:
                raise Forbidden("不允许回收此账号")
            self.admin(actor, target["department"])
            if target["role"] == "department_admin":
                self.admin(actor)
            c.execute("""UPDATE users SET disabled=1, role='employee', password=NULL,
                         offboarded_at=?, token_hash=? WHERE id=? AND offboarded_at=0""",
                         (time.time(), secrets.token_hex(32), uid))
            if not c.execute("SELECT changes()").fetchone()[0]:
                raise ValueError("该员工已离职回收")
            counts = {
                "grants": c.execute("DELETE FROM grants WHERE user_id=?", (uid,)).rowcount,
                "sessions": c.execute("DELETE FROM sessions WHERE user_id=?", (uid,)).rowcount,
                "keys": c.execute("UPDATE api_keys SET disabled=1 WHERE user_id=? AND disabled=0",
                                  (uid,)).rowcount,
                "jobs": c.execute("""UPDATE operations SET state='cancelled',updated=?,progress='离职回收，任务停止'
                                     WHERE user_id=? AND state IN ('running','queued')""",
                                  (time.time(), uid)).rowcount,
            }
        self.audit(actor["id"], "employee_offboard", json.dumps({"user_id": uid, **counts}))
        return counts

    def archive_employee(self, actor, uid):
        if self.realm != "internal" or uid == actor["id"]:
            raise Forbidden("仅允许归档其他已离职员工")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT department FROM users WHERE id=? AND role='employee' AND disabled=1 "
                            "AND offboarded_at>0 AND archived_at=0", (uid,)).fetchone()
            if not row:
                raise Forbidden("仅允许归档已离职回收且未归档的员工")
            self.admin(actor, row["department"])
            c.execute("UPDATE users SET archived_at=? WHERE id=?", (time.time(), uid))
        self.audit(actor["id"], "employee_archive", uid)
        return {"ok": True}

    def change_role(self, u, uid, role, department=""):
        self.admin(u)
        allowed = (
            {"superadmin", "customer"}
            if self.realm == "commercial"
            else {"superadmin", "department_admin", "employee"}
        )
        if not isinstance(department, str) or len(department) > 120:
            raise ValueError("部门名称应在120字以内")
        if role == "department_admin" and not department.strip():
            raise ValueError("部门管理员必须指定部门")
        if role not in allowed:
            raise ValueError("此部署域不支持该角色")
        if uid == u["id"]:
            raise ValueError("不能在当前会话更改自己的管理角色")
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            target = c.execute("SELECT * FROM users WHERE id=? AND offboarded_at=0", (uid,)).fetchone()
            if not target:
                raise ValueError("账号不存在")
            if role == "customer" and target["expires"] <= time.time():
                raise ValueError("客户必须先设置有效期")
            if role != target["role"] or department != target["department"]:
                c.execute("DELETE FROM grants WHERE user_id=?", (uid,))
            c.execute(
                "UPDATE users SET role=?,department=? WHERE id=?",
                (role, department, uid),
            )
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            c.execute("UPDATE api_keys SET disabled=1 WHERE user_id=?", (uid,))
        self.audit(u["id"], "role_change", uid + ":" + role)
