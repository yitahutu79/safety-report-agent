"""Offline same-realm encrypted backup and verified restore. Never serves an HTTP export."""

import argparse, io, json, os, tarfile, tempfile, time
from pathlib import Path
from .enterprise_store import EnterpriseStore


def _clear_ephemeral_auth(connection):
    # A restored snapshot must not restore cookies or unused email codes.
    connection.execute("DELETE FROM sessions")
    connection.execute("DELETE FROM recovery_challenges")


def backup(store, target):
    target = Path(target)
    if target.exists():
        raise ValueError("备份文件已存在，禁止覆盖")
    with store.lock, tempfile.TemporaryDirectory(prefix="safety-backup-") as tmp:
        root = Path(tmp)
        database = root / "catalog.sqlite3"
        with store.connect() as source:
            import sqlite3

            with sqlite3.connect(database) as dest:
                source.backup(dest)
                _clear_ephemeral_auth(dest)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            archive.add(database, arcname="catalog.sqlite3")
            archive.add(store.root / "realm.json", arcname="realm.json")
            archive.add(store.blobs, arcname="encrypted-files")
            config = store.root / "model-config.aesgcm"
            if config.exists():
                archive.add(config, arcname="model-config.aesgcm")
        encrypted = b"ANSHE-BACKUP-1\n" + store.seal(
            buffer.getvalue(), store.realm + ":backup"
        )
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(encrypted)
    store.audit("offline-operator", "encrypted_backup", target.name)
    return {"bytes": len(encrypted), "realm": store.realm}


def restore(archive, target, realm, key):
    target = Path(target)
    if target.exists():
        raise ValueError("仅能恢复到不存在的新目录；先停服务，不覆盖现有资料")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = Path(archive).read_bytes()
    prefix = b"ANSHE-BACKUP-1\n"
    if not raw.startswith(prefix):
        raise ValueError("不是受支持的加密备份")
    blob = raw[len(prefix) :]
    content = AESGCM(key).decrypt(blob[:12], blob[12:], (realm + ":backup").encode())
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as tar:
        names = tar.getnames()
        if not {"catalog.sqlite3", "realm.json"} <= set(names):
            raise ValueError("备份清单不完整")
        for item in tar.getmembers():
            path = Path(item.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or item.issym()
                or item.islnk()
                or (not item.isfile() and not item.isdir())
            ):
                raise ValueError("备份路径不安全")
        identity = json.load(tar.extractfile("realm.json"))
        import hashlib

        if identity != {
            "realm": realm,
            "key_fingerprint": hashlib.sha256(key).hexdigest(),
        }:
            raise ValueError("部署域或密钥不匹配")
        target.mkdir(mode=0o700, parents=True)
        tar.extractall(target, filter="data")
    s = EnterpriseStore(target, realm, key)
    with s.connect() as dest:
        _clear_ephemeral_auth(dest)
    s.audit("offline-operator", "encrypted_restore")
    return {"realm": realm, "database_check": "ok"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("--realm", choices=["internal", "commercial"], required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    a = parser.parse_args()
    key = a.key_file.read_bytes()
    print(
        json.dumps(
            backup(EnterpriseStore(a.data, a.realm, key), a.archive)
            if a.action == "backup"
            else restore(a.archive, a.data, a.realm, key),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
