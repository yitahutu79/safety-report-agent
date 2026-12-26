"""Exercise independent deployments with separate homes and a one-way summary."""

import json
import os
import sqlite3
import time

import pytest

from safety_report import security_summary as summary
from safety_report.enterprise_security import Forbidden
from safety_report.platform_centers import security_center
from safety_report.platform_server import Platform


pytestmark = pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="Linux deployment feature")


@pytest.fixture
def realms(tmp_path, monkeypatch):
    monkeypatch.setattr(summary, "SUMMARY", tmp_path / "summary.json")
    internal = Platform(home=tmp_path / "private", legacy_data=tmp_path / "reports", realm="internal")
    commercial = Platform(home=tmp_path / "public", realm="commercial")
    try:
        yield internal, commercial
    finally:
        internal.close()
        commercial.close()


def owner(platform):
    realm = platform.runtime_mode
    path = platform.home / realm / "keys/storage.admin.json"
    token = json.loads(path.read_text())["token"]
    return {"realm": realm, "user": platform.stores[realm].auth(token)}


def test_independent_security_center_has_only_whitelisted_commercial_summary(realms):
    private, public = realms
    entry = owner(private)
    assert len(security_center(private, entry)["storage"]) == 1
    store = public.stores["commercial"]
    admin = owner(public)["user"]
    url = "https://www.mem.gov.cn/test"
    doc = store.ingest(
        admin, "sample.txt", b"public", [{"text": "sample"}],
        classification="public_regulation", metadata={
            "source_url": url, "source_attestation": store.public_attestation(b"public", url)
        }
    )
    store.approve(admin, doc["id"])
    store.audit(admin["id"], "other-realm-action", "", "denied")
    index = store.index / ("a" * 64) / "collection/project_evidence"
    index.mkdir(parents=True)
    with sqlite3.connect(index / "storage.sqlite") as db:
        db.execute("CREATE TABLE points (id INTEGER)")
        db.executemany("INSERT INTO points VALUES (?)", [(1,), (2,)])
    with pytest.raises(ValueError, match="仅允许商用库"):
        summary.publish(private.home / "internal")
    summary.publish(public.home / "commercial")
    assert summary.SUMMARY.stat().st_mode & 0o777 == 0o640
    # The reader does not have to open the other deployment, even for stats.
    public.home.rename(public.home.with_name("inaccessible"))
    result = security_center(private, entry)
    assert set(private.stores) == {"internal"}
    internal, external = result["storage"]
    assert internal["documents"] == 0 and internal["realm"] == "internal"
    assert external == json.loads(summary.SUMMARY.read_text())
    assert external["documents"] == external["approved"] == external["public"] == 1
    assert external["vectors"] == 2 and external["collections"] == 1
    assert all(external[key] is True for key in summary.FLAGS)
    assert all(type(v) in {bool, int} for k,v in external.items() if k != "realm")
    assert not result["events"] and not result["grants"]
    assert all(v not in json.dumps(result) for v in ("sample.txt", url, doc["id"], str(private.home)))


def test_no_reader_for_non_admin_or_commercial(realms, monkeypatch):
    private, public = realms
    def must_not_run():
        pytest.fail("Summary read outside internal admin context")
    monkeypatch.setattr("safety_report.platform_centers.read_summary", must_not_run)
    only, = security_center(public, owner(public))["storage"]
    assert only["realm"] == "commercial"
    for role in ("employee", "department_admin"):
        with pytest.raises(Forbidden):
            security_center(private, {"realm": "internal", "user": {"role": role}})


def test_bad_summary_fails_closed(realms):
    private, public = realms
    path = summary.SUMMARY
    summary.publish(public.home / "commercial")
    node = summary.read_summary()
    assert node
    for invalid in [
        dict(extra="untrusted"),
        dict(realm="internal"),
        dict(documents=True),
        dict(vectors=-1),
        dict(public=1),
        dict(database_ready="ok"),
        dict(measured_at=int(time.time())-181),
        dict(measured_at=int(time.time())+3600),
    ]:
        path.write_text(json.dumps(dict(node, **invalid)))
        assert summary.read_summary() is None
    path.write_text(json.dumps(node))
    path.chmod(0o666)
    assert summary.read_summary() is None
    path.chmod(0o640)
    original = path.rename(path.with_suffix(".tmp"))
    path.symlink_to(original)
    assert summary.read_summary() is None
    assert len(security_center(private, owner(private))["storage"]) == 1
