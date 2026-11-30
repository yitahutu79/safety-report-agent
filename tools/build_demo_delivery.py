"""Collect verified native demo packages, offline guides and screenshots.

Example: python tools/build_demo_delivery.py --mac dist/Mac.zip --windows outputs/Windows.zip
Only explicitly selected packages and public documentation enter the delivery.
"""
from __future__ import annotations

import argparse
import hashlib
import html
from pathlib import Path
import shutil
import subprocess
import zipfile

import markdown
from markdown.extensions.toc import slugify_unicode

from build_manual import CSS

ROOT = Path(__file__).resolve().parents[1]


def copy_package_with_current_guides(package: Path, target: Path) -> None:
    """Refresh outer guides without changing any native application binaries."""
    replacements = {
        '操作手册.md': ROOT / '操作手册.md',
        '操作手册.html': ROOT / '操作手册.html',
        '安装与迁移说明.md': ROOT / 'docs/交付与验收/桌面版安装与迁移说明.md',
        '技术说明.md': ROOT / 'docs/交付与验收/技术说明.md',
    }
    with zipfile.ZipFile(package) as original, zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as updated:
        prefix = original.namelist()[0].split('/')[0] + '/'
        for info in original.infolist():
            relative = info.filename.removeprefix(prefix)
            if relative in replacements:
                content = replacements[relative].read_bytes()
            elif relative.endswith('/_internal/docs/TESTING.md'):
                content = (ROOT / 'docs/TESTING.md').read_bytes()
            elif relative == '构建清单.txt':
                content = original.read(info) + '\n外层使用说明按2026-11-30三端Demo汇编更新，应用二进制保持原构建。\n'.encode()
            else:
                content = original.read(info)
            updated.writestr(info, content)
        tracked = subprocess.check_output(['git', 'ls-files', '-z', 'docs'], cwd=ROOT).decode().split('\0')
        for name in filter(None, tracked):
            source = ROOT / name
            if source.is_file() and prefix + name not in original.namelist():
                updated.write(source, prefix + name)
    with target.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    target.with_suffix('.zip.sha256').write_text(f'{digest}  {target.name}\n', encoding='utf-8')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mac', type=Path, required=True)
    parser.add_argument('--windows', type=Path, required=True)
    parser.add_argument('--date', default='20261130')
    args = parser.parse_args()
    for package in (args.mac, args.windows):
        if not package.is_file() or not zipfile.is_zipfile(package):
            parser.error(f'安装包不存在或不是有效ZIP：{package}')
    output = ROOT / 'outputs' / f'demo-delivery-{args.date}'
    folder = output / f'安设智编-Demo测试版-{args.date}'
    if folder.exists():
        parser.error(f'目标已存在，请先另存或指定其他日期：{folder}')
    folder.mkdir(parents=True)
    for platform, package in [('Mac', args.mac), ('Windows', args.windows)]:
        target = folder / '安装包' / platform
        target.mkdir(parents=True)
        copy_package_with_current_guides(package, target / package.name)
    shutil.copytree(output / 'screenshots', folder / 'screenshots')
    for name in ['操作手册.md', '操作手册.html']:
        shutil.copy2(ROOT / name, folder / name)
    # Copy only version-controlled documentation, never local project data.
    tracked = subprocess.check_output(['git', 'ls-files', '-z', 'docs'], cwd=ROOT).decode().split('\0')
    for name in filter(None, tracked):
        source = ROOT / name
        if source.is_file():
            destination = folder / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    licenses = folder / '第三方许可'
    for source in (ROOT / 'third_party').rglob('*'):
        if source.is_file() and (source.name.upper().startswith(('LICENSE', 'NOTICE')) or source.name == 'README.md'):
            destination = licenses / source.relative_to(ROOT / 'third_party')
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    source = (ROOT / 'docs/交付与验收/Demo三端使用与技术说明.md').read_text()
    source = source.replace('images/demo-20261130/', 'screenshots/')
    (folder / 'Demo三端使用与技术说明.md').write_text(source, encoding='utf-8')
    converter = markdown.Markdown(extensions=['tables', 'toc', 'fenced_code', 'sane_lists'],
        extension_configs={'toc': {'toc_depth': '2', 'slugify': slugify_unicode}})
    body = converter.convert(source).replace('<table>', '<div class="table-wrap"><table>').replace('</table>', '</table></div>')
    extra_css = 'img{max-width:100%;height:auto;border:1px solid #dfe7e1;border-radius:8px}.demo{background:#fff3d7;color:#674600;padding:12px 18px;border-radius:8px;margin-bottom:24px}nav a{overflow-wrap:anywhere}'
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>安设智编 Demo 测试版使用与技术说明</title><style>{CSS}{extra_css}</style>
<div class="wrap"><header class="hero"><span class="eyebrow">DEMO · TEST BUILD</span><h1>安设智编 · 三端使用与技术说明</h1><p>供测试和演示，非最终交付版本 · {html.escape(args.date)}</p>
<div class="hero-actions"><a class="button" href="https://report.lijie.website/">进入网页演示站 ↗</a><a class="button secondary" href="操作手册.html">完整操作手册</a><button class="button secondary" onclick="window.print()">打印 / 另存为PDF</button></div></header>
<div class="demo">请先完整解压交付包。访问密码另行提供；包内不含客户资料、模型密钥或本地大模型权重。</div>
<div class="layout"><nav aria-label="说明目录">{converter.toc}</nav><article>{body}</article></div></div></html>'''
    (folder / '先读我.html').write_text(page, encoding='utf-8')
    (folder / '网页演示站.url').write_text('[InternetShortcut]\nURL=https://report.lijie.website/\n', encoding='utf-8')
    record = output / '测试与交付清单.md'
    if record.exists():
        shutil.copy2(record, folder / record.name)
    hashes = []
    for path in sorted(folder.rglob('*')):
        if path.is_file():
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            hashes.append(f'{digest}  {path.relative_to(folder).as_posix()}')
    (folder / 'SHA256SUMS.txt').write_text('\n'.join(hashes) + '\n', encoding='utf-8')
    archive = output / f'安设智编-Demo测试交付包-{args.date}.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=2) as bundle:
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                # Native packages are already compressed; avoid recompressing hundreds of MB.
                bundle.write(path, path.relative_to(folder.parent), compress_type=zipfile.ZIP_STORED if path.suffix == '.zip' else zipfile.ZIP_DEFLATED)
    with archive.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    archive.with_suffix('.zip.sha256').write_text(f'{digest}  {archive.name}\n', encoding='utf-8')
    print(f'交付文件夹：{folder}\n压缩包：{archive}\nSHA-256：{digest}')


if __name__ == '__main__':
    main()
