"""Build the offline enterprise guide and a clean local development source ZIP.

Run with the development environment (requires Markdown):
    .venv/bin/python tools/build_enterprise_delivery.py
Only --with-embeddings includes a pinned public model. Never include user or index data.
"""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

import markdown
from markdown.extensions.toc import slugify_unicode

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ROOT / "docs/数据库改造"
SECTIONS = [
    ("交付物索引.md", "deliverables", "七项交付物"),
    ("登录改密与邮箱找回.md", "password-recovery", "登录、改密与找回"),
    ("公网功能验收-2026-12-26.md", "public-dec26", "公网实测与待验"),
    ("七类文件验收简报-2026-12-26.md", "files-dec26", "七类文件本机验收"),
    ("七类文件问答复测-2026-12-26.md", "answers-dec26", "问答复测记录"),
    ("法规每日更新验收-2026-12-26.md", "feeds-dec26", "法规日更记录"),
    ("计费复测-2026-12-26.md", "billing-dec26", "订阅计费复测"),
    ("独立部署双库概览.md", "realm-summary", "独立部署双库概览"),
    ("操作手册.md", "use", "操作与截图"),
    ("综合平台使用说明.md", "platform", "综合平台说明"),
    ("整体验收与签字记录.md", "acceptance", "整体验收与签字"),
    ("需求对照与实施状态.md", "scope", "需求实施对照"),
    ("系统架构图.md", "architecture", "系统架构图"),
    ("架构与数据库设计.md", "database", "数据库设计与技术"),
    ("隔离拓扑与验收说明.md", "isolation", "双库隔离"),
    ("部署与API.md", "deploy", "部署手册"),
    ("环境配置手册.md", "environment", "环境配置"),
    ("接口API文档.md", "api", "接口 API"),
    ("功能测试报告.md", "tests", "功能测试记录"),
    ("安全测试报告.md", "security", "安全测试记录"),
]
DELIVERABLES = {
    "系统源码": ["safety_report/platform_server.py", "web/index.html", "requirements.txt",
                 "requirements-enterprise.txt", "deploy/enterprise/compose.yml",
                 "tools/run_platform.py", "tests/test_platform_gateway.py"],
    "部署与环境": ["docs/数据库改造/登录改密与邮箱找回.md", "docs/数据库改造/部署与API.md", "docs/数据库改造/环境配置手册.md"],
    "接口API": ["docs/数据库改造/接口API文档.md"],
    "数据库设计": ["docs/数据库改造/架构与数据库设计.md", "docs/数据库改造/数据库初始化结构.sql",
                  "docs/数据库改造/assets/数据库逻辑关系.svg"],
    "系统架构": ["docs/数据库改造/系统架构图.md", "docs/数据库改造/assets/系统总体架构.svg",
                 "docs/数据库改造/assets/报告与知识流程.svg"],
    "功能测试": ["docs/数据库改造/功能测试报告.md"] + [f"docs/数据库改造/{name}" for name, _, _ in SECTIONS if name.endswith("2026-12-26.md")],
    "安全测试": ["docs/数据库改造/安全测试报告.md"],
}


def build_guide(delivery_date: str) -> None:
    sections, navigation = [], []
    names = {name: anchor for name, anchor, _ in SECTIONS}
    for name, anchor, label in SECTIONS:
        converter = markdown.Markdown(
            extensions=["tables", "fenced_code", "toc", "sane_lists"],
            extension_configs={"toc": {"slugify": lambda value, sep, a=anchor: a + "-" + slugify_unicode(value, sep)}},
        )
        body = converter.convert((GUIDES / name).read_text(encoding="utf-8"))
        body = re.sub(
            r'(<pre><code class="language-mermaid">.*?</code></pre>)',
            r'<details><summary>查看 Mermaid 图源</summary>\1</details>',
            body,
            flags=re.DOTALL,
        )
        for other, target in names.items():
            body = body.replace(f'href="{other}"', f'href="#{target}"')
        body = body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")
        sections.append(f'<section id="{anchor}">{body}</section>')
        navigation.append(f'<a href="#{anchor}">{html.escape(label)}</a>')
    page = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>企业资料库 · 本机开发测试版使用与技术说明</title>
<style>
:root{color-scheme:light}*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#17283b;font:16px/1.85 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
header{padding:40px max(24px,calc((100vw - 1260px)/2));background:#142c43;color:#fff}header p{color:#dbe7f0;max-width:850px}h1{line-height:1.4}h2,h3{line-height:1.55;margin-top:2em}a{color:#105b93;text-decoration:underline;text-underline-offset:3px}header a{color:#fff}
.layout{max-width:1320px;margin:auto;display:grid;grid-template-columns:200px minmax(0,1fr);gap:28px;padding:30px 24px}nav{position:sticky;top:24px;align-self:start;max-height:calc(100vh - 48px);overflow:auto}nav a{display:block;padding:10px 12px;margin:3px 0;background:white;border:1px solid #d9e1e8;border-radius:6px;font-size:14px}
article{min-width:0}section{background:#fff;padding:30px 36px;margin-bottom:28px;border:1px solid #d9e1e8;border-radius:10px;scroll-margin-top:16px}section>h1{font-size:28px;border-bottom:1px solid #d9e1e8;padding-bottom:18px}img{display:block;max-width:100%;height:auto;border:1px solid #d9e1e8;border-radius:6px;margin:24px 0}pre{padding:18px;background:#eef3f6;overflow:auto;font-size:13px}code{overflow-wrap:anywhere}p code,li code{background:#eef3f6;padding:2px 4px;border-radius:3px}table{border-collapse:collapse;min-width:600px;width:100%;font-size:14px}td,th{padding:10px 12px;border:1px solid #ccd7e0;vertical-align:top;text-align:left}th{background:#eaf0f4}.table-wrap{overflow:auto;margin:20px 0}.tag{display:inline-block;font-size:13px;background:#dbe9f4;color:#183e5d;padding:3px 10px;border-radius:4px}button{border:1px solid #dbe7f0;padding:9px 14px;background:#fff;color:#17283b;border-radius:5px;cursor:pointer;font:inherit}footer{padding:12px 24px 40px;text-align:center;color:#4a6072}
@media(max-width:760px){.layout{display:block;padding:16px}nav{position:static;max-height:none;display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-bottom:20px}nav a{margin:0}section{padding:18px}header{padding:24px}section>h1{font-size:24px}}
@media print{body{background:white;font-size:11pt}header{background:white;color:#17283b;padding:0}header p{color:#17283b}header button,nav{display:none}.layout{display:block;padding:0}section{padding:0;border:0;page-break-before:always}img{max-height:24cm;object-fit:contain}pre{white-space:pre-wrap}table{min-width:0;font-size:9pt}.table-wrap{overflow:visible}}
</style></head><body><header><span class="tag">本机开发测试版 · DELIVERY_DATE</span>
<h1>安设智编 · 使用、技术与验收说明</h1><p>本包供开发协作、演示和样本验证。报告、知识与账号使用 8765 综合入口，内外库按各自账号和存储运行。截图供操作对照。</p>
<button type="button" onclick="window.print()">打印 / 另存为PDF</button></header>
<div class="layout"><nav aria-label="说明目录">NAVIGATION</nav><article>SECTIONS</article></div>
<footer>源码开发交付 · 正式支付平台联调、目标平台与生产合规验收另行完成</footer></body></html>'''
    page = page.replace("DELIVERY_DATE", delivery_date)
    (GUIDES / "先读我.html").write_text(page.replace("NAVIGATION", "".join(navigation)).replace("SECTIONS", "".join(sections)), encoding="utf-8")


def source_paths() -> list[Path]:
    # Untracked files may contain local-only setup or private notes.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    candidates = {ROOT / p for p in tracked if p}
    excluded = {".git", ".enterprise", ".impeccable", ".venv", ".venv-enterprise", ".venv-researcher", "__pycache__", ".pytest_cache", "outputs", "backups", "data"}
    result = []
    for path in sorted(candidates):
        relative = path.relative_to(ROOT)
        if not path.is_file() or path.is_symlink() or any(part in excluded for part in relative.parts):
            continue
        if path.suffix in {".pyc", ".key", ".aesgcm", ".db", ".sqlite", ".sqlite3", ".log"} or path.name.endswith(".admin.json") or path.name == ".DS_Store":
            continue
        if path.name.startswith(".env") and path.name != ".env.example":
            continue
        if relative.parts[:2] == ("deploy", "enterprise") and len(relative.parts)>2 and relative.parts[2] in {"state", "keys", "payments", "models"}:
            continue
        if path.suffix in {".py", ".js", ".md", ".html", ".json", ".txt", ".yml", ".yaml", ".command", ".ps1", ".example"}:
            content = path.read_text(encoding="utf-8", errors="replace")
            if re.search(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", content) or re.search(r"\bsk-[A-Za-z0-9]{28,}\b", content):
                raise ValueError(f"凭据模式需要人工检查，不输出内容：{relative}")
        result.append(path)
    return result


# Only the verified CPU model snapshot can enter a delivery. No cache directory traversal.
MODEL_CACHE = "models--Qdrant--bge-small-zh-v1.5"
MODEL_FILES = {
    "refs/main": "d96bbba2e83389b41a9df058631daa5a8b6f3fcb4444a1a8a4acfd063636f3db",
    "files_metadata.json": "6a13b77fcc0c3e797c8df75b6dfe9cfc13f26cdbfa8f5c848bc4ce9672ce4af2",
    "snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59/model_optimized.onnx": "1294ea4b6331115a353d81f96b85e8c8d7fdcc284453d5b2fab5b016230aad38",
    "snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59/config.json": "9088751d39abbf86ec3d19ffca92ad62ad19075f7e59712e6c71217fa125d1d3",
    "snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59/special_tokens_map.json": "b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3",
    "snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59/tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    "snapshots/46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59/tokenizer_config.json": "e6f3b96db926a37d4039995fbf5ad17de158dfb8f6343d607e4dbaad18d75f5a"
}


def bundle_embeddings(folder):
    relative = Path(".enterprise/models/embeddings") / MODEL_CACHE
    for name, digest in MODEL_FILES.items():
        src = ROOT / relative / name
        if not src.is_file() or hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            raise ValueError(f"离线向量模型缺失或校验失败，已停止打包：{name}")
        dst = folder / relative / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    shutil.copyfile(ROOT / "third_party/bge-small-zh-LICENSE.txt", folder / relative / "LICENSE.txt")


def main() -> None:
    cli = argparse.ArgumentParser(description="生成资料库与报告综合平台源码交付包")
    cli.add_argument("--date", type=date.fromisoformat, default=date.today())
    cli.add_argument("--all-passed", type=int)
    cli.add_argument("--enterprise-passed", type=int)
    cli.add_argument("--with-embeddings", action="store_true", help="附带已校验的离线中文向量模型")
    args = cli.parse_args()
    results = {"all": args.all_passed, "enterprise_isolated": args.enterprise_passed}
    if any(value is not None for value in results.values()) and not all(
        value is not None and value > 0 for value in results.values()
    ):
        cli.error("填写已验证的测试数量时，两组通过数都必须为正整数")
    summary = (
        f"本次全量回归 {args.all_passed} 项、独立企业环境 {args.enterprise_passed} 项通过。"
        if args.all_passed is not None else "自动化验证的执行范围及结果见功能测试报告。"
    )
    delivery_date = args.date.isoformat()
    tag = args.date.strftime("%Y%m%d")
    build_guide(delivery_date)
    paths = source_paths()
    included = {path.relative_to(ROOT).as_posix() for path in paths}
    missing = {path for files in DELIVERABLES.values() for path in files} - included
    if missing:
        raise ValueError("缺少交付文件：" + "、".join(sorted(missing)))
    output = ROOT / "outputs" / f"enterprise-delivery-{tag}"
    folder = output / ("安设智编-离线向量测试版" if args.with_embeddings else "企业资料库-本机开发测试版")
    if folder.exists():
        shutil.rmtree(folder)  # Only replace this script's fixed generated destination.
    folder.mkdir(parents=True)
    model_note = "不包含模型权重。"
    if args.with_embeddings:
        bundle_embeddings(folder)
        model_note = "附带 BAAI/bge-small-zh-v1.5 中文向量模型（Qdrant ONNX）。请完整保留 .enterprise/models 目录。问答大模型、OCR 和语音模型另行配置。"
    for path in paths:
        destination = folder / path.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    (folder / "先读我.html").write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=docs/数据库改造/先读我.html"><title>企业资料库使用说明</title><a href="docs/数据库改造/先读我.html">打开使用说明与测试记录</a></html>', encoding="utf-8")
    (folder / "交付说明.txt").write_text(f'''安设智编 · 本机开发测试版 · {delivery_date}

先完整解压，再双击“先读我.html”阅读。
公网测试站 https://report.lijie.website/ 可选择企业内部账号或订阅账号。仅注册体验请选择「注册订阅账号」。
改密请到「账号设置 → 修改密码」。邮箱找回需要管理员先配置发信服务，用户提前验证邮箱。详见「登录、改密与找回」。
本包为源码、启动器、部署配置、操作截图、技术说明与测试记录。
本包供开发测试，需安装运行环境。不含客户原件、线上数据或运行凭据。{model_note}
请先看「七项交付物」，按部署和环境手册安装报告及企业库两套环境、Office/视频/CAD工具及本地模型。
本机只需启动一次工作台，访问 http://127.0.0.1:8765/，在登录页选择「企业内部账号」或「订阅账号」。正式环境按域分开部署。
Mac启动器已实测。Windows脚本、Linux容器配置需在对应目标系统进一步验收。
{summary} 九条签字标准与复测要求见「整体验收与签字记录」。
公网测试站已验证微信和支付宝固定收款码显示、取消及未付款订单自然超时，演示请勿转账。官方商户联调待验。本包不含收款码。
操作截图来自本机。视频在本机和测试站使用经授权原片及加独立字幕的技术副本验证，原片未随包分发。
请单独保管主账户凭据及加密密钥。切勿上传到 GitHub 或嵌入分享链接。
第三方许可与开源复用说明位于 third_party 及架构文档。外部工具和未附带的模型需另行安装并遵守许可。
''', encoding="utf-8")
    manifest = {
        "version": f"enterprise-local-demo-{tag}", "type": "source-development-demo",
        "date": delivery_date, "automated_tests": results, "deliverables": DELIVERABLES, "files": {},
    }
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            manifest["files"][path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "交付清单.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    archive = output / (folder.name + ".zip")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                bundle.write(path, path.relative_to(output))
    with zipfile.ZipFile(archive) as bundle:
        expected = {f"{folder.name}/{path}": digest for path, digest in manifest["files"].items()}
        if (bundle.testzip() is not None
                or set(bundle.namelist()) != set(expected) | {f"{folder.name}/交付清单.json"}
                or any(hashlib.sha256(bundle.read(path)).hexdigest() != digest for path, digest in expected.items())):
            raise ValueError("交付包与清单校验不一致")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    print(json.dumps({"folder": str(folder), "archive": str(archive), "files": len(manifest["files"])+1, "megabytes": round(archive.stat().st_size/1024**2, 2)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
