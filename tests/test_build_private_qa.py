"""Use a tiny source tree, with no Git metadata, user state or real credentials."""

import hashlib
import json
from zipfile import ZipFile

import pytest

from tools import build_private_qa as package


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    for name in (
        package.REQUIRED
        | package.LAUNCH
        | {
            "safety_report/qa_untracked.py",
            "safety_report/__pycache__/old.pyc",
            "web/profile.json",
            "tools/personal.py",
            ".enterprise/example.key",
            ".env",
            "outputs/old.py",
            "data/record.docx",
            f"{package.DEPLOY}/.local.sh",
            f"{package.DEPLOY}/local.sh",
            f"{package.DEPLOY}/project-notes.md",
            f"{package.DEPLOY}/cache/history.md",
        }
    ):
        item = root / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(
            b"[]" if name.endswith("installed-dependencies.json") else b"# example\n"
        )
    return root


def test_allowlist_manifest_and_executable_bits(source, tmp_path):
    files = package.source_files(source, False)
    assert set(files) == package.REQUIRED | package.LAUNCH | {
        "safety_report/qa_untracked.py",
        "manifest.json",
    }
    inventory = json.loads(files["manifest.json"])
    assert not inventory["development"]
    assert inventory["files"] == {
        name: hashlib.sha256(data).hexdigest()
        for name, data in files.items()
        if name != "manifest.json"
    }
    archive = tmp_path / "private.zip"
    package.write_archive(archive, files)
    package.unpack_checked(archive, files, tmp_path / "checked")
    assert (tmp_path / "checked/启动5090企业问答.command").stat().st_mode & 0o111
    with ZipFile(archive, "a") as z:
        z.writestr("../unexpected", b"bad")
    with pytest.raises(ValueError, match="列表"):
        package.unpack_checked(archive, files, tmp_path / "corrupt")
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.parametrize("missing", sorted(package.LAUNCH))
def test_only_development_may_omit_launchers(source, missing):
    (source / missing).unlink()
    with pytest.raises(ValueError, match="缺少交付"):
        package.source_files(source, False)
    assert json.loads(package.source_files(source, True)["manifest.json"])[
        "development"
    ]


def test_rejects_link_and_secret_without_printing_content(source):
    item = source / "safety_report/qa_untracked.py"
    item.unlink()
    item.symlink_to(source / ".env")
    with pytest.raises(ValueError, match="链接"):
        package.source_files(source, False)
    item.unlink()
    item.write_text('API_KEY = "fake_example_value"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="凭据") as err:
        package.source_files(source, False)
    assert "fake_example_value" not in str(err.value)


def test_verify_checks_sidecar_and_extracted_bytes(source, tmp_path, monkeypatch):
    monkeypatch.setattr(package, "ROOT", source)
    monkeypatch.setattr(package, "smoke", lambda folder, files: None)
    target = tmp_path / "企业问答.zip"
    result = package.run(target, False, False)
    assert package.run(target, True, False) == result
    sidecar = target.with_suffix(".zip.sha256")
    original = sidecar.read_bytes()
    sidecar.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="SHA256"):
        package.run(target, True, False)
    sidecar.write_bytes(original)
    (source / "safety_report/qa_untracked.py").write_bytes(b"# changed\n")
    with pytest.raises(ValueError, match="不匹配"):
        package.run(target, True, False)
