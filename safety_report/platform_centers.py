"""Read models for the unified workbench. Never accept a workspace or realm from the browser."""

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .assets import VIDEO
from .enterprise_security import Forbidden


def vector_stats(root):
    # Qdrant local stores one point per row. Never open a second Qdrant
    # client (exclusive lock) or deserialize the embeddings/payloads.
    points = collections = 0
    if not root.is_dir():
        return None, None
    try:
        for path in root.glob("*/collection/project_evidence/storage.sqlite"):
            if not path.resolve().is_relative_to(root.resolve()):
                return None, None
            with closing(
                sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            ) as db:
                points += db.execute("SELECT count(*) FROM points").fetchone()[0]
                collections += 1
    except (sqlite3.Error, OSError):
        return None, None
    return points, collections


def security_center(platform, entry):
    topology = platform.storage_isolation(entry)
    for node in topology["storage"]:
        store = platform.stores[node["realm"]]
        node["vectors"], node["collections"] = vector_stats(store.index)
        node.update(documents=None, approved=None, public=None)
        if node["database_ready"]:
            with store.connect() as db:
                row = db.execute("""SELECT count(*), count(CASE WHEN status='approved' THEN 1 END),
                    count(CASE WHEN classification='public_regulation' THEN 1 END)
                    FROM documents d LEFT JOIN document_details x ON x.document_id=d.id
                    WHERE coalesce(x.deleted,0)=0""").fetchone()
                node.update(documents=row[0], approved=row[1], public=row[2])
    # Only same-realm logs, even in local joint mode.
    store = platform.stores[entry["realm"]]
    with store.connect() as db:
        events = [
            dict(r)
            for r in db.execute("""SELECT a.id,a.at,a.action,
            coalesce(nullif(u.username,''),u.name,'未识别账号') account,a.target
            FROM audit a LEFT JOIN users u ON a.actor=u.id
            WHERE a.outcome='denied' ORDER BY a.id DESC LIMIT 50""")
        ]
        grants = {
            r[0]: r[1]
            for r in db.execute("""SELECT g.mode,count(*) FROM grants g
            JOIN documents d ON g.document_id=d.id LEFT JOIN document_details x ON d.id=x.document_id
            WHERE coalesce(x.deleted,0)=0 GROUP BY g.mode""")
        }
    for event in events:
        # Show operation family, not IDs, request parameters or file paths.
        target = event.pop("target")
        match = re.search(r"/api/([a-z-]+)", target)
        event["endpoint"] = match[1] if match else ""
    try:
        tests = json.loads(
            (platform.root / "docs/数据库改造/隔离回归结果.json").read_text(
                encoding="utf8"
            )
        )
    except (OSError, ValueError):
        tests = None
    return dict(
        **topology,
        events=events,
        grants=grants,
        tests=tests,
        timestamp=time.time(),
        realm=entry["realm"],
        allowed=store.allowed_classifications,
    )


def read_json(path):
    if path.is_symlink():
        raise Forbidden("资料不可用")
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (ValueError, OSError):
        raise ValueError("资料不可用或尚未完成解析") from None


def project_center(root, transfer_session=None):
    projects = []
    for folder in root.glob("*"):
        if (
            not re.fullmatch("[a-f0-9]{24}", folder.name)
            or folder.is_symlink()
            or not (folder / "state.json").is_file()
        ):
            continue
        state = read_json(folder / "state.json")
        tasks = list(state.get("task_history", []))
        log = folder / "transfer-history.json"
        if log.exists():
            active = {f["id"] for f in state.get("files", [])}
            for transfer in read_json(log):
                if transfer.get("file_id") in active:
                    continue
                if (
                    transfer.pop("session", None) != transfer_session
                    and transfer["state"] == "running"
                ):
                    transfer.update(
                        state="interrupted", progress="服务重启，请核实上传结果"
                    )
                tasks.append(transfer)
        known = {t.get("version") for t in tasks}
        for meta in (folder / "versions").glob("*/meta.json"):
            if (
                meta.parent.is_symlink()
                or meta.is_symlink()
                or (folder / "versions").is_symlink()
            ):
                continue
            try:
                v = read_json(meta)
                if v["id"] not in known and v["kind"] in {"generation", "assembly"}:
                    tasks.append(
                        {
                            "kind": "assembly"
                            if v["kind"] == "assembly"
                            else "generate",
                            "state": "completed",
                            "progress": "历史版本 · " + v["id"],
                            "created": datetime.fromisoformat(
                                v["created_at"]
                            ).timestamp(),
                        }
                    )
            except (KeyError, TypeError, ValueError):
                continue
        files = []
        for f in state.get("files", []):
            uploaded = f.get("uploaded_at")
            if not uploaded:
                try:
                    uploaded = (
                        (folder / "uploads" / Path(f["stored"]).name).lstat().st_mtime
                    )
                except OSError:
                    uploaded = 0
            files.append(
                {
                    "id": f["id"],
                    "name": f["name"],
                    "sha256": f["sha256"],
                    "uploaded": uploaded,
                    "active": f.get("active", True),
                    "read_status": f.get("read_status", ""),
                    "video": Path(f["name"]).suffix.lower() in VIDEO
                    and f.get("role") == "source"
                    and f.get("appendix_mode") != "original",
                }
            )
        projects.append(
            {
                "id": folder.name,
                "name": state["name"],
                "files": files,
                "tasks": tasks,
                "busy": state.get("busy", False),
                "updated": state.get("updated_at", 0),
            }
        )
    return {"projects": sorted(projects, key=lambda p: p["updated"], reverse=True)}


def project_file(root, pid, fid, operation, user, store, params):
    folder = root / pid
    if folder.is_symlink() or not folder.is_dir():
        raise Forbidden("资料不可用")
    state = read_json(folder / "state.json")
    f = next(
        (f for f in state["files"] if f["id"] == fid and f.get("active", True)), None
    )
    if (
        not f
        or f.get("appendix_mode") == "original"
        or Path(f["stored"]).name != f["stored"]
    ):
        raise Forbidden("资料不可用")
    source = folder / "uploads" / f["stored"]
    if source.is_symlink() or source.parent.is_symlink() or not source.is_file():
        raise Forbidden("资料不可用")
    if operation == "share":
        if store.realm != "internal":
            raise Forbidden("仅内部管理员可以纳入内部知识库")
        department = user["department"]
        store.admin(user, department)
        if state.get("busy") or params.get("sha256") != f["sha256"]:
            raise ValueError("项目处理中或资料已变化，请刷新后重试")
    else:
        if source.suffix.lower() not in VIDEO or f["role"] != "source":
            raise Forbidden("仅支持当前项目视频")
        if operation == "preview-status":
            return {"revision": 1, "text_access": True}
        if operation in ("page", "video", "frame-text"):
            from .enterprise_media import preview, video_clip, watermark

            label = f"{user['name']} / {user.get('username') or user['id'][:8]} / {time.strftime('%Y-%m-%d %H:%M')}"
            if operation == "video":
                clip = video_clip(
                    source, int(params["offset"]), label, int(params["seconds"])
                )
                return clip, "video/mp4", {}
            image, count = preview(source, int(params["page"]))
            if operation == "frame-text":
                from .enterprise_media import ocr

                return {"text": ocr(image), "revision": 1}
            return (
                watermark(image, label),
                "image/jpeg",
                {"X-Page-Count": str(count), "X-Document-Revision": "1"},
            )
    analysis = (
        read_json(folder / "analysis.json")
        if (folder / "analysis.json").is_file()
        else {}
    )
    docs = analysis.get("documents", []) + analysis.get("reference_documents", [])
    doc = next(
        (
            d
            for d in docs
            if d["file"] == f["stored"] and d.get("sha256") == f["sha256"]
        ),
        None,
    )
    if not doc and (operation != "share" or source.suffix.lower() in VIDEO):
        raise ValueError("请先在资料导入中读取该文件")
    video = (doc or {}).get("video")
    if operation == "video-match":
        from .video_search import guide_matches
        return guide_matches(doc.get("blocks") or doc["chunks"], params)
    if operation == "preview":
        return {
            "revision": 1,
            "video": video or {},
            "blocks": doc.get("blocks") or doc["chunks"],
        }
    if operation != "share" or (doc and not doc.get("chunks")):
        raise ValueError("没有可复用的解析结果")
    metadata = {
        "project_id": pid,
        "project_name": state["name"],
        "project_file_id": fid,
        "source_sha256": f["sha256"],
    }
    if video:
        metadata["video"] = video

    def duplicate():
        with store.connect() as db:
            existing = db.execute(
                """SELECT d.id,d.status FROM documents d JOIN revisions r
                ON r.document_id=d.id AND r.revision=d.current_revision
                LEFT JOIN document_details x ON d.id=x.document_id
                WHERE d.department=? AND d.classification='internal' AND r.sha256=?
                AND coalesce(x.deleted,0)=0 LIMIT 1""",
                (department, f["sha256"]),
            ).fetchone()
        if existing:
            return dict(existing, duplicate=True)

    if result := duplicate():
        return result
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != f["sha256"]:
        raise ValueError("原文件已变化，请重新读取")
    if not doc:
        import tempfile

        from .enterprise_ingest import parse

        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / source.name
            original.write_bytes(raw)
            doc = {"chunks": parse(original)}
        if not doc["chunks"]:
            raise ValueError("未识别到可检索内容，未纳入知识库")
    with store.lock:
        if result := duplicate():
            return result
        with store.connect() as db:
            active = db.execute(
                "SELECT disabled,role,department,expires FROM users WHERE id=?",
                (user["id"],),
            ).fetchone()
        if (
            not active
            or active["disabled"]
            or active["role"] != user["role"]
            or active["department"] != department
            or (active["expires"] and active["expires"] <= time.time())
        ):
            raise Forbidden("账号或权限已变化，请重新登录")
        latest = read_json(folder / "state.json")
        if latest.get("busy") or not any(x == f for x in latest["files"]):
            raise ValueError("项目资料已变化，请刷新后重试")
        metadata["parse_status"] = "searchable"
        # Only keep evidence from this file. No project facts, prompts or model settings.
        chunks = [
            {
                key: c[key]
                for key in ("text", "locator", "kind", "source_heading")
                if key in c
            }
            for c in doc["chunks"]
        ]
        return store.ingest(
            user, f["name"], raw, chunks, department=department, metadata=metadata
        )
