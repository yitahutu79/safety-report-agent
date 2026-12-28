"""Per-realm verified email and single-use account recovery."""

import hmac
import os
import re
import secrets
import smtplib
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from .enterprise_security import Forbidden, check_password, password_hash

TTL = 600
RESEND_INTERVAL = 60
MAX_ATTEMPTS = 5
_INVALID = "验证码无效或已过期，请核对账号、邮箱和验证码，或重新获取"
_MAILER = ThreadPoolExecutor(max_workers=2, thread_name_prefix="anshe-recovery")


class RecoveryUnavailable(ValueError):
    """The service has no usable mail configuration, regardless of the account."""


def install_recovery(c):
    # Keep recovery data out of SELECT * FROM users and existing account exports.
    # The user supplies the full address again on each request. No plaintext copy is needed.
    c.executescript("""
    CREATE TABLE IF NOT EXISTS recovery_emails(
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        email_tag BLOB NOT NULL UNIQUE, masked TEXT NOT NULL, verified_at REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS recovery_challenges(
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK(purpose IN ('bind','reset')),
        email_tag BLOB NOT NULL, nonce BLOB NOT NULL, code_tag BLOB NOT NULL,
        sent_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id,purpose)
    );
    CREATE TRIGGER IF NOT EXISTS invalidate_recovery
    AFTER UPDATE OF username,password,disabled,offboarded_at,archived_at,role ON users
    BEGIN
        DELETE FROM recovery_challenges WHERE user_id=NEW.id;
        DELETE FROM recovery_emails WHERE user_id=NEW.id
          AND (NEW.offboarded_at<>0 OR NEW.archived_at<>0 OR NEW.password IS NULL
               OR NEW.username IS NOT OLD.username);
    END;
    """)


def _address(value):
    if not isinstance(value, str) or not value.isprintable():
        raise ValueError("请填写有效的邮箱地址")
    email = value.strip().lower()
    local, _, domain = email.partition("@")
    if (len(email) > 254 or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}", local)
            or local.startswith(".") or local.endswith(".") or ".." in local
            or "." not in domain or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in domain.split(".")
            )):
        raise ValueError("请填写有效的邮箱地址")
    return email


@dataclass(frozen=True)
class _SMTP:
    host: str
    port: int
    security: str
    sender: str
    username: str = field(repr=False)
    password: str = field(repr=False)


def smtp_settings():
    """Read the secret from a local file. Never include config values in failures."""
    try:
        host = os.environ["ANSHE_SMTP_HOST"].strip()
        username = os.environ["ANSHE_SMTP_USERNAME"].strip()
        sender = _address(os.environ["ANSHE_SMTP_FROM"])
        security = os.getenv("ANSHE_SMTP_SECURITY", "ssl").lower()
        port = int(os.getenv("ANSHE_SMTP_PORT", "465" if security == "ssl" else "587"))
        secret = Path(os.environ["ANSHE_SMTP_PASSWORD_FILE"])
        if (not host or not username or security not in {"ssl", "starttls"}
                or not 1 <= port <= 65535 or not secret.is_file() or secret.stat().st_size > 4096):
            raise ValueError
        password = secret.read_text(encoding="utf-8").rstrip("\r\n")
        if not password:
            raise ValueError
        return _SMTP(host, port, security, sender, username, password)
    except (KeyError, ValueError, OSError):
        raise RecoveryUnavailable("邮件服务未配置或配置不完整，请联系管理员") from None


def send_recovery_email(settings, recipient, realm, purpose, code):
    """Only the SMTP adapter sees the cleartext code in a message."""
    account = "企业内部账号" if realm == "internal" else "订阅账号"
    action = {"bind": "绑定邮箱", "change": "修改登录密码", "reset": "找回密码"}[purpose]
    message = EmailMessage()
    message["From"], message["To"] = settings.sender, recipient
    message["Subject"] = f"安设智编 · {account}{action}验证码"
    message.set_content(
        f"你正在为安设智编{account}{action}。\n\n验证码为 {code}，10 分钟内有效，仅可使用一次。"
        "\n\n请勿向任何人提供验证码。如非本人操作，请忽略本邮件。"
    )
    _send_message(settings, message)


def _send_message(settings, message):
    context = ssl.create_default_context()
    if settings.security == "ssl":
        server = smtplib.SMTP_SSL(settings.host, settings.port, context=context, timeout=10)
    else:
        server = smtplib.SMTP(settings.host, settings.port, timeout=10)
    with server as session:
        if settings.security == "starttls":
            session.starttls(context=context)
        session.login(settings.username, settings.password)
        if session.send_message(message):
            raise ValueError("邮件未被接收")


def _slot(purpose):
    # One pending password operation per account. Login recovery and an in-session
    # change share a cooldown, but their codes are tagged with distinct purposes.
    return "reset" if purpose == "change" else purpose


class RecoveryMixin:
    def _smtp(self):
        from .enterprise_qq_sender import effective_smtp
        return effective_smtp(self)

    def _recovery_tag(self, kind, data):
        label = f"anshe-recovery-v1/{self.realm}/{kind}/".encode()
        return hmac.digest(self.audit_key, label + data, "sha256")

    def _email_tag(self, email):
        return self._recovery_tag("email", email.encode())

    @staticmethod
    def _self_account(c, user):
        if user.get("_scopes") is not None:
            raise Forbidden("请使用本人账号登录后操作")
        row = c.execute(
            """SELECT u.id,u.password,u.username,m.masked FROM users u
               LEFT JOIN recovery_emails m ON m.user_id=u.id
               WHERE u.id=? AND u.disabled=0 AND u.offboarded_at=0 AND u.archived_at=0""",
            (user["id"],),
        ).fetchone()
        if not row:
            raise Forbidden("账号不可用")
        return row

    def recovery_info(self, user):
        with self.connect() as c:
            row = self._self_account(c, user)
        try:
            self._smtp()
            configured = True
        except RecoveryUnavailable:
            configured = False
        return {"configured": configured, "email_masked": row["masked"] or "",
                "has_password": bool(row["username"] and row["password"])}

    def _reserve_code(self, c, uid, purpose, email):
        now = time.time()
        old = c.execute(
            "SELECT sent_at FROM recovery_challenges WHERE user_id=? AND purpose=?",
            (uid, _slot(purpose)),
        ).fetchone()
        if old and now < old["sent_at"] + RESEND_INTERVAL:
            return None
        nonce = secrets.token_bytes(16)
        code = f"{secrets.randbelow(100_000_000):08d}"
        tag = self._recovery_tag(f"{purpose}/{uid}", nonce + code.encode())
        c.execute(
            """INSERT OR REPLACE INTO recovery_challenges
               (user_id,purpose,email_tag,nonce,code_tag,sent_at) VALUES(?,?,?,?,?,?)""",
            (uid, _slot(purpose), self._email_tag(email), nonce, tag, now),
        )
        return nonce, code

    def _consume(self, c, uid, purpose, email, code):
        row = c.execute(
            "SELECT * FROM recovery_challenges WHERE user_id=? AND purpose=?", (uid, _slot(purpose))
        ).fetchone()
        if (not row or row["attempts"] >= MAX_ATTEMPTS
                or time.time() >= row["sent_at"] + TTL):
            return False
        valid = (isinstance(code, str) and re.fullmatch(r"[0-9]{8}", code)
                 and hmac.compare_digest(row["email_tag"], self._email_tag(email))
                 and hmac.compare_digest(row["code_tag"], self._recovery_tag(
                     f"{purpose}/{uid}", row["nonce"] + code.encode()
                 )))
        if valid:
            c.execute("DELETE FROM recovery_challenges WHERE user_id=?", (uid,))
            return True
        # The caller commits this write before reporting an invalid code.
        c.execute(
            "UPDATE recovery_challenges SET attempts=attempts+1 WHERE user_id=? AND purpose=?",
            (uid, _slot(purpose)),
        )
        return False

    def _deliver(self, settings, email, uid, purpose, challenge):
        from .enterprise_mail_relay import SharedSender

        nonce, code = challenge
        with self.connect() as c:
            if not c.execute(
                """SELECT 1 FROM recovery_challenges WHERE user_id=? AND purpose=? AND nonce=?
                   AND attempts<? AND sent_at>?""",
                (uid, _slot(purpose), nonce, MAX_ATTEMPTS, time.time() - TTL),
            ).fetchone():
                return False
        try:
            if isinstance(settings, SharedSender):
                if self.realm != "commercial":
                    raise RecoveryUnavailable("当前账号类型不能使用此发信通道")
                settings.deliver(email, purpose, code)
            else:
                send_recovery_email(settings, email, self.realm, purpose, code)
        except Exception:  # noqa: BLE001 - provider errors may contain credentials or addresses
            # A provider error may contain the recipient or part of the SMTP exchange.
            # Invalidate only the failed delivery, keeping its resend cooldown.
            with self.connect() as c:
                c.execute(
                    """UPDATE recovery_challenges SET attempts=?
                       WHERE user_id=? AND purpose=? AND nonce=?""",
                    (MAX_ATTEMPTS, uid, _slot(purpose), nonce),
                )
            self.audit(uid, f"recovery_{purpose}_send", outcome="failed")
            return False
        self.audit(uid, f"recovery_{purpose}_send")
        return True

    def bind_email_start(self, user, email, current_password):
        settings = self._smtp()
        email = _address(email)
        with self.connect() as c:
            previous = self._self_account(c, user)
        if not previous["password"]:
            raise ValueError("请先设置登录名和密码")
        if not check_password(current_password, previous["password"]):
            raise Forbidden("当前密码不正确")
        uid = previous["id"]
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if self._self_account(c, user)["password"] != previous["password"]:
                raise Forbidden("账号已变更，请重新登录")
            if c.execute("SELECT 1 FROM recovery_emails WHERE email_tag=? AND user_id<>?",
                         (self._email_tag(email), uid)).fetchone():
                raise ValueError("该邮箱已绑定其他同类型账号，请更换邮箱")
            challenge = self._reserve_code(c, uid, "bind", email)
        if not challenge:
            raise ValueError("发送过于频繁，请在上次发送 60 秒后重试")
        if not self._deliver(settings, email, uid, "bind", challenge):
            raise ValueError("验证码邮件发送失败，请稍后重试或联系管理员")
        return {"ok": True}

    def bind_email_confirm(self, user, email, code):
        self._smtp()
        email = _address(email)
        tag = self._email_tag(email)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            uid = self._self_account(c, user)["id"]
            valid = self._consume(c, uid, "bind", email, code)
            if valid:
                if c.execute("SELECT 1 FROM recovery_emails WHERE email_tag=? AND user_id<>?",
                             (tag, uid)).fetchone():
                    raise ValueError("该邮箱已绑定其他同类型账号，请更换邮箱")
                local, _, domain = email.partition("@")
                masked = (local[:1] if len(local) > 1 else "") + "***@" + domain
                c.execute(
                    """INSERT INTO recovery_emails(user_id,email_tag,masked,verified_at) VALUES(?,?,?,?)
                       ON CONFLICT(user_id) DO UPDATE SET email_tag=excluded.email_tag,
                       masked=excluded.masked,verified_at=excluded.verified_at""",
                    (uid, tag, masked, time.time()),
                )
        if not valid:
            raise ValueError(_INVALID)
        self.audit(uid, "recovery_bind")
        return {"ok": True}

    def _verified_user(self, c, username, email):
        if not isinstance(username, str) or not 2 <= len(username.strip()) <= 80:
            return None
        return c.execute(
            """SELECT u.id FROM users u JOIN recovery_emails m ON m.user_id=u.id
               WHERE u.username=? AND m.email_tag=? AND u.disabled=0 AND u.offboarded_at=0
                 AND u.archived_at=0 AND u.password IS NOT NULL""",
            (username.strip(), self._email_tag(email)),
        ).fetchone()

    def password_reset_start(self, username, email):
        settings = self._smtp()
        email = _address(email)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = self._verified_user(c, username, email)
            challenge = row and self._reserve_code(c, row["id"], "reset", email)
        # Do not reveal account existence, throttling or mail server response times.
        if challenge:
            _MAILER.submit(self._deliver, settings, email, row["id"], "reset", challenge)
        return {"ok": True}

    def _bound_account(self, c, user, email):
        row = self._self_account(c, user)
        if not row["password"] or not row["masked"]:
            raise ValueError("请先验证并绑定本账号的邮箱")
        verified = self._verified_user(c, row["username"], email)
        if not verified or verified["id"] != row["id"]:
            raise ValueError("输入的邮箱与本账号绑定的邮箱不一致")
        return row

    def password_change_start(self, user, email):
        settings = self._smtp()
        email = _address(email)
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            uid = self._bound_account(c, user, email)["id"]
            challenge = self._reserve_code(c, uid, "change", email)
        if not challenge:
            raise ValueError("请在上次申请修改或找回密码验证码 60 秒后重试")
        if not self._deliver(settings, email, uid, "change", challenge):
            raise ValueError("验证码发送失败，请稍后重试或联系管理员核对发信设置")
        return {"ok": True}

    def password_change_finish(self, user, email, code, password):
        return self._finish_password(email, code, password, user=user)

    def password_reset_finish(self, username, email, code, password):
        return self._finish_password(email, code, password, username=username)

    def _finish_password(self, email, code, password, *, user=None, username=None):
        self._smtp()
        email = _address(email)
        purpose = "change" if user is not None else "reset"
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if user is not None:
                row = self._bound_account(c, user, email)
                username = row["username"]
            else:
                row = self._verified_user(c, username, email)
            valid = row and self._consume(c, row["id"], purpose, email, code)
            if valid:
                if password == username.strip():
                    raise ValueError("密码不能与登录名相同")
                digest = password_hash(password)
                c.execute(
                    "UPDATE users SET password=?,token_hash=? WHERE id=?",
                    (digest, secrets.token_hex(32), row["id"]),
                )
                c.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
        if not valid:
            raise ValueError(_INVALID)
        self.audit(row["id"], f"recovery_{purpose}")
        return {"ok": True}
