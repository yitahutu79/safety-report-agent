"""Bound PDF and OCR work so one file cannot hold the report queue indefinitely."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .documents import parse_file
from .provider import GenerationCancelled


def parse_report_pdf(path, on_page, cancel_event=None, page_timeout=90, file_timeout=900):
    if getattr(sys, 'frozen', False):
        return parse_file(path, on_page=on_page)
    with tempfile.TemporaryDirectory(prefix='report-pdf-') as folder:
        progress, result = Path(folder) / 'progress', Path(folder) / 'result'
        command = [sys.executable, '-m', __spec__.name, str(Path(path).resolve()), str(progress), str(result)]
        with subprocess.Popen(command, cwd=Path(__file__).resolve().parent.parent,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL) as process:
            started = activity = time.monotonic()
            last_progress = ''
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise GenerationCancelled()
                    update = progress.read_text() if progress.exists() else ''
                    if update and update != last_progress:
                        page, total, phase = json.loads(update)
                        on_page(page, total, phase)
                        last_progress, activity = update, time.monotonic()
                    if process.poll() is not None:
                        break
                    now = time.monotonic()
                    if now - activity > page_timeout or now - started > file_timeout:
                        raise ValueError('PDF 单页处理无响应或耗时超过上限，已继续读取其余文件。请拆分原件或提供带文字层的 PDF 后重试。')
                    time.sleep(0.2)
                if result.exists():
                    value = json.loads(result.read_text())
                    if 'error' in value:
                        raise ValueError(value['error'])
                    return value['document']
                raise ValueError('PDF 读取进程异常退出，已继续读取其余文件')
            finally:
                if process.poll() is None:
                    process.kill()


def main():
    source, progress, result = map(Path, sys.argv[1:])
    def on_page(page, total, phase):
        pending = progress.with_suffix('.tmp')
        pending.write_text(json.dumps([page, total, phase]))
        pending.replace(progress)
    try:
        payload = {'document': parse_file(source, on_page=on_page)}
    except Exception as error:
        payload = {'error': str(error)}
    result.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main()
