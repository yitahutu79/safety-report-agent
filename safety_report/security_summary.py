"""One-way commercial storage counters for the internal administrator.

Run the collector under the commercial account. No store initialization, keys,
networking, deserialization of vectors, document names, IDs or audit records.
"""
import json
import os
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path

SUMMARY = Path("/run/anshe-commercial-summary/summary.json")
MAX_AGE = 180
FLAGS = {"database_ready", "index_directory_ready", "originals_directory_ready", "key_file_ready"}
COUNTS = {"documents", "approved", "public", "vectors", "collections"}


def document_counts(db):
    row = db.execute("""SELECT count(*), count(CASE WHEN status='approved' THEN 1 END),
        count(CASE WHEN classification='public_regulation' THEN 1 END)
        FROM documents d LEFT JOIN document_details x ON x.document_id=d.id
        WHERE coalesce(x.deleted,0)=0""").fetchone()
    return dict(documents=row[0], approved=row[1], public=row[2])


def _readonly(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2))


def vector_stats(root):
    # Qdrant local stores one point per row. Never open a second Qdrant
    # client (exclusive lock) or deserialize the embeddings/payloads.
    points = collections = 0
    if not root.is_dir() or root.is_symlink():
        return None, None
    try:
        for path in root.glob("*/collection/project_evidence/storage.sqlite"):
            if not path.resolve().is_relative_to(root.resolve()):
                return None, None
            with _readonly(path) as db:
                points += db.execute("SELECT count(*) FROM points").fetchone()[0]
                collections += 1
    except (sqlite3.Error, OSError):
        return None, None
    return points, collections


def collect(domain):
    data = domain / "data"
    marker = data / "realm.json"
    db = data / "catalog.sqlite3"
    index = data / "vector-index"
    if (data.is_symlink() or marker.is_symlink() or db.is_symlink()
            or json.loads(marker.read_text(encoding="utf8")).get("realm") != "commercial"):
        raise ValueError("仅允许商用库生成汇总")
    with _readonly(db) as conn:
        counts = document_counts(conn)
    vectors, collections = vector_stats(index)
    return dict(
        realm="commercial", measured_at=int(time.time()),
        database_ready=True, index_directory_ready=index.is_dir() and not index.is_symlink(),
        originals_directory_ready=(data / "encrypted-files").is_dir(),
        key_file_ready=(domain / "keys/storage.key").is_file(),
        vectors=vectors, collections=collections, **counts,
    )


def publish(domain):
    summary = collect(domain.resolve())
    # This directory is setgid with a read-only reader group. Replace atomically.
    with tempfile.NamedTemporaryFile(dir=SUMMARY.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(summary, allow_nan=False).encode("ascii"))
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o640)
            os.replace(tmp.name, SUMMARY)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def read_summary():
    """Only return fresh whitelisted primitive fields. Never pass arbitrary JSON through."""
    try:
        if not hasattr(os, "O_NOFOLLOW") or SUMMARY.parent.is_symlink():
            return None
        fd = os.open(SUMMARY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o027 or info.st_size > 1024:
                return None
            node = json.loads(os.read(fd, 1024))
        finally:
            os.close(fd)
        if type(node) is not dict or set(node) != FLAGS | COUNTS | {"realm", "measured_at"}:
            return None
        timestamp = node["measured_at"]
        if (node["realm"] != "commercial" or type(timestamp) is not int
                or not 0 <= time.time() - timestamp <= MAX_AGE):
            return None
        if any(type(node[k]) is not bool for k in FLAGS):
            return None
        for key in COUNTS:
            n = node[key]
            if n is None and key in {"vectors", "collections"}:
                continue
            if type(n) is not int or not 0 <= n < 2**53:
                return None
        if ((node["vectors"] is None) != (node["collections"] is None)
                or max(node["approved"], node["public"]) > node["documents"]):
            return None
        return node
    except (OSError, ValueError, RecursionError):
        return None


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="商用库只读计数")
    parser.add_argument("domain", type=Path, help="商用部署目录，含 data/realm.json")
    publish(parser.parse_args().domain)
