"""Isolated employee/commercial services. No legacy DATA, cloud model or cross-realm route."""

import re
import argparse, base64, hashlib, json, os, secrets, tempfile, threading, time, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo
from . import deployed_qa
from .enterprise_store import EnterpriseStore, Forbidden, private_model_url
from .enterprise_ingest import parse
from .enterprise_recovery import RecoveryUnavailable
from .assets import VIDEO, VIDEO_LIMIT


def local_completion(url, model, *, timeout=120):
    """Set a per-request limit for this reader only, including CPU test runs."""
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise ValueError("模型请求时限应为 1 至 900 秒的整数")
    url = private_model_url(url)

    def complete(system, payload, config, **kw):
        planning = (config or {}).get("qa_plan_cells")
        if planning is None:
            system += "\n严格只回答问题所要求的范围，不额外扩展其他条款、企业结论或生效状态；一个段落只陈述有对应引用支持的事实。"
        evidence = payload.get("evidence", [])
        aliases = {f"E{i}": item["id"] for i, item in enumerate(evidence, 1)}
        payload = {**payload, "evidence": [{**item, "id": label}
                                          for label, item in zip(aliases, evidence)]}
        # Repeated empty metadata consumes a substantial part of a local context.
        payload["evidence"] = [{k: v for k, v in row.items() if v and k not in ("source_url",)}
                               for row in payload["evidence"]]
        video = bool(evidence) and all(str(item.get("locator", "")).startswith("video[")
                                       for item in evidence)
        if video:
            system += ("\n这些证据是视频的采样画面文字、字幕或转写片段，可能有错字。"
                       "只回答片段支持的内容，无法判断未识别到的画面或整部视频情节。"
                       "用一到两个简短段落概括，每段引用最相关的一至两个短编号，如 E1。"
                       "时间和文件由界面自动显示，不抄入正文。")
        wire = payload
        if (planning is None and (config or {}).get("qa_full_project") is True
                and os.getenv("ANSHE_QA_COMPACT_PROJECT") == "1"):
            from .qa_compact_project import compact
            wire = compact(payload)
            if wire is not payload:
                system += "\n每个文件的 blocks 为有序的[引用编号,位置,原文]。引用只用对应的 E 编号。"
        body = {
            "reasoning_effort": "none",
            "think": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(wire, ensure_ascii=False, separators=(",", ":"))},
            ],
            "max_tokens": 640 if video else 2500,
            "temperature": 0.1,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "grounded_answer",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["paragraphs", "missing"],
                        "properties": {
                            "paragraphs": {
                                "type": "array",
                                "maxItems": 10,
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["text", "evidence_ids"],
                                    "properties": {
                                        "text": {"type": "string"},
                                        "evidence_ids": {
                                            "type": "array",
                                            "minItems": 1,
                                            "items": {
                                                "type": "string",
                                                "enum": [
                                                    e["id"]
                                                    for e in payload.get("evidence", [])
                                                ],
                                            },
                                        },
                                    },
                                },
                            },
                            "missing": {
                                "type": "array",
                                "maxItems": 12,
                                "items": {"type": "string"},
                            },
                        },
                    },
                },
            },
        }
        from .provider import ModelOutputFormatError, ModelOutputTruncated, request_json

        if planning is not None:
            from .qa_program import schema
            body["response_format"] = schema(planning, payload.get("question", ""))
            body["max_tokens"] = 640
        event = kw.get("cancel_event")
        body["stream"] = event is not None
        parsed = request_json(
            {"base_url": url, "model": model, "api_key": ""},
            "/chat/completions",
            body,
            timeout=timeout,
            cancel_event=event,
            trust_environment=False,
        )
        if isinstance(parsed, dict) and parsed.get("_stream_meta", {}).get("provider_error"):
            raise ValueError("模型服务在流式输出中返回错误，本次回答未采用，请稍后重试")
        try:
            choice = parsed["choices"][0]
            if not isinstance(choice, dict):
                raise ValueError("本机模型未返回有效的候选项")
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("本机模型未返回有效的候选项") from exc
        if choice.get("finish_reason") == "length":
            raise ModelOutputTruncated("模型输出达到长度限制，本次未作为完整结果保存，请缩小任务")
        try:
            result = json.loads(choice["message"]["content"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ModelOutputFormatError("本机模型未返回有效的问答内容") from exc
        if not isinstance(result, dict):
            raise ModelOutputFormatError("本机模型未返回有效的问答对象")
        if planning is not None:
            return result
        for paragraph in result.get("paragraphs") or []:
            if isinstance(paragraph, dict) and isinstance(paragraph.get("evidence_ids"), list):
                refs = paragraph["evidence_ids"]
                if not refs or any(not isinstance(ref, str) or ref not in aliases for ref in refs):
                    raise ModelOutputFormatError("模型引用了不存在的资料片段，请重试")
                paragraph["evidence_ids"] = list(dict.fromkeys(aliases[ref] for ref in refs))
                # Strip only citation annotations that match already validated IDs.
                # A bare E-number can be equipment nomenclature, so preserve it.
                if refs and isinstance(paragraph.get("text"), str):
                    ref = "(?:" + "|".join(map(re.escape, set(refs))) + ")"
                    group = ref + r"(?:\s*[,，、]\s*" + ref + ")*"
                    paragraph["text"] = re.sub(
                        r"[（(\[【]\s*(?:证据|来源|引用)?\s*[:：]?\s*" + group + r"\s*[）)\]】]",
                        "", paragraph["text"]
                    ).strip()
        return result

    complete.qa_planning = True
    return complete


def _service_reader(url, model):
    """Allow a CPU deployment to opt in to longer calls without changing test readers."""
    if deployed_qa.enabled():
        return local_completion(deployed_qa.BASE_URL, deployed_qa.MODEL, timeout=deployed_qa.TIMEOUT)
    limit = os.getenv("ENTERPRISE_MODEL_TIMEOUT", "").strip()
    if not limit:
        return local_completion(url, model)
    if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > 900:
        raise ValueError("ENTERPRISE_MODEL_TIMEOUT 应为 1 至 900 的整数秒")
    return local_completion(url, model, timeout=int(limit))


def handler(store, model_url="", model="", jobs=None, gateway=None, wechat=None, *,
            private_password_login=False):
    from .enterprise_payments import manual_codes
    pinned_model = deployed_qa.enabled() or os.getenv("ANSHE_PRIVATE_QA_PINNED") == "1"
    if deployed_qa.enabled():
        if private_password_login:
            raise ValueError("统一部署禁止启用独立私有问答登录")
        model_url, model = deployed_qa.BASE_URL, deployed_qa.MODEL
    codes = manual_codes() if store.realm == "commercial" else {}
    channels = list(codes)
    if gateway:
        channels.append("alipay")
    if wechat:
        channels.append("wechat")
    payment_status = {"payments_configured": bool(channels), "payment_channels": channels,
                      "alipay_sandbox": bool(getattr(gateway, "sandbox", False))}
    limiter = {}
    ip_limit = int(os.environ.get("ENTERPRISE_IP_REQUESTS_PER_MINUTE", "240"))
    if not 1 <= ip_limit <= 10000:
        raise ValueError("IP请求上限应为1—10000")
    download_limit = int(os.environ.get("ENTERPRISE_DOWNLOADS_PER_MINUTE", "10"))
    if not 1 <= download_limit <= 10000:
        raise ValueError("下载频率上限应为1—10000")
    limit_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def reply(
            self,
            value,
            status=200,
            kind="application/json; charset=utf-8",
            headers=None,
        ):
            raw = (
                value
                if isinstance(value, bytes)
                else json.dumps(value, ensure_ascii=False).encode()
            )
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; script-src 'self'; style-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
            )
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(raw)

        def remote_ip(self):
            import ipaddress

            direct = self.client_address[0]
            trusted = {
                x.strip()
                for x in os.environ.get("ENTERPRISE_TRUSTED_PROXY", "").split(",")
                if x.strip()
            }
            forwarded = self.headers.get("X-Forwarded-For", "")
            if direct in trusted and forwarded and "," not in forwarded:
                try:
                    return str(ipaddress.ip_address(forwarded.strip()))
                except ValueError:
                    pass
            return direct

        def do_GET(self):
            self.run_request(False)

        def do_POST(self):
            self.run_request(True)

        def read_body(self, form=False, limit=None, binary=False):
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("不接受分块请求")
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                raise Forbidden("禁止跨站调用")
            size = int(self.headers.get("Content-Length", "0"))
            maximum = (
                280_000_000
                if urlsplit(self.path).path in {"/api/upload", "/api/bulk-update"}
                else 2_000_000
            )
            if not 0 < size <= (limit or maximum):
                raise ValueError("请求体大小无效")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("请求体不完整")
            if binary:
                return raw
            if form:
                pairs = parse_qs(
                    raw.decode(), keep_blank_values=True, strict_parsing=True
                )
                if any(len(v) != 1 for v in pairs.values()):
                    raise ValueError("重复支付通知参数")
                return {k: v[0] for k, v in pairs.items()}
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("请求必须为对象")
            return body

        def limited(self, key, maximum, seconds, record=True):
            with limit_lock:
                now = time.monotonic()
                window = limiter.get(key, [])
                window = [t for t in window if t > now - seconds]
                if len(window) >= maximum:
                    return True
                if record:
                    window.append(now)
                limiter[key] = window
                if len(limiter) > 10000:
                    for old in list(limiter)[:1000]:
                        limiter.pop(old, None)
            return False

        def run_request(self, post):
            with store.request_context(self.remote_ip(), self.headers.get("User-Agent", "")):
                self._run_request(post)

        def _run_request(self, post):
            nonlocal model_url, model
            u = None
            path = urlsplit(self.path).path
            q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            try:
                self.connection.settimeout(180)
                if path.startswith("/api/") and self.limited(
                    ("ip", self.remote_ip()), ip_limit, 60
                ):
                    self.close_connection = True
                    store.audit("anonymous", "rate_limit", path, "denied")
                    return self.reply(
                        {"error": "当前网络请求过于频繁，请稍后重试"}, 429
                    )
                if not post and path.startswith("/assets/"):
                    relative = path.removeprefix("/assets/")
                    target = Path(__file__).resolve().parent.parent / "web" / relative
                    if relative != "brand-mark.svg" and not (
                        relative.startswith("ui-icons/")
                        and "/" not in relative.removeprefix("ui-icons/")
                        and relative.endswith(".svg")
                    ):
                        raise Forbidden("素材路径无效")
                    if not target.is_file():
                        return self.reply({"error": "素材不存在"}, 404)
                    return self.reply(target.read_bytes(), kind="image/svg+xml")
                if not post and path in {"/", "/console.js", "/console.css", "/registration.js"}:
                    name = {
                        "/": "enterprise.html",
                        "/console.js": "enterprise.js",
                        "/registration.js": "registration.js",
                        "/console.css": "console.css",
                    }[path]
                    kind = {
                        "/": "text/html; charset=utf-8",
                        "/console.js": "application/javascript; charset=utf-8",
                        "/registration.js": "application/javascript; charset=utf-8",
                        "/console.css": "text/css; charset=utf-8",
                    }[path]
                    return self.reply(
                        (
                            Path(__file__).resolve().parent.parent / "web" / name
                        ).read_bytes(),
                        kind=kind,
                    )
                if path == "/api/login-options" and not post:
                    options = {"registration_enabled": store.registration_enabled()}
                    if private_password_login:
                        options["private_password_login"] = True
                    return self.reply(options)
                if path in {"/api/recovery/request", "/api/recovery/reset"} and post:
                    if self.headers.get("Sec-Fetch-Site") == "cross-site":
                        raise Forbidden("禁止跨站操作")
                    if self.limited((path, self.remote_ip()), 10, 300):
                        self.close_connection = True
                        store.audit("anonymous", "rate_limit", path, "denied")
                        return self.reply({"error": "请求过多，请稍后重试"}, 429,
                                          headers={"Retry-After": "300"})
                    v = self.read_body(limit=16000)
                    if v.get("realm", store.realm) != store.realm or q.get("realm", store.realm) != store.realm:
                        raise ValueError("请核对账号类型")
                    if path == "/api/recovery/request":
                        return self.reply(store.password_reset_start(v["username"], v["email"]))
                    return self.reply(store.password_reset_finish(
                        v["username"], v["email"], v["code"], v["password"]
                    ))
                if path == "/api/register" and post:
                    if not store.registration_enabled():
                        self.close_connection = True
                        return self.reply({"error": "当前入口未开放订阅注册"}, 404)
                    if self.headers.get("Sec-Fetch-Site") == "cross-site":
                        raise Forbidden("禁止跨站注册")
                    ip = self.remote_ip()
                    if self.limited(("register", ip), 5, 300):
                        store.audit("anonymous", "rate_limit", path, "denied")
                        self.close_connection = True
                        return self.reply({"error": "注册请求过多，请5分钟后重试"}, 429,
                                          headers={"Retry-After": "300"})
                    try:
                        result = store.register_customer(
                            self.read_body(limit=16000), ip, self.headers.get("User-Agent", "")
                        )
                    except ValueError:
                        store.audit("anonymous", "customer_register_denied", outcome="denied", ip=ip)
                        raise
                    return self.reply(result, 201)
                if path == "/api/login" and post:
                    if self.limited(("login", self.remote_ip()), 8, 300, record=False):
                        store.audit("anonymous", "rate_limit", path, "denied")
                        self.close_connection = True
                        return self.reply({"error": "登录尝试过多，请5分钟后再试"}, 429)
                    v = self.read_body()
                    try:
                        return self.reply(store.login(v["username"], v["password"]))
                    except Forbidden:
                        self.limited(("login", self.remote_ip()), 8, 300)
                        store.audit(
                            "anonymous",
                            "login_denied",
                            outcome="denied",
                            ip=self.remote_ip(),
                            device=self.headers.get("User-Agent", ""),
                        )
                        raise
                if path == "/api/payment/wechat/notify" and post:
                    if store.realm != "commercial" or not wechat:
                        raise Forbidden("微信支付未启用")
                    wechat.notify(store, self.headers, self.read_body(limit=64000, binary=True))
                    return self.reply({"code": "SUCCESS", "message": "成功"})
                if path == "/api/payment/notify" and post:
                    if store.realm != "commercial" or gateway is None:
                        raise Forbidden("支付服务未启用")
                    store.paid_notification(gateway, self.read_body(form=True))
                    return self.reply(b"success", kind="text/plain")
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                billing_paths = {
                    "/api/status",
                    "/api/me",
                    "/api/plans",
                    "/api/orders",
                    "/api/subscription",
                    "/api/checkout", "/api/payment/cancel", "/api/payment/report", "/api/payment/status",
                    "/api/logout", "/api/password", "/api/recovery/info",
                    "/api/recovery/bind-request", "/api/recovery/bind-confirm",
                    "/api/recovery/change-request", "/api/recovery/change-confirm",
                }
                u = store.auth(token, allow_expired=path in billing_paths)
                if self.headers.get("X-Anshe-Customer-API") == "1" and (
                    store.realm != "commercial" or u["role"] != "customer" or u.get("_scopes") is None
                ):
                    raise Forbidden("客户接口只接受订阅账号的 API 密钥")
                if (path == "/api/password" or path.startswith("/api/recovery/")) and u.get("_scopes") is not None:
                    raise Forbidden("请使用本人账号登录后操作")
                if self.limited(("user", u["id"]), 60, 60):
                    store.audit(u["id"], "rate_limit", path, "denied")
                    self.close_connection = True
                    return self.reply({"error": "请求过于频繁，请稍后再试"}, 429)
                # API scopes narrow role permissions, never replace them.
                required = {
                    "/api/search": "search",
                    "/api/ask": "ask",
                    "/api/compose": "ask",
                    "/api/job-result": "ask",
                    "/api/jobs": "ask",
                    "/api/cancel-job": "ask",
                    "/api/preview": "preview",
                    "/api/page": "preview",
                    "/api/frame-text": "preview",
                    "/api/video-match": "preview",
                    "/api/preview-status": "preview",
                    "/api/reading-guide": "preview",
                    "/api/video": "preview",
                    "/api/history": "preview",
                    "/api/compare": "preview",
                    "/api/metadata": "preview",
                    "/api/download": "download",
                    "/api/documents": "documents",
                    "/api/categories": "manage" if post else "documents",
                    "/api/me": None,
                    "/api/status": None,
                }.get(path, "manage")
                if (
                    u.get("_scopes") is not None
                    and required
                    and required not in u["_scopes"]
                ):
                    raise Forbidden("API凭据不包含此操作范围")
                if store.free_customer(u) and (
                    (post and path in {"/api/ask", "/api/compose"})
                    or (not post and path == "/api/download")
                ):
                    self.close_connection = True
                    store.audit(u["id"], "subscription_required", path, "denied", self.remote_ip())
                    return self.reply({
                        "error": "下载知识库原件需要开通订阅" if not post else "知识问答需要开通订阅",
                        "code": "subscription_required",
                    }, 402)
                store.audit(
                    u["id"],
                    "api_request" if u.get("_scopes") is not None else "request",
                    path,
                    ip=self.remote_ip(),
                    device=self.headers.get("User-Agent", ""),
                )
                if path == "/api/upload-video" and post:
                    self.close_connection = True
                    if not jobs or store.realm != "internal":
                        raise Forbidden("视频入库仅限启用解析任务的内部库")
                    department = q.get("department", "")
                    store.admin(u, department)
                    name = q.get("name", "")
                    if (not name or len(name) > 200 or Path(name).name != name or "\\" in name
                            or "\x00" in name or Path(name).suffix.lower() not in VIDEO):
                        raise ValueError("请选择支持的视频文件")
                    if q.get("id"):
                        current = store.document(q["id"])
                        store.admin(u, current["department"])
                        if (current["classification"] != "internal" or current["department"] != department
                                or Path(current["name"]).suffix.lower() != Path(name).suffix.lower()):
                            raise ValueError("视频更新需要同部门、相同格式的内部资料")
                    origin = self.headers.get("Origin")
                    if ((origin and urlsplit(origin).netloc != self.headers.get("Host"))
                            or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                        raise Forbidden("禁止跨站操作")
                    if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                        raise ValueError("请提供视频文件大小")
                    size = int(self.headers["Content-Length"])
                    if not 0 < size <= VIDEO_LIMIT:
                        raise ValueError("单个视频须大于 0 且不超过 512 MB")
                    result = jobs.submit_video(u, {"name": name, "department": department,
                                               "classification":"internal", "id":q.get("id")}, self.rfile, size)
                    return self.reply(result, 202)
                if path.startswith("/api/recovery/"):
                    if self.headers.get("Sec-Fetch-Site") == "cross-site":
                        raise Forbidden("禁止跨站操作")
                    if post and self.limited((path, u["id"]), 5 if "/sender" in path else 12, 300):
                        self.close_connection = True
                        return self.reply({"error": "操作过于频繁，请稍后重试"}, 429)
                    v = self.read_body(limit=16000) if post else {}
                else:
                    v = self.read_body() if post else {}
                if path == "/api/me":
                    return self.reply(
                        {k: x for k, x in u.items() if not k.startswith("_")}
                    )
                if path == "/api/logout" and post:
                    store.logout(u, token)
                    return self.reply({"ok": True})
                if path == "/api/recovery/info" and not post:
                    return self.reply(store.recovery_info(u))
                if path == "/api/recovery/bind-request" and post:
                    return self.reply(store.bind_email_start(u, v["email"], v["current_password"]))
                if path == "/api/recovery/bind-confirm" and post:
                    return self.reply(store.bind_email_confirm(u, v["email"], v["code"]))
                if path in {"/api/recovery/change-request", "/api/recovery/change-confirm"} and post:
                    confirm = path.endswith("-confirm")
                    expected = {"email", "code", "password"} if confirm else {"email"}
                    if set(v) != expected:
                        raise ValueError("请只提交当前账号所需的邮箱改密信息")
                    if confirm:
                        return self.reply(store.password_change_finish(u, v["email"], v["code"], v["password"]))
                    return self.reply(store.password_change_start(u, v["email"]))
                if path == "/api/recovery/sender":
                    from .enterprise_qq_sender import configure_sender, remove_sender, sender_info

                    store.admin(u)
                    if not post:
                        return self.reply(sender_info(store, u))
                    if v.get("operation") == "remove":
                        return self.reply(remove_sender(store, u, v["current_password"]))
                    if v.get("operation") == "configure":
                        return self.reply(configure_sender(
                            store, u, v["email"], v["authorization"], v["current_password"]
                        ))
                    raise ValueError("请选择发件邮箱操作")
                if path == "/api/password" and post:
                    store.set_password(
                        u, v.get("user_id", u["id"]), v["username"], v["password"],
                        current_password=v.get("current_password"),
                    )
                    return self.reply({"ok": True, "login_required": True})
                if path == "/api/model":
                    store.admin(u)
                    if post:
                        if pinned_model:
                            raise Forbidden("本实例由启动脚本指定模型，禁止在网页中更改")
                        new_url = private_model_url(v["url"])
                        new_model = str(v["model"])
                        if not new_model or len(new_model) > 200:
                            raise ValueError("模型名称无效")
                        reader = _service_reader(new_url, new_model)
                        target = store.root / "model-config.aesgcm"
                        target.write_bytes(
                            store.seal(
                                json.dumps({"url": new_url, "model": new_model}).encode(),
                                store.realm + ":model-config",
                            )
                        )
                        os.chmod(target, 0o600)
                        model_url, model = new_url, new_model
                        if jobs:
                            jobs.complete = reader
                        store.audit(u["id"], "model_config")
                    return self.reply({"url": model_url, "model": model})
                if path == "/api/status" and not post:
                    if u["role"] == "customer" and not store.workspace_access(u):
                        return self.reply({
                            "realm": store.realm, "role": u["role"], "billing_only": True,
                            **payment_status,
                        })
                    from .enterprise_media import capabilities

                    return self.reply(
                        {
                            "realm": store.realm,
                            "storage": "独立数据库 / AES256-GCM文件与证据 / 独立ACL向量索引",
                            "role": u["role"],
                            "free_tier": store.free_customer(u),
                            "local_model_configured": bool(model_url and model),
                            "capabilities": capabilities(),
                            **payment_status,
                            "release": "企业资料库开发版 · 待真实样本与生产验收",
                        }
                    )
                if path == "/api/documents" and not post:
                    docs = store.filtered_catalog(u, q)
                    store.audit(u["id"], "view_catalog", str(len(docs)))
                    return self.reply(docs)
                if path == "/api/trash" and not post:
                    return self.reply(store.trash(u))
                if path == "/api/category-delete" and post:
                    return self.reply(store.delete_category(u, v["category_id"]))
                if path == "/api/categories":
                    return self.reply(
                        store.save_category(u, **v) if post else store.categories(u)
                    )
                if path == "/api/batch-documents" and post:
                    return self.reply(store.change_documents(u, **v))
                if path == "/api/batch-grants" and post:
                    return self.reply(store.batch_grants(u, **v))
                if path == "/api/users" and not post:
                    store.admin(u, u.get("department", ""))
                    with store.connect() as c:
                        rows = [
                            dict(r)
                            for r in c.execute(
                                "SELECT id,name,username,role,department,disabled,expires,plan,org_id,offboarded_at,archived_at FROM users"
                            )
                            if u["role"] == "superadmin"
                            or (
                                r["department"] == u["department"]
                                and r["role"] == "employee"
                            )
                        ]
                    return self.reply(rows)
                if path == "/api/users" and post:
                    credentials = store.create_user(u, **v)
                    return self.reply(credentials, 201)
                if path == "/api/role" and post:
                    store.change_role(u, v["id"], v["role"], v.get("department", ""))
                    return self.reply({"ok": True})
                if path == "/api/archive-employee" and post:
                    return self.reply(store.archive_employee(u, v["id"]))
                if path == "/api/offboard" and post:
                    return self.reply(store.offboard(u, v["id"]))
                if path == "/api/account" and post:
                    store.set_account(u, v["id"], v.get("disabled"), v.get("expires"))
                    return self.reply({"ok": True})
                if path == "/api/grants" and not post:
                    doc = store.document(q["id"])
                    store.admin(u, doc["department"])
                    with store.connect() as c:
                        grants = {r["user_id"]: r["mode"] for r in c.execute(
                            """SELECT g.user_id,g.mode,u.department FROM grants g
                               JOIN users u ON u.id=g.user_id WHERE g.document_id=?""", (doc["id"],))
                                  if u["role"] == "superadmin" or r["department"] == u["department"]}
                    store.audit(u["id"], "view_grants", doc["id"])
                    return self.reply(grants)
                if path == "/api/grants" and post:
                    store.grant(u, v["document_id"], v["user_id"], v["mode"])
                    return self.reply({"ok": True})
                if path == "/api/approve" and post:
                    store.approve(u, v["id"])
                    return self.reply({"ok": True})
                if path == "/api/api-keys":
                    return self.reply(
                        store.create_api_key(u, **v) if post else store.api_keys(u)
                    )
                if path == "/api/revoke-key" and post:
                    store.revoke_api_key(u, v["id"])
                    return self.reply({"ok": True})
                if path == "/api/organizations":
                    if post:
                        return self.reply(store.organization(u, **v))
                    with store.connect() as c:
                        return self.reply(
                            [
                                dict(r)
                                for r in c.execute("SELECT * FROM organizations")
                                if r["owner_id"] == u["id"] or u["role"] == "superadmin"
                            ]
                        )
                if path == "/api/members" and post:
                    return self.reply(store.add_org_member(u, **v))
                if path == "/api/export-files" and post:
                    if u.get("_scopes") is not None and "download" not in u["_scopes"]:
                        raise Forbidden("凭据未授予下载权限")
                    return self.reply(
                        store.export_files(u, v["ids"]),
                        kind="application/zip",
                        headers={
                            "Content-Disposition": 'attachment; filename="documents.zip"'
                        },
                    )
                if path == "/api/bulk-update" and post:
                    if not jobs:
                        raise ValueError("任务队列未启用")
                    return self.reply(jobs.bulk_update(u, v["files"]), 202)
                if path == "/api/upload" and post:
                    store.admin(u, v.get("department", ""))
                    if (
                        store.realm == "commercial"
                        and v.get("classification") != "public_regulation"
                    ):
                        raise Forbidden("商用域禁止内部资料")
                    name = v["name"]
                    if (
                        not isinstance(name, str)
                        or Path(name).name != name
                        or len(name) > 200
                    ):
                        raise ValueError("文件名无效")
                    if len(v["content_base64"]) > 270_000_000:
                        raise ValueError("文件超过200MB")
                    if jobs:
                        return self.reply(jobs.submit(u, "upload", v), 202)
                    raw = base64.b64decode(v["content_base64"], validate=True)
                    v["metadata"] = {"source_url": (v.get("metadata") or {}).get("source_url", "")}
                    if store.realm == "commercial":
                        from .enterprise_regulations import fetch_official

                        meta = v.get("metadata", {})
                        snapshot = fetch_official(meta.get("source_url", ""))
                        if snapshot["raw"] != raw:
                            raise Forbidden("上传内容与政府来源原文件不一致")
                        meta.update(
                            source_url=snapshot["url"],
                            source_attestation=store.public_attestation(
                                raw, snapshot["url"]
                            ),
                            fetched_at=snapshot["at"],
                        )
                        v["metadata"] = meta
                    with tempfile.TemporaryDirectory(prefix="safety-ingest-") as temp:
                        p = Path(temp) / name
                        p.write_bytes(raw)
                        chunks = parse(p)
                    if not chunks and store.realm == "commercial":
                        raise ValueError("未提取出公开法规正文")
                    meta = {**(v.get("metadata") or {}),
                            "parse_status": "searchable" if chunks else "original_only"}
                    return self.reply(
                        store.ingest(
                            u,
                            name,
                            raw,
                            chunks,
                            v.get("department", ""),
                            v.get("classification", "internal"),
                            v.get("id"),
                            meta,
                        )
                    )
                if path == "/api/updates" and not post:
                    return self.reply(store.regulation_updates(u))
                if path == "/api/video-match" and post:
                    from .video_search import guide_matches
                    did = q["id"]
                    doc = store.document(did)
                    if not store.can_read_text(u, doc):
                        raise Forbidden("当前权限不允许读取原文")
                    if int(v["revision"]) != doc["current_revision"]:
                        raise ValueError("资料版本已变化，请重新打开")
                    if self.limited(("video-match", u["id"]), 60, 60):
                        return self.reply({"error": "搜索过于频繁，请稍后再试"}, 429)
                    return self.reply(guide_matches(store.revision(u, did, doc["current_revision"]), v))
                if path == "/api/preview-status" and not post:
                    doc = store.document(q["id"])
                    mode = store.mode(u, doc)
                    if mode not in {"preview", "download"}:
                        raise Forbidden("预览授权已撤回")
                    return self.reply({"revision": doc["current_revision"],
                                       "text_access": store.can_read_text(u, doc)})
                if path == "/api/jobs" and not post:
                    return self.reply(jobs.list(u, max(0, int(q.get("offset", 0)))) if jobs else [])
                if path == "/api/cancel-job" and post:
                    if not jobs:
                        raise ValueError("任务队列未启用")
                    jobs.cancel(u, v["id"])
                    return self.reply({"ok": True})
                if (
                    path
                    in {
                        "/api/preview",
                        "/api/reading-guide",
                        "/api/page",
                        "/api/frame-text",
                        "/api/video",
                        "/api/download",
                        "/api/history",
                        "/api/compare",
                        "/api/metadata",
                    }
                    and not post
                ):
                    did = q["id"]
                    revision = q.get("revision")
                    if path in {"/api/preview", "/api/frame-text", "/api/compare", "/api/metadata", "/api/history"}:
                        if not store.can_read_text(u, store.document(did)):
                            raise Forbidden("当前权限不允许读取原文或修订记录")
                    raw_guide = path == "/api/reading-guide" and store.can_read_text(u, store.document(did))
                    if ((raw_guide or path in {"/api/download", "/api/frame-text", "/api/preview", "/api/compare", "/api/metadata"})
                            and u["role"] != "superadmin"
                            and self.limited(("original", u["id"]), download_limit, 60)):
                        store.audit(u["id"], "original_rate_limit", path + ":" + did, "denied")
                        return self.reply({"error": "原件和正文读取过于频繁，请一分钟后再试"}, 429,
                                          headers={"Retry-After": "60"})
                    if path == "/api/reading-guide":
                        return self.reply(store.reading_guide(u, did))
                    if path == "/api/history":
                        return self.reply(store.history(u, did))
                    if path == "/api/compare":
                        return self.reply(
                            store.compare(u, did, q["before"], q["after"])
                        )
                    if path == "/api/metadata":
                        result = store.document_metadata(u, did, revision)
                        store.audit(u["id"], "view_metadata", did)
                        return self.reply(result)
                    if path == "/api/download":
                        return self.reply(
                            store.revision(u, did, revision, True),
                            kind="application/octet-stream",
                            headers={"Content-Disposition": "attachment"},
                        )
                    watermark = (
                        (u.get("username") or u["name"])
                        + " / "
                        + u["id"][:8]
                        + " / "
                        + datetime.now(ZoneInfo("Asia/Shanghai")).strftime(
                            "%Y-%m-%d %H:%M:%S"
                        )
                    )
                    if path == "/api/preview":
                        number = int(revision or store.document(did)["current_revision"])
                        result = {"blocks": store.revision(u, did, number), "watermark": watermark}
                        meta = store.document_metadata(u, did, number)
                        if "video" in meta:
                            result.update(video=meta["video"], revision=number)
                        return self.reply(result)
                    from .enterprise_media import (
                        OFFICE,
                        office_pdf,
                        cad_page,
                        pdf_page,
                        preview,
                        watermark as stamp,
                        video_clip,
                    )

                    doc = store.document(did)
                    if store.mode(u, doc) not in {"preview", "download"}:
                        raise Forbidden("无原件预览权限")
                    number = int(revision or doc["current_revision"])
                    def check_preview():
                        current = store.document(did)
                        latest_user = store.auth(token)
                        if store.mode(latest_user, current) not in {"preview", "download"}:
                            raise Forbidden("预览权限已变更")
                        if number != current["current_revision"] and not store.can_read_text(latest_user, current):
                            raise Forbidden("仅可预览当前已启用版本")

                    check_preview()
                    metadata = store.document_metadata(u, did, number)
                    filename = metadata.get("original_name") or doc["name"]
                    page = int(q.get("page", 1))
                    if path == "/api/page" and Path(filename).suffix.lower() in OFFICE:
                        image, count = pdf_page(office_pdf(store, did, number, filename), page)
                    else:
                        with store.connect() as c:
                            r = c.execute(
                                "SELECT blob FROM revisions WHERE document_id=? AND revision=?",
                                (did, number),
                            ).fetchone()
                        if not r:
                            raise ValueError("版本不存在")
                        aad = f"{store.realm}:{did}:{number}"
                        # Video decoders use a path. Keep large originals out of process memory.
                        ext = Path(filename).suffix.lower()
                        raw = None
                        if ext not in VIDEO:
                            raw = store.original_bytes(r[0], aad)
                            ext = Path(store.revision_filename(doc, raw, metadata)).suffix.lower()
                        if path in ("/api/video", "/api/frame-text") and ext not in VIDEO:
                            raise ValueError("此文件不是视频")
                        if ext == ".pdf":
                            image, count = pdf_page(raw, page)
                        else:
                            with tempfile.TemporaryDirectory(prefix="safety-original-preview-") as temp:
                                p = Path(temp) / ("original" + ext)
                                if raw is None:
                                    with p.open("xb") as output:
                                        store._decrypt_original(r[0], aad, output)
                                else:
                                    p.write_bytes(raw)
                                if path == "/api/video":
                                    seconds = int(q.get("seconds", 120))
                                    del raw
                                    clip = video_clip(p, float(q.get("offset", 0)), watermark, seconds)
                                    check_preview()
                                    store.audit(u["id"], "preview_video", f"{did}:v{number}:s{float(q.get('offset', 0))}")
                                    return self.reply(clip, kind="video/mp4", headers={"X-Document-Revision": number})
                                if ext == ".dwg":
                                    image, count = cad_page(store, did, number, p, page)
                                else:
                                    image, count = preview(p, page)
                    if path == "/api/frame-text":
                        from .enterprise_media import ocr
                        text = ocr(image)
                        check_preview()
                        if not store.can_read_text(store.auth(token), store.document(did)):
                            raise Forbidden("当前权限不允许读取画面文字")
                        store.audit(u["id"], "video_frame_text", f"{did}:v{number}:p{page}")
                        return self.reply({"text": text, "revision": number})
                    stamped = stamp(image, watermark, cad=True) if Path(filename).suffix.lower() == ".dwg" else stamp(image, watermark)
                    check_preview()
                    store.audit(u["id"], "preview_original", f"{did}:v{number}:p{page}")
                    return self.reply(
                        stamped,
                        kind="image/jpeg",
                        headers={"X-Page-Count": count, "X-Document-Revision": number},
                    )
                if path == "/api/metadata" and post:
                    d = store.document(v["id"])
                    store.admin(u, d["department"])
                    values = v["metadata"]
                    if not isinstance(values, dict) or not set(values) <= {
                        "validity_status",
                        "version",
                        "effective_date",
                        "effective_to",
                        "applicability",
                        "source_url",
                        "review_note",
                    }:
                        raise ValueError("元数据字段无效")
                    if values.get("validity_status", "unknown") not in {
                        "unknown",
                        "current",
                        "repealed",
                        "revised",
                        "superseded", "upcoming",
                    }:
                        raise ValueError("有效状态无效")
                    meta = store.document_metadata(u, d["id"])
                    if not all(isinstance(value, str) for value in values.values()):
                        raise ValueError("法规信息须为文本")
                    if "effective_date" in values:
                        meta.pop("effective_from", None)
                    meta.update(values)
                    start = meta.get("effective_date") or meta.get("effective_from")
                    end = meta.get("effective_to")
                    try:
                        for value in (start, end):
                            if value and datetime.strptime(value, "%Y-%m-%d").date().isoformat() != value:
                                raise ValueError
                    except ValueError as exc:
                        raise ValueError("请填写正确的日期，格式为 YYYY-MM-DD") from exc
                    if start and end and start > end:
                        raise ValueError("有效截止日期不能早于实施日期")
                    result = store.ingest(
                        u,
                        d["name"],
                        store.revision(u, d["id"], download=True),
                        store.revision(u, d["id"]),
                        d["department"],
                        d["classification"],
                        d["id"],
                        meta,
                    )
                    return self.reply(result)
                if path == "/api/job-result" and not post:
                    if not jobs:
                        raise ValueError("任务队列未启用")
                    return self.reply(jobs.result(u, q["id"]))
                if path == "/api/rollback" and post:
                    return self.reply(store.rollback(u, v["id"], int(v["revision"])))
                if path == "/api/evaluate" and post:
                    return self.reply(
                        store.evaluate_retrieval(u, v["cases"], v.get("k", 5))
                    )
                if path == "/api/search" and post:
                    return self.reply(
                        store.search(u, v["query"], filters=v.get("filters"), limit=v.get("limit", 20))
                    )
                if path in {"/api/ask", "/api/compose"} and post:
                    if not model_url or not model:
                        raise ValueError("尚未配置独立内网模型，禁止回退到旧版云模型")
                    from .enterprise_qa import answer_question

                    if path == "/api/ask" and v.get("async"):
                        if not jobs:
                            raise ValueError("任务队列未启用")
                        return self.reply(
                            jobs.submit(
                                u,
                                "answer",
                                {"query": v["query"], "filters": v.get("filters", {})},
                            ),
                            202,
                        )
                    if path == "/api/compose" and (v.get("async") or v.get("task") in ("summary_joint", "plan_joint")):
                        if not isinstance(v.get("filters", {}), dict):
                            raise ValueError("请检查检索筛选条件")
                        if not jobs:
                            raise ValueError("任务队列未启用")
                        return self.reply(
                            jobs.submit(
                                u,
                                "compose",
                                {
                                    "ids": v.get("filters", {}).get("ids", []),
                                    "filters": v.get("filters") or {},
                                    "query": v["query"],
                                    "task": v.get("task"),
                                },
                            ),
                            202,
                        )
                    query = v["query"]
                    if path == "/api/compose":
                        if v.get("task") not in {"summary", "interpret", "plan"}:
                            raise ValueError("选择总结、条款解读或预案草稿")
                        query = {
                            "summary": "归纳以下主题，逐条列出来源和无法确定的内容：",
                            "interpret": "解释以下条款的要求、适用边界及依据：",
                            "plan": "编制以下主题的应急预案草稿；缺少组织、联系方式、现场条件时明确留待补充，禁止编造：",
                        }[v["task"]] + query
                    kwargs = {"qa": True}
                    if path == "/api/compose":
                        kwargs["reusable"] = True
                    if v.get("filters"):
                        kwargs["filters"] = v["filters"]
                    evidence = store.search(u, query, **kwargs)["results"]
                    answer = answer_question(
                        query, evidence, {}, store=store, user=u, complete=_service_reader(model_url, model)
                    )
                    store.auth(token)
                    return self.reply(
                        {
                            k: answer.get(k, [])
                            for k in (
                                "paragraphs",
                                "missing",
                                "sources",
                                "validity_warnings",
                            )
                        }
                    )
                if path == "/api/regulation-search" and post:
                    from .enterprise_regulation_search import search_regulations

                    store.admin(u)
                    online = v.get("online", False)
                    if online is True and self.limited(("regulation-search", u["id"]), 12, 60):
                        return self.reply({"error": "联网搜索频繁，请稍后再试或先查本库"}, 429)
                    return self.reply(search_regulations(store, u, v.get("query"), online=online))
                if path == "/api/regulation-topics" and not post:
                    store.admin(u)
                    from .public_research import recommendations
                    context = q.get("topics", "")[:120]
                    with store.connect() as conn:
                        rows = conn.execute("""
                            SELECT id,name,current_revision FROM documents
                            WHERE classification='public_regulation' AND status='approved'
                            ORDER BY rowid DESC LIMIT 40
                        """).fetchall()
                    updates = []
                    for row in rows:
                        meta = store.document_metadata(u, row["id"], row["current_revision"])
                        title = row["name"].rsplit(".", 1)[0]
                        updates.append({"title": title, "query": title + " 修订 废止",
                                        "reason": "库内版本：" + (meta.get("version") or "未注明")})
                    return self.reply({"topics": recommendations(context), "updates": updates})
                if path == "/api/feed-recommendations":
                    store.admin(u)
                    from .enterprise_regulations import RECOMMENDED_FEEDS

                    return self.reply(RECOMMENDED_FEEDS)
                if path == "/api/feeds":
                    return self.reply(
                        store.save_feed(u, **v) if post else store.feeds(u)
                    )
                if path == "/api/check-feed" and post:
                    if not jobs:
                        raise ValueError("任务队列未启用")
                    return self.reply(jobs.submit(u, "feed", {"feed_id": v["id"]}), 202)
                if path == "/api/snapshots" and not post:
                    return self.reply(store.snapshots(u, q["feed_id"]))
                if path == "/api/snapshot" and not post:
                    return self.reply(store.snapshot(u, q["id"]))
                if path == "/api/notices":
                    return self.reply(
                        store.notice(u, **v) if post else store.notices(u)
                    )
                if path == "/api/messages":
                    return self.reply(
                        store.message(u, v["content"]) if post else store.messages(u)
                    )
                if path == "/api/reply-message" and post:
                    store.reply_message(u, v["id"], v["reply"])
                    return self.reply({"ok": True})
                if path == "/api/statistics" and not post:
                    return self.reply(store.statistics(u))
                if path == "/api/audit-verify" and not post:
                    return self.reply(store.verify_audit(u))
                if path == "/api/audit" and not post:
                    return self.reply(store.audit_page(u, q) if q.get("view") == "page" else store.logs(u))
                if path == "/api/audit-export" and not post:
                    csv = q.get("format") == "csv"
                    result = store.audit_export(
                        u, q.get("after", 0), q.get("limit", 1000), csv, q.get("all") == "1", q.get("through")
                    )
                    return self.reply(
                        result,
                        headers={"Content-Disposition": "attachment; filename=audit.csv"} if csv else {},
                        kind="text/csv; charset=utf-8"
                        if csv
                        else "application/json; charset=utf-8",
                    )
                if path == "/api/plans":
                    return self.reply(store.save_plan(u, v) if post else store.plans(u))
                if path == "/api/subscription" and not post:
                    return self.reply(store.subscription(u))
                if path == "/api/orders":
                    return self.reply(
                        {**store.order(u, v["plan_id"], v["period"]), "server_time": time.time(), **payment_status}
                        if post
                        else store.orders(u)
                    )
                if path == "/api/payment/cancel" and post:
                    return self.reply(store.cancel_order(u, v["id"]))
                if path == "/api/payment/report" and post:
                    return self.reply(store.report_transfer(u, v["id"], v.get("note", "")))
                if path == "/api/payment/review" and post:
                    return self.reply(store.review_transfer(u, v))
                if path == "/api/payment/status" and not post:
                    order = store.get_order(u, q["id"])
                    return self.reply({"status": order["status"], "expires": order["expires"], "server_time": time.time()})
                if path == "/api/checkout" and post:
                    channel = v.get("channel", "alipay")
                    if channel not in channels:
                        raise ValueError("该支付渠道未启用")
                    order = store.bind_checkout(u, v["id"], channel)
                    if channel == "alipay":
                        return self.reply({"url": gateway.checkout(order)})
                    image = wechat.checkout(order) if channel == "wechat" else codes[channel]
                    return self.reply(image, kind="image/png")
                return self.reply({"error": "接口不存在"}, 404)
            except Forbidden as e:
                store.audit(
                    u["id"] if u else "anonymous",
                    "denied",
                    path + (":" + q["id"] if re.fullmatch("[a-f0-9]{32}", q.get("id", "")) else ""),
                    "denied",
                    self.remote_ip(),
                    self.headers.get("User-Agent", ""),
                )
                self.close_connection = True
                self.reply({"error": str(e)}, 403)
            except RecoveryUnavailable as e:
                store.audit(u["id"] if u else "anonymous", "recovery_unavailable", path, "failed")
                self.reply({"error": str(e)}, 503)
            except (ValueError, KeyError, TypeError) as e:
                store.audit(u["id"] if u else "anonymous", "invalid_request", path, "failed")
                self.close_connection = True
                self.reply({"error": str(e)[:300]}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                store.audit(
                    u["id"] if u else "anonymous",
                    "failure",
                    path,
                    "failed",
                    self.remote_ip(),
                )
                self.close_connection = True
                self.reply(
                    {"error": "处理失败，请核对本地依赖和资料，未自动转发外部服务"}, 500
                )

    return Handler


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--realm", choices=["internal", "commercial"], required=True)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--key-file", type=Path, required=True)
    p.add_argument("--init", action="store_true")
    p.add_argument("--private-password-login", action="store_true")
    p.add_argument("--init-private-login-only", action="store_true")
    p.add_argument("--port", type=int, default=8871)
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--tls-cert", type=Path)
    p.add_argument("--tls-key", type=Path)
    a = p.parse_args()
    deployed = deployed_qa.enabled()
    pinned_model = os.getenv("ANSHE_PRIVATE_QA_PINNED") == "1"
    url = os.environ.get("ENTERPRISE_MODEL_URL", "")
    model = os.environ.get("ENTERPRISE_MODEL_ID", "")
    if deployed:
        if a.bind != "127.0.0.1" or a.private_password_login:
            p.error("统一部署仅限本机回环地址，禁止启用独立私有问答登录")
        url, model = deployed_qa.BASE_URL, deployed_qa.MODEL
    if a.init_private_login_only and not a.private_password_login:
        p.error("初始化本机登录仅限独立私有问答")
    if a.private_password_login:
        from .private_qa_login import check_location, initial_hash, prepare_login
        if (a.realm != "internal" or not pinned_model or a.bind != "127.0.0.1"
                or os.getenv("ENTERPRISE_TRUSTED_PROXY")):
            p.error("私有问答初始账号只能用于本机回环地址，禁止代理或对外发布")
        try:
            check_location(a.data, a.key_file, a.port)
            if a.init:
                initial_hash(a.key_file)
        except ValueError as exc:
            p.error(str(exc))
    if pinned_model:
        if os.path.lexists(a.data / "model-config.aesgcm"):
            p.error("资料库已有模型配置，禁止覆盖或自动切换模型")
        endpoint = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", url)
        if (a.bind != "127.0.0.1" or not model.strip()
                or not endpoint or int(endpoint[1]) > 65535):
            p.error("固定模型模式需要本机回环地址、模型端口和模型名称")
    if a.init:
        if a.key_file.exists():
            p.error("密钥已存在，禁止覆盖")
        a.key_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(a.key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    store = EnterpriseStore(a.data, a.realm, a.key_file.read_bytes())
    from .enterprise_mail_relay import configure_library
    configure_library(store)
    if a.private_password_login:
        if prepare_login(store, a.key_file, create=a.init):
            print("本机主管理员 admin 已启用，请登录后在账号设置中修改初始密码。")
        if a.init or a.init_private_login_only:
            return
    if a.init:
        result = store.bootstrap()
        target = a.key_file.with_suffix(".admin.json")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(result, f)
        print("初始化完成。主管理员凭据保存在权限600的文件：", target)
        return
    if not deployed and not pinned_model and (store.root / "model-config.aesgcm").exists():
        config = json.loads(
            store.open(
                (store.root / "model-config.aesgcm").read_bytes(),
                store.realm + ":model-config",
            )
        )
        url = config["url"]
        model = config["model"]
    if url:
        private_model_url(url)
    from .enterprise_payments import NativePay
    wechat = NativePay() if a.realm == "commercial" and os.getenv("WX_MCH_ID") else None
    gateway = None
    if a.realm == "commercial" and os.environ.get("ALIPAY_APP_ID"):
        from .enterprise_billing import AlipayGateway

        gateway = AlipayGateway(
            os.environ["ALIPAY_APP_ID"],
            os.environ["ALIPAY_PRIVATE_KEY_FILE"],
            os.environ["ALIPAY_PUBLIC_KEY_FILE"],
            os.environ["ALIPAY_SELLER_ID"],
            os.environ["ALIPAY_NOTIFY_URL"],
            os.environ.get("ALIPAY_SANDBOX", "1") == "1",
        )
    model_root = Path(
        os.environ.get(
            "ENTERPRISE_MODELS_DIR",
            str(Path(__file__).resolve().parent.parent / ".enterprise/models"),
        )
    )
    os.environ.setdefault("SAFETY_OCR_MODELS_DIR", str(model_root / "rapidocr"))
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(model_root / "embeddings"))
    os.environ.setdefault("ENTERPRISE_ASR_MODEL", str(model_root / "whisper-small"))
    os.environ["SAFETY_LOCAL_EMBEDDINGS_ONLY"] = "1"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from .enterprise_jobs import Jobs

    jobs = Jobs(store, _service_reader(url, model) if url and model else None)
    jobs.start_scheduler()
    print(
        f"独立{a.realm}服务 {'https' if a.tls_cert else 'http'}://{a.bind}:{a.port}；不是原报告Demo服务"
    )
    server = ThreadingHTTPServer(
        (a.bind, a.port), handler(store, url, model, jobs, gateway, wechat,
                                  private_password_login=a.private_password_login)
    )
    if bool(a.tls_cert) != bool(a.tls_key):
        p.error("HTTPS必须同时配置证书和私钥")
    if a.tls_cert:
        import ssl

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(a.tls_cert, a.tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    import signal

    stop_requested = False

    def stop_service(signum, frame):
        nonlocal stop_requested
        if stop_requested:
            return
        stop_requested = True
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop_service)
    signal.signal(signal.SIGINT, stop_service)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        jobs.close()


if __name__ == "__main__":
    main()
