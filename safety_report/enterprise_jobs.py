"""Single-worker durable tasks with encrypted inputs, explicit progress and cancel."""

import json, logging, secrets, threading, time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from .enterprise_security import Forbidden
from .provider import GenerationCancelled, cancel_request


class Cancelled(Exception):
    pass


class Jobs:
    def __init__(self, store, complete=None):
        self.store = store
        self.complete = complete
        self.cancel_events = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="enterprise")
        self.previews = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preview")
        self.stop = threading.Event()
        with store.connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS job_inputs(id TEXT PRIMARY KEY,body BLOB NOT NULL)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS job_results(id TEXT PRIMARY KEY,body BLOB NOT NULL)"
            )
            # A killed parse must not be reported as successful; operator can retry deliberately.
            c.execute(
                "UPDATE operations SET state='interrupted',progress='服务重启，任务未完成，请重试',updated=? WHERE state IN ('queued','running')",
                (time.time(),),
            )

    def submit_video(self, u, metadata, stream, size):
        """Stage encrypted blocks in an anonymous temp file, never base64 or a SQLite BLOB."""
        import tempfile
        from .assets import VIDEO_LIMIT
        if self.store.realm != "internal" or metadata["classification"] != "internal":
            raise Forbidden("仅支持内部资料")
        self.store.admin(u, metadata["department"])
        if not 0 < size <= VIDEO_LIMIT:
            raise ValueError("视频不能超过 512 MB")
        pending = tempfile.TemporaryFile()
        nonce = secrets.token_hex(16)
        try:
            for offset in range(0, size, 1024 * 1024):
                length = min(1024 * 1024, size - offset)
                block = stream.read(length)
                if len(block) != length:
                    raise ValueError("视频未完整上传，请重新提交")
                pending.write(self.store.seal(block, f"video:{nonce}:{offset}"))
            pending.seek(0)
            return self.submit(u, "upload", metadata, staged=(pending, nonce, size))
        except BaseException:
            pending.close()
            raise

    def submit(self, u, kind, payload, staged=None):
        if kind not in {"upload", "feed", "compose", "answer"}:
            raise ValueError("任务类型无效")
        if kind == "upload":
            self.store.admin(u, payload.get("department", ""))
        elif kind == "feed":
            self.store.admin(u)
        elif not self.complete:
            raise ValueError("独立内网模型尚未配置")
        if kind == "compose":
            from .enterprise_synthesis import JOINT_TASKS, validate_selection

            if payload.get("task") in JOINT_TASKS:
                validate_selection(payload)
        jid = secrets.token_hex(16)
        with self.store.connect() as c:
            if (
                c.execute(
                    "SELECT COUNT(*) FROM operations WHERE user_id=? AND state IN ('queued','running')",
                    (u["id"],),
                ).fetchone()[0]
                >= 10
            ):
                raise ValueError("待处理任务过多，请稍候")
            c.execute(
                "INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                (jid, u["id"], kind, "queued", "等待处理", time.time(), time.time()),
            )
            c.execute(
                "INSERT INTO job_inputs VALUES(?,?)",
                (
                    jid,
                    self.store.seal(
                        json.dumps({**payload, "_scopes": u.get("_scopes")}).encode(), self.store.realm + ":job:" + jid
                    ),
                ),
            )
        with self.store.lock:
            self.cancel_events[jid] = threading.Event()
        self.store.audit(u["id"], "job_submit", kind + ":" + jid)
        future = self.pool.submit(copy_context().run, self.execute, jid, u["id"], staged)
        if staged:
            future.add_done_callback(lambda _: staged[0].close())
        return {"id": jid, "state": "queued"}

    def bulk_update(self, u, files):
        if not isinstance(files, list) or not 1 <= len(files) <= 10:
            raise ValueError("每批更新1—10份文件")
        import base64

        payloads = []
        ids = set()
        size = 0
        with self.store.lock:
            with self.store.connect() as c:
                pending = c.execute(
                    "SELECT COUNT(*) FROM operations WHERE user_id=? AND state IN ('queued','running')",
                    (u["id"],),
                ).fetchone()[0]
            if pending + len(files) > 10:
                raise ValueError("当前排队任务过多，请待前一批完成再提交")
            for item in files:
                did = item["id"]
                if did in ids:
                    raise ValueError("一批不能多次更新同一文件")
                ids.add(did)
                d = self.store.document(did)
                self.store.admin(u, d["department"])
                if item["name"] != d["name"]:
                    raise ValueError("文件名与所选资料不一致，请单独确认后更新")
                content = item["content_base64"]
                if not isinstance(content, str) or len(content) > 270_000_000:
                    raise ValueError("文件体积无效")
                size += len(content)
                if size > 270_000_000:
                    raise ValueError("本批文件合计超过约200MB，请分批更新")
                base64.b64decode(content, validate=True)
                payloads.append(
                    {
                        "id": did,
                        "name": d["name"],
                        "department": d["department"],
                        "classification": d["classification"],
                        "metadata": self.store.document_metadata(u, did),
                        "content_base64": content,
                    }
                )
            return {
                "tasks": [self.submit(u, "upload", payload) for payload in payloads]
            }

    def checkpoint(self, jid, message=None):
        with self.store.connect() as c:
            row = c.execute(
                "SELECT o.state,u.disabled,u.expires FROM operations o JOIN users u ON o.user_id=u.id WHERE o.id=?",
                (jid,),
            ).fetchone()
            if row and (
                row["disabled"] or (row["expires"] and row["expires"] <= time.time())
            ):
                raise Forbidden("执行账号已停用或到期")
            if self.stop.is_set() or not row or row[0] == "cancelled":
                raise Cancelled()
            if message:
                c.execute(
                    "UPDATE operations SET progress=?,updated=? WHERE id=?",
                    (message, time.time(), jid),
                )

    def execute(self, jid, uid, staged=None):
        s = self.store
        try:
            self.checkpoint(jid)
            with s.connect() as c:
                row = c.execute(
                    "SELECT * FROM operations WHERE id=?", (jid,)
                ).fetchone()
                encrypted = c.execute(
                    "SELECT body FROM job_inputs WHERE id=?", (jid,)
                ).fetchone()[0]
                user = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                if (
                    not user
                    or user["disabled"]
                    or (user["expires"] and user["expires"] <= time.time())
                ):
                    raise Forbidden("执行前账号已停用或到期")
                u = dict(user)
                u.pop("password", None)
                u.pop("token_hash", None)
                c.execute(
                    "UPDATE operations SET state='running',updated=? WHERE id=?",
                    (time.time(), jid),
                )
            payload = json.loads(s.open(encrypted, s.realm + ":job:" + jid))
            u["_scopes"] = payload.pop("_scopes", None)
            if row["kind"] == "upload":
                import base64, tempfile
                from pathlib import Path
                from .enterprise_ingest import parse

                raw = None if staged else base64.b64decode(payload.pop("content_base64"), validate=True)
                # A replacement file must not inherit the old guide, validity or snapshot.
                payload["metadata"] = {"source_url": (payload.get("metadata") or {}).get("source_url", "")}
                if s.realm == "commercial":
                    from .enterprise_regulations import fetch_official

                    metadata = payload.get("metadata", {})
                    snapshot = fetch_official(metadata.get("source_url", ""))
                    if snapshot["raw"] != raw:
                        raise Forbidden(
                            "上传内容与官方原文件不一致；请通过官方来源订阅入库"
                        )
                    metadata.update(
                        source_url=snapshot["url"],
                        source_attestation=s.public_attestation(raw, snapshot["url"]),
                        fetched_at=snapshot["at"],
                    )
                    payload["metadata"] = metadata
                self.checkpoint(jid, "本地解析与OCR中")
                with tempfile.TemporaryDirectory(prefix="safety-job-") as tmp:
                    source = Path(tmp) / payload["name"]
                    if staged:
                        pending, nonce, size = staged
                        with source.open("wb") as out:
                            for offset in range(0, size, 1024 * 1024):
                                length = min(1024 * 1024, size - offset)
                                # seal stores a 12-byte nonce and 16-byte GCM tag.
                                out.write(s.open(pending.read(length + 28), f"video:{nonce}:{offset}"))
                        pending.close()
                    else:
                        source.write_bytes(raw)
                    from .assets import VIDEO
                    stats = {}
                    if source.suffix.lower() in VIDEO:
                        from .enterprise_media import video_text
                        chunks = video_text(source, lambda: self.checkpoint(jid),
                                            lambda phase: self.checkpoint(jid, phase), stats)
                        chunks = [dict(c, id=str(i), kind="paragraph", source=source.name)
                                  for i, c in enumerate(chunks)]
                    else:
                        chunks = parse(source, lambda: self.checkpoint(jid))
                    if staged:
                        self.checkpoint(jid)
                        raw = source
                    self.checkpoint(jid, "解析完成，正在加密保存")
                    if not chunks and s.realm == "commercial":
                        raise ValueError("未提取出公开法规正文")
                    metadata = {**(payload.get("metadata") or {}),
                                "parse_status": "searchable" if chunks else "original_only"}
                    if stats:
                        metadata["video"] = stats
                    with s.lock:
                        self.checkpoint(jid)
                        with s.connect() as c:
                            active = c.execute(
                                "SELECT disabled,role,department FROM users WHERE id=?", (uid,)
                            ).fetchone()
                        if (not active or active[0] or active["role"] != u["role"]
                                or active["department"] != u["department"]):
                            raise Forbidden("账号已停用或权限已变更")
                        result = s.ingest(
                            u,
                            payload["name"],
                            raw,
                            chunks,
                            payload.get("department", ""),
                            payload.get("classification", "internal"),
                            payload.get("id"),
                            metadata,
                        )
                        result["text_blocks"] = len(chunks)
                        if stats:
                            result.update(video=stats, name=payload["name"])
                        if not chunks:
                            result["note"] = "原件已归档可预览，未提取到可检索文字"
            elif row["kind"] == "feed":
                self.checkpoint(jid, "正在检查官方公开来源")
                result = s.poll_feed(
                    u, payload["feed_id"], checkpoint=lambda: self.checkpoint(jid)
                )
            elif row["kind"] == "answer":
                from .enterprise_qa import answer_question

                self.checkpoint(jid, "正在检索有权使用的资料并生成回答")
                evidence = s.search(
                    u, payload["query"], qa=True, filters=payload.get("filters")
                )["results"]
                answer = answer_question(
                    payload["query"],
                    evidence,
                    {}, store=s, user=u,
                    complete=self.complete,
                    cancel_event=self.cancel_events[jid],
                )
                answer["id"] = ""
                self.checkpoint(jid)
                self.save_result(jid, {"documents": [answer]})
                result = {"result_available": True}
            elif payload.get("task") in ("summary_joint", "plan_joint"):
                from .enterprise_synthesis import synthesize

                result = synthesize(self, u, jid, payload)
            else:
                from .enterprise_qa import answer_question

                ids = payload.get("ids", [])
                if not isinstance(ids, list) or not 1 <= len(ids) <= 20:
                    raise ValueError("每次选择1—20份资料，逐份处理并保存")
                task = payload.get("task")
                query = payload.get("query", "")
                if (
                    task not in {"summary", "interpret", "plan"}
                    or not isinstance(query, str)
                    or not 1 <= len(query) <= 1000
                ):
                    raise ValueError("编写任务无效")
                result = {"documents": [], "task": task}
                prefixes = {
                    "summary": "依据所选资料归纳要点，指出缺失条件：",
                    "interpret": "解读所选条款的义务与适用边界：",
                    "plan": "起草应急预案相关部分，组织、电话、现场参数缺失时明确留待补充，不得编造：",
                }
                for index, did in enumerate(ids):
                    self.checkpoint(
                        jid, f"正在处理第{index + 1}/{len(ids)}份资料；已完成部分已暂存"
                    )
                    evidence = s.search(u, query, qa=True, reusable=True, filters={**(payload.get("filters") or {}), "ids": [did]})[
                        "results"
                    ]
                    if not evidence:
                        result["documents"].append(
                            {
                                "id": did,
                                "paragraphs": [],
                                "missing": ["没有可用且有权使用的证据"],
                                "sources": [],
                            }
                        )
                    else:
                        answer = answer_question(
                            prefixes[task] + query,
                            evidence,
                            {}, store=s, user=u,
                            complete=self.complete,
                            cancel_event=self.cancel_events[jid],
                        )
                        result["documents"].append({"id": did, **answer})
                    self.checkpoint(jid)
                    self.save_result(jid, result)
                result = {
                    "documents_completed": len(result["documents"]),
                    "result_available": True,
                }

            with s.connect() as c:
                # Cancel racing with the atomic save is reported honestly as completion.
                c.execute(
                    "UPDATE operations SET state='completed',progress=?,updated=? WHERE id=?",
                    (json.dumps(result, ensure_ascii=False), time.time(), jid),
                )
            s.audit(uid, "job_completed", jid)
            if row["kind"] == "upload" and not self.stop.is_set():
                from .enterprise_media import OFFICE, office_pdf

                if Path(payload["name"]).suffix.lower() in OFFICE:
                    # Queue identifiers, never the potentially large upload bytes.
                    try:
                        future = self.previews.submit(
                            office_pdf, s, result["id"], result["revision"], payload["name"]
                        )
                        future.add_done_callback(self._preview_finished)
                    except RuntimeError:
                        pass  # The service is shutting down. First view will rebuild it.
        except (Cancelled, GenerationCancelled):
            s.audit(uid, "job_cancelled", jid, "cancelled")
            with s.connect() as c:
                c.execute(
                    "UPDATE operations SET state='cancelled',progress='已停止；未完成结果不入库',updated=? WHERE id=?",
                    (time.time(), jid),
                )
        except Exception as e:
            with s.connect() as c:
                c.execute(
                    "UPDATE operations SET state='failed',progress=?,updated=? WHERE id=?",
                    (str(e)[:300], time.time(), jid),
                )
            s.audit(uid, "job_failed", jid, "failed")
        finally:
            with s.connect() as c:
                c.execute("DELETE FROM job_inputs WHERE id=?", (jid,))
            with s.lock:
                self.cancel_events.pop(jid, None)

    @staticmethod
    def _preview_finished(future):
        if not future.cancelled() and future.exception():
            logging.warning("Office 预览预处理未完成，将在打开文档时重试")

    def list(self, u, offset=0):
        with self.store.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM operations ORDER BY created DESC LIMIT 100 OFFSET ?"
                    if u["role"] == "superadmin"
                    else "SELECT * FROM operations WHERE user_id=? ORDER BY created DESC LIMIT 100 OFFSET ?",
                    (offset,) if u["role"] == "superadmin" else (u["id"],offset),
                )
            ]

    def save_result(self, jid, data):
        with self.store.connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO job_results VALUES(?,?)",
                (jid, self.store.seal(json.dumps(data, ensure_ascii=False).encode(),
                                      self.store.realm + ":job-result:" + jid)),
            )

    def result(self, u, jid):
        with self.store.connect() as c:
            operation = c.execute(
                "SELECT user_id FROM operations WHERE id=?", (jid,)
            ).fetchone()
            if not operation or (operation[0] != u["id"] and u["role"] != "superadmin"):
                raise Forbidden("任务不可访问")
            result = c.execute(
                "SELECT body FROM job_results WHERE id=?", (jid,)
            ).fetchone()
        if not result:
            raise ValueError("尚无完成的编写结果")
        self.store.audit(u["id"], "job_result", jid)
        data = json.loads(
            self.store.open(result[0], self.store.realm + ":job-result:" + jid)
        )
        for i, part in enumerate(data.get("documents", [])):
            try:
                source_ids = part.get("source_document_ids") or ([part["id"]] if part.get("id") else [])
                revisions = {}
                for source in part.get("sources", []):
                    pieces = source.get("id", "").split(":")
                    if len(pieces) == 3 and pieces[1].isdigit():
                        revisions[pieces[0]] = int(pieces[1])
                # Older jobs predate the excerpt filter, so require full text access for them.
                access = part.get("source_access")
                if access is None:
                    access = {did: (revisions.get(did), True) for did in set(source_ids) | set(revisions)}
                allowed = all(
                    self.store.source_available(u, did, revision) and
                    (not had_text or self.store.can_read_text(u, self.store.document(did)))
                    for did, (revision, had_text) in access.items()
                )
                if allowed and data.get("task") in ("summary_joint", "plan_joint"):
                    from .enterprise_synthesis import available

                    allowed = all(available(self.store, u, did, rev, data["task"] == "plan_joint")
                                  for did, (rev, _) in access.items())
            except Forbidden:
                allowed = False
            if not allowed:
                data["documents"][i] = {
                    "id": part["id"], "heading": part.get("heading", ""),
                    "paragraphs": [],
                    "sources": [],
                    "missing": ["资料已下架或当前权限已变更，不再展示先前结果"],
                }
        data["documents"] = [
            {
                **{k: part.get(k, []) for k in ("id", "paragraphs", "missing", "sources", "validity_warnings")},
                **({"heading": part["heading"]} if part.get("heading") else {}),
            }
            for part in data.get("documents", [])
        ]
        return data

    def cancel(self, u, jid):
        with self.store.lock, self.store.connect() as c:
            r = c.execute("SELECT * FROM operations WHERE id=?", (jid,)).fetchone()
            if not r or (r["user_id"] != u["id"] and u["role"] != "superadmin"):
                raise Forbidden("任务不可访问")
            if r["state"] in {"queued", "running"}:
                c.execute(
                    "UPDATE operations SET state='cancelled',progress='请求停止；当前本地解析结束后丢弃结果',updated=? WHERE id=?",
                    (time.time(), jid),
                )
        cancel_request(self.cancel_events.get(jid))
        self.store.audit(u["id"], "job_cancel", jid)

    def schedule(self):
        while not self.stop.wait(30):
            try:
                self.store.expire_orders()
            except Exception:
                logging.exception("订单超时处理失败，下次巡检重试")
            with self.store.connect() as c:
                admin = c.execute(
                    "SELECT * FROM users WHERE role='superadmin' AND disabled=0 LIMIT 1"
                ).fetchone()
                feeds = c.execute(
                    "SELECT id FROM feeds WHERE enabled=1 AND next_check<=? AND lease_until<=?",
                    (time.time(), time.time()),
                ).fetchall()
            if not admin:
                continue
            for feed in feeds:
                with self.store.connect() as c:
                    existing = c.execute(
                        "SELECT 1 FROM operations WHERE kind='feed' AND state IN ('queued','running')"
                    ).fetchone()
                if not existing:
                    try:
                        self.submit(dict(admin), "feed", {"feed_id": feed["id"]})
                    except ValueError:
                        logging.warning("订阅任务排队失败，下次巡检重试")
                    break

    def start_scheduler(self):
        threading.Thread(
            target=self.schedule, daemon=True, name="official-daily-check"
        ).start()

    def close(self):
        self.stop.set()
        for event in list(self.cancel_events.values()):
            cancel_request(event)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.previews.shutdown(wait=True, cancel_futures=True)
