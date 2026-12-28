"""Private delivery channel for subscription verification mail.

This is not a gateway API. The caller can check availability or request one
fixed template. No SMTP settings, messages, account IDs or database handles
are returned. The production channel uses an OS-protected Linux Unix socket.
"""
import collections
import hmac
import json
import os
import re
import secrets
import socket
import socketserver
import stat
import struct
import threading
import time
from pathlib import Path

from . import enterprise_recovery as recovery

_UNAVAILABLE = "共用发件邮箱暂不可用，请联系管理员"
_LIMIT = 2048
_PREFIX = "ANSHE_MAIL_"


def _validate(request):
    if not isinstance(request, dict):
        raise TypeError
    if request == {"operation": "status"}:
        return None
    if set(request) != {"operation", "recipient", "purpose", "code"} or request["operation"] != "send":
        raise ValueError
    if request["purpose"] not in ("bind", "change", "reset") or not re.fullmatch("[0-9]{8}", request["code"]):
        raise ValueError
    return recovery._address(request["recipient"]), request["purpose"], request["code"]


class SubscriptionDelivery:
    """Only the sender process resolves its current SMTP configuration."""

    def __init__(self, provider):
        self.provider = provider
        self.recent = collections.deque()
        self.lock = threading.Lock()

    def __call__(self, request):
        fields = _validate(request)
        settings = self.provider()
        if fields is None:
            return
        with self.lock:
            now = time.monotonic()
            while self.recent and self.recent[0] <= now - 60:
                self.recent.popleft()
            if len(self.recent) >= 30:
                raise recovery.RecoveryUnavailable(_UNAVAILABLE)
            self.recent.append(now)
        address, purpose, code = fields
        recovery.send_recovery_email(settings, address, "commercial", purpose, code)


class SharedSender:
    def __init__(self, submit):
        self.submit = submit

    def check(self):
        self.submit({"operation": "status"})
        return self

    def deliver(self, address, purpose, code):
        self.submit({"operation": "send", "recipient": address, "purpose": purpose, "code": code})


def _peer_uid(connection):
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1]


class _Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        # Never send raw errors (even SMTP errors) or log any part of a request.
        try:
            if self.server.allowed_uid is not None and _peer_uid(self.connection) != self.server.allowed_uid:
                return
            line = self.rfile.readline(_LIMIT + 1)
            if len(line) > _LIMIT or not line.endswith(b"\n"):
                return
            request = json.loads(line)
            if self.server.token and not hmac.compare_digest(request.pop("token"), self.server.token):
                return
            self.server.delivery(request)
            result = b"1"
        except Exception:  # noqa: BLE001 - SMTP errors may include private message data
            result = b"0"
        self.wfile.write(result)


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Connection errors are reported to the caller as unavailable.
        pass


def _safe_directory(path):
    directory = path.parent.stat()
    if not path.is_absolute() or directory.st_mode & 0o022:
        raise ValueError("共用邮件套接字必须位于受保护的绝对路径")
    return directory.st_uid


class Relay:
    def __init__(self, delivery, path=None, allowed_uid=None):
        self.path = path
        if path is None:
            # Only for the local Mac/Windows/Linux combined workbench. The
            # ephemeral token is passed to the subscription library child only.
            server = _Server(("127.0.0.1", 0), _Handler)
            server.token = secrets.token_hex(32)
        else:
            if allowed_uid is None or _safe_directory(path) != os.geteuid():
                raise ValueError("请核对共用邮件套接字目录和服务账号")
            if path.exists():
                existing = path.lstat()
                if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.geteuid():
                    raise ValueError("共用邮件套接字路径已被占用")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1)
                    try:
                        probe.connect(str(path))
                    except ConnectionRefusedError:
                        path.unlink()
                    else:
                        raise ValueError("共用邮件服务已在运行")

            class UnixServer(_Server):
                address_family = socket.AF_UNIX

                def server_bind(self):
                    self.socket.bind(self.server_address)

            server = UnixServer(str(path), _Handler)
            path.chmod(0o660)
            server.token = ""
        self.server = server
        server.delivery = delivery
        server.slots = threading.BoundedSemaphore(8)
        server.allowed_uid = allowed_uid
        self.thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        self.thread.start()

    def local_environment(self):
        return {"ANSHE_MAIL_PORT": str(self.server.server_address[1]), "ANSHE_MAIL_TOKEN": self.server.token}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        if self.path:
            self.path.unlink(missing_ok=True)


def remote_sender(path=None, port=None, token=""):
    def submit(request):
        try:
            if path is None:
                if not token or not port:
                    raise ValueError
                request = {**request, "token": token}
            with socket.socket(socket.AF_UNIX if path else socket.AF_INET, socket.SOCK_STREAM) as conn:
                conn.settimeout(2)
                conn.connect(str(path) if path else ("127.0.0.1", port))
                if path and _peer_uid(conn) != _safe_directory(path):
                    raise ValueError
                conn.settimeout(2 if request["operation"] == "status" else 30)
                conn.sendall(json.dumps(request).encode() + b"\n")
                if conn.recv(1) == b"1":
                    return
        except (OSError, ValueError):
            pass
        raise recovery.RecoveryUnavailable(_UNAVAILABLE)
    return SharedSender(submit)


def configure_library(store):
    if store.realm == "commercial":
        if path := os.getenv("ANSHE_MAIL_SOCKET"):
            store.shared_sender = remote_sender(path=Path(path))
        elif token := os.getenv("ANSHE_MAIL_TOKEN"):
            store.shared_sender = remote_sender(port=int(os.environ["ANSHE_MAIL_PORT"]), token=token)
    elif os.getenv("ANSHE_MAIL_SOCKET") or os.getenv("ANSHE_MAIL_PUBLISH"):
        store.publishes_shared = True


def setup_platform(platform):
    from .enterprise_qq_sender import effective_smtp

    platform.mail_relay = None
    path = os.getenv("ANSHE_MAIL_SOCKET")
    if platform.runtime_mode == "commercial":
        configure_library(platform.stores["commercial"])
        return
    local = platform.runtime_mode == "local"
    if not local and not path:
        return
    owner = platform.stores["internal"]
    owner.publishes_shared = True
    delivery = SubscriptionDelivery(lambda: effective_smtp(owner))
    if local:
        platform.stores["commercial"].shared_sender = SharedSender(delivery)
    else:
        import pwd

        uid = pwd.getpwnam(os.environ["ANSHE_MAIL_CLIENT_USER"]).pw_uid
        platform.mail_relay = Relay(delivery, Path(path), uid)


def library_environment(platform, realm, env):
    if platform.runtime_mode != "local":
        return
    for key in list(env):
        if key.startswith(_PREFIX):
            del env[key]
    if realm == "internal":
        env["ANSHE_MAIL_PUBLISH"] = "1"
    else:
        if platform.mail_relay is None:
            platform.mail_relay = Relay(platform.stores["commercial"].shared_sender.submit)
        env.update(platform.mail_relay.local_environment())
