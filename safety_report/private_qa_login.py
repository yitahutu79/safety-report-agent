"""One-time administrator provisioning for the three local QA launchers only."""

import hashlib
import hmac
import json
import os
import secrets
import stat

from .enterprise_security import password_hash


def initial_hash(key_file):
    """Read the workstation's bootstrap setting only for a new or unclaimed account."""
    path = key_file.parents[2] / "private-admin.hash"
    hint = "请先在项目目录运行 python -m safety_report.private_qa_login 设置本机初始密码"
    if path.parent.name != ".enterprise" or path.parent.is_symlink():
        raise ValueError(hint)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("本机初始化文件必须仅当前用户可读写")
            value = f.read(49)
    except OSError as exc:
        raise ValueError(hint) from exc
    if len(value) != 48:
        raise ValueError("本机初始化文件格式不符")
    return value


def configure_initial_password(root, password):
    if root.name != ".enterprise" or root.is_symlink():
        raise ValueError("请使用项目的独立 .enterprise 目录")
    digest = password_hash(password)
    root.mkdir(mode=0o700, exist_ok=True)
    path = root / "private-admin.hash"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(digest)


def check_location(data, key_file, port):
    folders = {8890: "private5090-lite", 8891: "private5090", 8892: "qa-local-preview"}
    base = data.parent
    if (
        base.name != folders.get(port)
        or base.parent.name != ".enterprise"
        or data != base / "data"
        or key_file != base / "keys" / "storage.key"
        or any(
            p.is_symlink() for p in (base.parent, base, data, key_file.parent, key_file)
        )
    ):
        raise ValueError("私有问答初始账号仅限专用本机资料库及对应端口")


def prepare_login(store, key_file, *, create):
    """Never reset an existing login. Retire the previous bootstrap file after commit."""
    if store.realm != "internal":
        raise ValueError("本机初始账号只适用于独立内部资料库")
    legacy = key_file.with_suffix(".admin.json")
    if create and os.path.lexists(legacy):
        raise ValueError("已有管理凭据文件，禁止覆盖")
    if not create and not os.path.lexists(legacy):
        return False
    old = None
    if not create:
        info = legacy.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
            or info.st_size > 4096
        ):
            raise ValueError("旧管理凭据文件的路径或权限异常，保留原文件")
        try:
            old = json.loads(legacy.read_bytes())
            if (
                not isinstance(old, dict)
                or set(old) != {"id", "token"}
                or not all(isinstance(v, str) and v for v in old.values())
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("无法核对旧管理凭据文件，保留原文件") from None

    changed = False
    with store.lock, store.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if create:
            if c.execute("SELECT 1 FROM users").fetchone():
                raise ValueError("已有账号，禁止重复初始化")
            uid = store._create_user(c, "主管理员", "superadmin", "", 0, "")["id"]
        else:
            uid = old["id"]
            owner = c.execute(
                """SELECT username, password IS NOT NULL AS configured, token_hash
                   FROM users WHERE id=? AND role='superadmin' AND disabled=0
                   AND offboarded_at=0 AND archived_at=0 AND expires=0""",
                (uid,),
            ).fetchone()
            if not owner:
                raise ValueError("无法核对原主管理员，未修改现有账号")
            if owner["configured"] and owner["username"]:
                # Manual setup or an interrupted cleanup. Never reset a changed password.
                uid = None
            elif (
                owner["configured"]
                or owner["username"] is not None
                or not hmac.compare_digest(
                    owner["token_hash"],
                    hashlib.sha256(old["token"].encode()).hexdigest(),
                )
            ):
                raise ValueError("原账号状态与首次凭据不符，保留现有配置")
        if uid is not None:
            if c.execute("SELECT 1 FROM users WHERE username='admin'").fetchone():
                raise ValueError("admin 已被使用，未修改现有账号")
            c.execute(
                "UPDATE users SET username='admin', password=?, token_hash=? WHERE id=?",
                (initial_hash(key_file), secrets.token_hex(32), uid),
            )
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            changed = True
    if changed:
        store.audit(uid, "owner_setup", uid)
    if (
        old is not None
        and os.path.lexists(legacy)
        and os.path.samestat(info, legacy.lstat())
    ):
        legacy.unlink()
    return changed


if __name__ == "__main__":
    from getpass import getpass
    from pathlib import Path
    import sys

    if not sys.stdin.isatty():
        raise SystemExit("请在本机交互终端中设置初始密码。")
    password = getpass("本机新私有库的 admin 初始密码（至少 6 位） ")
    if password != getpass("再次输入密码 "):
        raise SystemExit("两次输入不同。")
    try:
        configure_initial_password(Path.cwd() / ".enterprise", password)
    except FileExistsError:
        raise SystemExit("本机已配置初始密码，未覆盖原设置。") from None
    print("已配置本机私有库初始密码。已设置的账号保持不变。")
