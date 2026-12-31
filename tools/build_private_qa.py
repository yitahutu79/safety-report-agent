"""Build or check a private QA source ZIP against the current local sources.

Run inside the enterprise + Open-RAG environment. This never starts a server.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "AnShe-PrivateQA"
DEPLOY = "deploy/enterprise/private5090"
LICENSES = "third_party/enterprise-dependencies"
LAUNCH = {
    "启动5090企业问答.command",
    "启动5090轻量问答.command",
    "启动本机演示问答.command",
    *(
        f"{DEPLOY}/{name}"
        for name in (
            "client.sh",
            "env.sh",
            "host.sh",
            "launch.sh",
            "launch.py",
            "README.md",
        )
    ),
}
ICONS = [
    "search",
    "layout-dashboard",
    "folder-open",
    "book-open",
    "sparkles",
    "clock-3",
    "shield-check",
    "sliders-horizontal",
    "file-text",
    "circle-check",
]
REQUIRED = {
    "tools/build_private_qa.py",
    "tools/qa_model_smoke.py",
    "tools/qa_private_smoke.py",
    "requirements.txt",
    "requirements-enterprise.txt",
    "requirements-openrag.txt",
    "deploy/enterprise/constraints-20261211.txt",
    "safety_report/__init__.py",
    "safety_report/enterprise_server.py",
    "safety_report/enterprise_qa.py",
    "safety_report/qa_route.py",
    "safety_report/qa_execution.py",
    "web/enterprise.html",
    "web/enterprise.js",
    "web/console.css",
    "web/registration.js",
    "web/brand-mark.svg",
    "web/fonts/LXGWWenKai-Regular.ttf",
    "web/fonts/NotoSerifSC-Regular.otf",
    *(f"web/ui-icons/{name}.svg" for name in ICONS),
    "third_party/lucide/LICENSE",
    "third_party/lucide/README.md",
    "third_party/lxgw-wenkai/LICENSE",
    "third_party/lxgw-wenkai/README.md",
    "third_party/noto-serif-sc/LICENSE",
    "third_party/noto-serif-sc/README.md",
    "third_party/bge-small-zh-LICENSE.txt",
    "third_party/gpt_researcher/LICENSE",
    f"{LICENSES}/README.md",
    f"{LICENSES}/installed-dependencies.json",
    f"{LICENSES}/libredwg/COPYING",
    f"{LICENSES}/pypinyin/LICENSE.txt",
}
# Only top-level Python modules may be discovered. Launchers and docs are named
# explicitly so a private deployment note or shell override cannot ride along.
MODULE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\.py")
SENSITIVE_NAME = re.compile(
    r"(?:^|[-_])(?:secrets?|credentials?|passwords?|token|local_config|user_config|private_key)(?=[-_.])",
    re.IGNORECASE,
)
CREDENTIAL = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\bsk-[\w-]{24,}"
    rb"|https?://[^\s/:]+:[^\s/@]+@"
    rb"|^\s*(?:export\s+)?(?:\w+_)?(?:api_key|password|secret|access_token)"
    rb"""\s*=\s*['"]?[A-Za-z0-9_+./=-]{12,}['"]?\s*$""",
    re.IGNORECASE | re.MULTILINE,
)


def source_files(root, development):
    """Use only known program directories and the checked-in license inventory."""
    root = root.resolve()
    names = REQUIRED.copy()
    if not development:
        names.update(LAUNCH)
    else:
        names.update(name for name in LAUNCH if (root / name).exists())
    directory = root / "safety_report"
    if directory.resolve() != directory:
        raise ValueError("拒绝链接目录 safety_report")
    names.update(
        f"safety_report/{p.name}"
        for p in directory.iterdir()
        if MODULE.fullmatch(p.name)
    )
    inventory = root / LICENSES / "installed-dependencies.json"
    if inventory.resolve() != inventory:
        raise ValueError("拒绝链接许可清单")
    for dep in json.loads(inventory.read_text(encoding="utf-8")):
        for name in dep["license_files"]:
            if not re.fullmatch(
                r"[\w-]+/(?:LICENSE(?:\.\w+)?|NOTICE|MODEL_LICENSES\.md)|pypdfium2/\w[\w+.-]*\.(?:md|ijg|txt)",
                name,
            ):
                raise ValueError("许可文件不在允许范围")
            names.add(f"{LICENSES}/{name}")
    files = {}
    for name in sorted(names):
        src = root / name
        if src.resolve() != src or not src.is_file() or not src.stat().st_size:
            raise ValueError(f"缺少交付文件、文件为空或包含链接 {name}")
        data = src.read_bytes()
        if SENSITIVE_NAME.search(src.name) or (
            src.suffix not in {".otf", ".ttf"} and CREDENTIAL.search(data)
        ):
            raise ValueError(f"疑似包含凭据，停止打包 {name}")
        files[name] = data
    manifest = {
        "development": development,
        "files": {
            name: hashlib.sha256(data).hexdigest() for name, data in files.items()
        },
    }
    files["manifest.json"] = json.dumps(manifest, indent=2, ensure_ascii=False).encode()
    return files


def mode(name):
    return stat.S_IFREG | (0o755 if name.endswith((".command", ".sh")) else 0o644)


def write_archive(archive, files):
    with ZipFile(archive, "w") as z:
        for name, data in files.items():
            info = ZipInfo(f"{PREFIX}/{name}")
            info.create_system = 3
            info.external_attr = mode(name) << 16
            z.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=6)


def unpack_checked(archive, files, folder):
    """Only materialize expected bytes from the trusted source tree."""
    with ZipFile(archive) as z:
        if z.namelist() != [f"{PREFIX}/{name}" for name in files]:
            raise ValueError("归档文件列表与白名单不一致")
        for name, data in files.items():
            info = z.getinfo(f"{PREFIX}/{name}")
            if (
                info.file_size != len(data)
                or info.external_attr >> 16 != mode(name)
                or z.read(info) != data
            ):
                raise ValueError(f"归档内容或权限不匹配 {name}")
            dst = folder / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            dst.chmod(stat.S_IMODE(mode(name)))


def smoke(folder, files):
    for font, license_dir in (
        ("LXGWWenKai-Regular.ttf", "lxgw-wenkai"),
        ("NotoSerifSC-Regular.otf", "noto-serif-sc"),
    ):
        digest = hashlib.sha256(files[f"web/fonts/{font}"]).hexdigest()
        if (
            f"SHA-256: {digest}"
            not in files[f"third_party/{license_dir}/README.md"].decode()
        ):
            raise ValueError(f"字体与来源记录不匹配 {font}")
    env = {
        "HOME": str(folder.parent),
        "PATH": os.defpath,
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HAYSTACK_TELEMETRY_ENABLED": "false",
        "SAFETY_LOCAL_EMBEDDINGS_ONLY": "1",
    }
    for name, data in files.items():
        if name.endswith(".py"):
            compile(data, name, "exec")
        if name.endswith((".sh", ".command")):
            shell = "/bin/zsh" if b"zsh" in data.splitlines()[0] else "/bin/bash"
            subprocess.run([shell, "-n", name], cwd=folder, env=env, check=True)
    # -I prevents the checkout or a caller's PYTHONPATH from hiding a missing module.
    script = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from safety_report import enterprise_server, enterprise_qa, qa_route, qa_execution, qa_openrag
from tools import qa_private_smoke, qa_model_smoke
from docling.backend.msword_backend import MsWordDocumentBackend
from docling.backend.msexcel_backend import MsExcelDocumentBackend
assert Path(enterprise_server.__file__).resolve().is_relative_to(Path.cwd())
assert qa_openrag.join_candidates([], [], [], 1) == []
"""
    subprocess.run(
        [sys.executable, "-IB", "-c", script],
        env=env,
        cwd=folder,
        timeout=90,
        check=True,
    )


def run(target, verify, development):
    if target.suffix != ".zip" or any(c in target.name for c in "\n\r\\"):
        raise ValueError("请提供 .zip 文件路径")
    files = source_files(ROOT, development)
    if not verify:
        target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        archive = target if verify else Path(tmp) / target.name
        if not verify:
            write_archive(archive, files)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = archive.with_suffix(".zip.sha256")
        line = f"{digest}  {target.name}\n"
        if verify and checksum.read_text(encoding="utf-8") != line:
            raise ValueError("归档 SHA256 校验失败")
        folder = Path(tmp) / PREFIX
        unpack_checked(archive, files, folder)
        smoke(folder, files)
        if not verify:
            checksum.write_text(line, encoding="utf-8")
            archive.replace(target)
            checksum.replace(target.with_suffix(".zip.sha256"))
    return {
        "archive": str(target),
        "sha256": digest,
        "files": len(files),
        "development": development,
    }


def main():
    cli = argparse.ArgumentParser(description="构建私有问答源码 ZIP 并验证解压和导入")
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="生成 ZIP 和 .zip.sha256")
    action.add_argument("--verify", type=Path, help="对照当前源码复核 ZIP、摘要及导入")
    cli.add_argument(
        "--development",
        action="store_true",
        help="开发测试时允许启动脚本和部署说明暂缺",
    )
    args = cli.parse_args()
    result = run(args.output or args.verify, bool(args.verify), args.development)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
