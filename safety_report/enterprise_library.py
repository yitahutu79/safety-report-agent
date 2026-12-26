"""Category tree, document lifecycle, batch authorization and source comparisons."""

from datetime import datetime, timezone, timedelta
import csv, difflib, io, json, secrets, time
from .enterprise_security import Forbidden


class LibraryMixin:
    def categories(self, u):
        with self.connect() as c:
            return [
                dict(r) for r in c.execute("SELECT * FROM categories ORDER BY name")
            ]

    def save_category(self, u, name, parent_id=None, category_id=None):
        self.admin(u)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("分类名称需1—100字")
        name = name.strip()
        if not name.isprintable():
            raise ValueError("分类名称不能含控制字符")
        if category_id is not None and (not isinstance(category_id, str) or not category_id):
            raise ValueError("分类编号无效")
        if parent_id is not None and not isinstance(parent_id, str):
            raise ValueError("上级分类编号无效")
        cid = category_id or secrets.token_hex(16)
        with self.lock, self.connect() as c:
            # Serialize tree checks with moves and deletes, also across workers.
            c.execute("BEGIN IMMEDIATE")
            if category_id:
                current = c.execute(
                    "SELECT parent_id FROM categories WHERE id=?", (cid,)
                ).fetchone()
                if not current:
                    raise ValueError("分类不存在，请刷新后重试")
                # Omission preserves the parent. An empty string explicitly moves to root.
                if parent_id is None:
                    parent_id = current[0]
            parent_id = parent_id or ""
            node = parent_id
            visited = {cid}
            while node:
                if node in visited:
                    raise ValueError("分类不能形成循环")
                visited.add(node)
                row = c.execute(
                    "SELECT parent_id FROM categories WHERE id=?", (node,)
                ).fetchone()
                if not row:
                    raise ValueError("上级分类不存在")
                node = row[0]
            if c.execute(
                "SELECT 1 FROM categories WHERE parent_id=? AND name=? COLLATE NOCASE AND id<>?",
                (parent_id, name, cid),
            ).fetchone():
                raise ValueError("同一上级下已有同名分类")
            if category_id:
                c.execute(
                    "UPDATE categories SET name=?,parent_id=? WHERE id=?",
                    (name, parent_id, cid),
                )
            else:
                c.execute(
                    "INSERT INTO categories(id,name,parent_id) VALUES(?,?,?)",
                    (cid, name, parent_id),
                )
        self.audit(u["id"], "category_save", cid)
        return {"id": cid}

    def delete_category(self, u, category_id):
        self.admin(u)
        if not isinstance(category_id, str) or not category_id:
            raise ValueError("请选择要删除的分类")
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            key = (category_id,)
            if not c.execute("SELECT 1 FROM categories WHERE id=?", key).fetchone():
                raise ValueError("分类不存在，请刷新后重试")
            if c.execute("SELECT 1 FROM categories WHERE parent_id=?", key).fetchone():
                raise ValueError("该分类下还有子分类，请先移走或删除子分类")
            if c.execute("SELECT 1 FROM document_details WHERE category_id=?", key).fetchone():
                raise ValueError("该分类仍有文件（含回收站），请先将文件移至其他分类")
            # Orders and subscriptions snapshot entitlements independently of plans.
            for row in c.execute(
                """SELECT entitlements,'套餐' AS kind FROM plans
                   UNION ALL SELECT entitlements,'有效订阅' FROM subscriptions WHERE expires>:now
                   UNION ALL SELECT entitlements,'待付款或待核账订单' FROM orders
                   WHERE status='review' OR (status='pending' AND expires>:now)""",
                {"now": time.time()},
            ):
                if category_id in json.loads(row["entitlements"]).get("categories", []):
                    raise ValueError(f"该分类仍被{row['kind']}引用，暂时无法删除")
            c.execute("DELETE FROM categories WHERE id=?", key)
        self.audit(u["id"], "category_delete", category_id)
        return {"ok": True, "id": category_id}

    def change_documents(self, u, ids, action, category_id=""):
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
            raise ValueError("每批选择1—200份文件")
        if action not in {"approve", "retire", "delete", "restore", "category"}:
            raise ValueError("批量操作无效")
        with self.lock, self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            docs = []
            for did in set(ids):
                d = c.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
                if not d:
                    raise Forbidden("文件不可访问")
                self.admin(u, d["department"])
                docs.append(d)
            if (
                category_id
                and not c.execute(
                    "SELECT 1 FROM categories WHERE id=?", (category_id,)
                ).fetchone()
            ):
                raise ValueError("分类不存在")
            for d in docs:
                c.execute(
                    "INSERT OR IGNORE INTO document_details(document_id) VALUES(?)",
                    (d["id"],),
                )
                if action in {"delete", "restore"}:
                    c.execute(
                        "UPDATE document_details SET deleted=? WHERE document_id=?",
                        (int(action == "delete"), d["id"]),
                    )
                    c.execute(
                        "UPDATE documents SET status=? WHERE id=?",
                        ("retired" if action == "delete" else "draft", d["id"]),
                    )
                elif action == "category":
                    c.execute(
                        "UPDATE document_details SET category_id=? WHERE document_id=?",
                        (category_id, d["id"]),
                    )
                else:
                    c.execute(
                        "UPDATE documents SET status=? WHERE id=?",
                        ("approved" if action == "approve" else "retired", d["id"]),
                    )
        self.audit(u["id"], "batch_" + action, ",".join(sorted(set(ids))))
        return {"count": len(docs)}

    def batch_grants(self, u, ids, user_ids, mode):
        from .enterprise_store import MODES

        if (
            mode not in MODES
            or not isinstance(ids, list)
            or not isinstance(user_ids, list)
            or not 1 <= len(ids) * len(user_ids) <= 500
        ):
            raise ValueError("每批授权1—500个文件/账号组合")
        with self.lock, self.connect() as c:
            for did in ids:
                d = self.document(did)
                self.admin(u, d["department"])
                for uid in user_ids:
                    target = c.execute(
                        "SELECT department,role,disabled FROM users WHERE id=?", (uid,)
                    ).fetchone()
                    if not target or target["disabled"] or target["role"] not in {"employee", "customer"} or (
                        u["role"] == "department_admin" and target[0] != u["department"]
                    ):
                        raise Forbidden("禁止跨部门授权")
            for did in ids:
                for uid in user_ids:
                    c.execute(
                        "INSERT OR REPLACE INTO grants VALUES(?,?,?)", (did, uid, mode)
                    )
        self.audit(
            u["id"],
            "batch_grant",
            json.dumps({"documents": ids, "users": user_ids, "mode": mode}),
        )
        return {"count": len(ids) * len(user_ids)}

    def trash(self, u):
        with self.connect() as c:
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT d.* FROM documents d JOIN document_details x ON d.id=x.document_id WHERE x.deleted=1"
                )
            ]
        return [
            r
            for r in rows
            if u["role"] == "superadmin"
            or (u["role"] == "department_admin" and u["department"] == r["department"])
        ]

    def compare(self, u, did, before, after):
        if not self.can_read_text(u, self.document(did)):
            raise Forbidden("当前权限不可读取版本原文")
        old = "\n".join(c.get("text", "") for c in self.revision(u, did, before))
        new = "\n".join(c.get("text", "") for c in self.revision(u, did, after))
        matcher = difflib.SequenceMatcher(
            None, old.splitlines(), new.splitlines(), autojunk=False
        )
        left = old.splitlines()
        right = new.splitlines()
        changes = []
        for tag, i, j, k, l in matcher.get_opcodes():
            changes.append(
                {
                    "kind": tag,
                    "before": "\n".join(left[i:j]),
                    "after": "\n".join(right[k:l]),
                }
            )
        # Bound character-level work for long or highly repetitive documents.
        for change in changes:
            if change["kind"] != "replace" or max(len(change[k]) for k in ("before", "after")) > 2400:
                continue
            a, b = change["before"], change["after"]
            change["spans"] = [[kind, a[i:j], b[k:l]] for kind, i, j, k, l in
                               difflib.SequenceMatcher(None, a, b).get_opcodes()]
        prior = self.document_metadata(u, did, before)
        latest = self.document_metadata(u, did, after)
        keys = {"original_name":"文件名", "validity_status":"有效状态", "validity_evidence":"状态依据", "version":"编号与版本",
                "effective_date":"实施日期", "effective_from":"生效日期", "effective_to":"有效截止",
                "applicability":"适用范围", "source_url":"官方来源"}
        metadata_changes = [{"label": label, "before": prior.get(k), "after": latest.get(k)}
                            for k, label in keys.items() if prior.get(k) != latest.get(k)]
        self.audit(u["id"], "version_compare", did)
        return {"before": int(before), "after": int(after), "changes": changes,
                "metadata_changes": metadata_changes}

    def document_metadata(self, u, did, revision=None):
        d = self.document(did)
        if self.mode(u, d) not in {"preview", "download"}:
            raise Forbidden("文件不可访问")
        revision = int(revision or d["current_revision"])
        with self.connect() as c:
            m = c.execute(
                "SELECT body FROM document_metadata WHERE document_id=? AND revision=?",
                (did, revision),
            ).fetchone()
        return (
            json.loads(self.open(m[0], f"{self.realm}:metadata:{did}:{revision}"))
            if m
            else {}
        )

    def filtered_catalog(self, u, filters):
        docs = self.catalog(u)
        with self.connect() as c:
            details = {
                r["document_id"]: dict(r)
                for r in c.execute("SELECT * FROM document_details")
            }
        result = []
        for d in docs:
            detail = details.get(d["id"], {})
            d.update(category_id=detail.get("category_id", ""))
            metadata = self.document_metadata(u, d["id"])
            d["parse_status"] = metadata.get("parse_status", "")
            if d["classification"] == "public_regulation":
                d.update(validity_status=self.regulation_status(metadata),
                         version=metadata.get("version", ""), industry_tags=metadata.get("industry_tags", []))
            if any(
                filters.get(k) and d.get(k) != filters[k]
                for k in ("department", "classification", "status", "category_id")
            ):
                continue
            if filters.get("q") and filters["q"].casefold() not in d["name"].casefold():
                continue
            result.append(d)
        return result

    def audit_export(self, u, after=0, limit=1000, csv_format=False, all_rows=False, through=None):
        self.admin(u)
        limit = max(1, min(int(limit), 5000))
        if not csv_format:
            with self.connect() as c:
                ceiling = c.execute("SELECT coalesce(max(id),0) FROM audit").fetchone()[0]
                if through is not None:
                    ceiling = min(ceiling, int(through))
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM audit WHERE id>? AND id<=? ORDER BY id LIMIT ?",
                    (int(after), ceiling, limit))]
            self.audit(u["id"], "audit_export", f"json:{after}:{len(rows)}")
            return {"rows": rows, "through": ceiling, "next_cursor": rows[-1]["id"] if rows else int(after)}
        # A single read cursor keeps a consistent snapshot while new events arrive.
        stream = io.StringIO()
        fields = ["id", "at", "actor", "action", "target", "outcome", "ip", "device",
                  "account", "time_utc_plus_8"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        zone = timezone(timedelta(hours=8))
        count = 0
        with self.connect() as c:
            rows = c.execute("""
                SELECT a.*, coalesce(u.username,u.name,a.actor) AS account
                FROM audit a LEFT JOIN users u ON a.actor=u.id
                WHERE a.id>? ORDER BY a.id LIMIT ?
            """, (0, -1) if all_rows else (int(after), limit))
            for row in rows:
                values = dict(row)
                values["time_utc_plus_8"] = datetime.fromtimestamp(row["at"], zone).isoformat()
                writer.writerow({k: "'" + v if isinstance(v, str) and
                                 v.lstrip().startswith(("=", "+", "-", "@")) else v
                                 for k, v in values.items()})
                count += 1
        self.audit(u["id"], "audit_export", str(count))
        return stream.getvalue().encode("utf-8-sig")

    def statistics(self, u):
        self.admin(u)
        now = time.time()
        # Same UTC+8 calendar boundary as the daily billing quotas.
        day_start = int((now + 8 * 3600) // 86400) * 86400 - 8 * 3600
        with self.connect() as c:
            c.execute("BEGIN")
            # Count one HTTP request per user action, not one per retrieval in a batch.
            # Older qa_answer events cannot be split into text and missing responses.
            usage = c.execute(
                """WITH events AS (
                       SELECT actor,action,target,outcome,at,
                              action IN ('request','api_request') AS authenticated
                       FROM audit
                   )
                   SELECT COUNT(CASE WHEN authenticated THEN 1 END) AS requests,
                          COUNT(CASE WHEN action='api_request' THEN 1 END) AS api_requests,
                          COUNT(DISTINCT CASE WHEN authenticated AND actor IN (SELECT id FROM users)
                                              THEN actor END) AS active_accounts,
                          COUNT(DISTINCT CASE WHEN authenticated AND at>=:start AND at<:end
                                              AND actor IN (SELECT id FROM users)
                                              THEN actor END) AS active_today,
                          COUNT(CASE WHEN authenticated AND target='/api/search' THEN 1 END) AS search_requests,
                          COUNT(CASE WHEN authenticated AND target='/api/ask' THEN 1 END) AS ask_requests,
                          COUNT(CASE WHEN authenticated AND target='/api/compose' THEN 1 END) AS compose_requests,
                          COUNT(CASE WHEN action='qa_retrieve' THEN 1 END) AS questions,
                          COUNT(CASE WHEN action='qa_answer' AND outcome='ok' THEN 1 END) AS answers,
                          COUNT(CASE WHEN action='qa_answer' AND outcome='blocked' THEN 1 END) AS blocked_answers,
                          COUNT(CASE WHEN action='answer_text' THEN 1 END) AS text_answers,
                          COUNT(CASE WHEN action='answer_missing' THEN 1 END) AS missing_answers,
                          COUNT(CASE WHEN action='download' THEN 1 END) AS downloads,
                          COUNT(CASE WHEN outcome='denied' THEN 1 END) AS denied,
                          MIN(at) AS audit_oldest
                   FROM events""",
                {"start": day_start, "end": day_start + 86400},
            ).fetchone()
            return {
                "documents": c.execute(
                    "SELECT COUNT(*) FROM documents WHERE id NOT IN (SELECT document_id FROM document_details WHERE deleted=1)"
                ).fetchone()[0],
                "accounts": c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "customer_accounts": c.execute(
                    "SELECT COUNT(*) FROM users WHERE role='customer'"
                ).fetchone()[0],
                **dict(usage),
                **self.billing_statistics(c, now),
            }

    def notice(self, u, title, content, audience="all"):
        self.admin(u)
        if (
            audience not in {"all", "employee", "customer"}
            or not 1 <= len(title) <= 150
            or len(content) > 10000
        ):
            raise ValueError("公告内容无效")
        nid = secrets.token_hex(16)
        with self.connect() as c:
            c.execute(
                "INSERT INTO notices VALUES(?,?,?,?,?)",
                (nid, title, content, audience, time.time()),
            )
        self.audit(u["id"], "notice_publish", nid)
        return {"id": nid}

    def notices(self, u):
        audience = "customer" if u["role"] == "customer" else "employee"
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM notices WHERE audience IN ('all',?) ORDER BY created DESC LIMIT 100",
                    (audience,),
                )
            ]

    def message(self, u, content):
        if not isinstance(content, str) or not 1 <= len(content.strip()) <= 5000:
            raise ValueError("留言需1—5000字")
        mid = secrets.token_hex(16)
        with self.connect() as c:
            c.execute(
                "INSERT INTO messages(id,author_id,content,created) VALUES(?,?,?,?)",
                (mid, u["id"], content, time.time()),
            )
        self.audit(u["id"], "message_create", mid)
        return {"id": mid}

    def messages(self, u):
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM messages ORDER BY created DESC LIMIT 200"
                    if u["role"] == "superadmin"
                    else "SELECT * FROM messages WHERE author_id=? ORDER BY created DESC LIMIT 200",
                    () if u["role"] == "superadmin" else (u["id"],),
                )
            ]

    def reply_message(self, u, mid, reply):
        self.admin(u)
        if not isinstance(reply, str) or len(reply) > 5000:
            raise ValueError("回复过长")
        with self.connect() as c:
            c.execute("UPDATE messages SET reply=? WHERE id=?", (reply, mid))
        self.audit(u["id"], "message_reply", mid)

    def evaluate_retrieval(self, u, cases, k=5):
        self.admin(u)
        k = int(k)
        if not isinstance(cases, list) or not 1 <= len(cases) <= 20 or not 1 <= k <= 20:
            raise ValueError("评测需1—20个问题，K为1—20")
        rows = []
        for case in cases:
            expected = set(case.get("relevant_documents", []))
            if not expected or any(not isinstance(i, str) for i in expected):
                raise ValueError("每题需人工标注至少一份相关资料")
            hits = self.search(u, case["query"], limit=20)["results"]
            documents = []
            for hit in hits:
                if hit["document_id"] not in [d["id"] for d in documents]:
                    documents.append(
                        {
                            "id": hit["document_id"],
                            "name": hit["source"],
                            "locator": hit["locator"],
                        }
                    )
            documents = documents[:k]
            actual = [d["id"] for d in documents]
            matched = len(expected & set(actual))
            ranks = [i + 1 for i, did in enumerate(actual) if did in expected]
            rows.append(
                {
                    "query": case["query"],
                    "precision_at_k": matched / k,
                    "recall_at_k": matched / len(expected),
                    "reciprocal_rank": 1 / min(ranks) if ranks else 0,
                    "returned": documents,
                    "relevant_documents": sorted(expected),
                }
            )
        self.audit(u["id"], "retrieval_evaluation", str(len(rows)))
        return {
            "unit": "document",
            "k": k,
            "questions": len(rows),
            "precision_at_k": sum(r["precision_at_k"] for r in rows) / len(rows),
            "recall_at_k": sum(r["recall_at_k"] for r in rows) / len(rows),
            "mrr": sum(r["reciprocal_rank"] for r in rows) / len(rows),
            "rows": rows,
            "limitation": "指标依赖人工标注完整性，只衡量文档检索，不代表答案事实准确率",
        }

    def export_files(self, u, ids):
        import re, zipfile

        if u["role"] != "superadmin":
            raise Forbidden("批量原件导出仅主管理员可执行")
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 20
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("每次导出1—20份资料")
        documents = [self.document(did) for did in ids]
        total = 0
        for d in documents:
            if self.mode(u, d) != "download":
                raise Forbidden("资料不可导出")
            with self.connect() as c:
                r = c.execute(
                    "SELECT blob FROM revisions WHERE document_id=? AND revision=?",
                    (d["id"], d["current_revision"]),
                ).fetchone()
            total += (self.blobs / r["blob"]).stat().st_size
        if total > 200_000_000:
            raise ValueError("本批原件超过200MB，请分批导出")
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
            for d in documents:
                name = d["id"][:8] + "_" + re.sub(r"[\\/:\x00]", "_", d["name"])
                archive.writestr(name, self.revision(u, d["id"], download=True))
        self.audit(u["id"], "files_export", ",".join(ids))
        return stream.getvalue()
