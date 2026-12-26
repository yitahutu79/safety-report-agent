"""Local open-source media adapters and server-side watermarked raster previews."""

import hashlib, io, json, math, os, re, shutil, subprocess, sys, tempfile, threading, time
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

from .assets import VIDEO
IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
OFFICE = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp"}


def program(name):
    configured = os.environ.get("ENTERPRISE_" + name.upper())
    candidates = [
        configured,
        shutil.which(name),
        str(Path.home() / ".local/bin" / name),
        "/opt/homebrew/bin/" + name,
    ]
    return next((str(x) for x in candidates if x and Path(x).is_file() and os.access(x, os.X_OK)), None)


def office():
    from .pagination import find_engine

    return find_engine() or next(
        (
            str(p)
            for p in [
                Path.home() / "Applications/LibreOffice.app/Contents/MacOS/soffice"
            ]
            if p.is_file()
        ),
        None,
    )


def run(args, timeout=120, env=None):
    result = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
        env=env,
    )
    if result.returncode:
        raise ValueError("本地格式转换失败，请检查文件完整性、密码或转换器支持情况")
    return result.stdout


def office_modules(engine):
    """The launcher alone is present even on a Writer-only Debian install."""
    enabled = bool(engine and os.access(engine, os.X_OK))
    names = ("writer", "calc", "impress")
    if not enabled:
        return {key: False for key in names}
    root = Path(engine).resolve().parent.parent
    registry = root / ("Resources" if sys.platform == "darwin" else "share") / "registry"
    # Alternate builds can ship a single combined registry. Only infer individual
    # missing modules if at least one of the split registrations is present.
    modules = {key: (registry / (key + ".xcd")).is_file() for key in names}
    return modules if any(modules.values()) else {key: enabled for key in names}


def convert_office(source, out, extension="pdf"):
    engine = office()
    if not engine:
        raise ValueError("未安装LibreOffice，无法预览或转换此Office格式")
    module = {".doc": "writer", ".docx": "writer", ".odt": "writer",
              ".xls": "calc", ".xlsx": "calc", ".ods": "calc",
              ".ppt": "impress", ".pptx": "impress", ".odp": "impress"}.get(source.suffix.lower())
    if module and not office_modules(engine)[module]:
        raise ValueError("当前服务器缺少 LibreOffice " + module.title() + "，请管理员安装后重试预览")
    profile = out / "profile"
    profile.mkdir(exist_ok=True)
    security = profile / "user"
    security.mkdir(exist_ok=True)
    (security / "registrymodifications.xcu").write_text(
        """<?xml version="1.0"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item><item oor:path="/org.openoffice.Office.Common/Load"><prop oor:name="UpdateDocMode" oor:op="fuse"><value>0</value></prop></item></oor:items>"""
    )
    # Reuse the existing pagination renderer's isolated Fontconfig approach;
    # explicitly include bundled OFL Chinese fonts instead of relying on OS fallback.
    from xml.sax.saxutils import escape

    fonts = Path(__file__).resolve().parent.parent / "web/fonts"
    cache = out / "font-cache"
    cache.mkdir(exist_ok=True)
    directories = [
        str(fonts),
        "/System/Library/Fonts",
        "/System/Library/Fonts/Supplemental",
        "/Library/Fonts",
        str(Path.home() / "Library/Fonts"),
        "/usr/share/fonts",
    ]
    aliases = [
        "宋体",
        "仿宋",
        "楷体",
        "黑体",
        "微软雅黑",
        "等线",
        "SimSun",
        "SimHei",
        "FangSong",
        "KaiTi",
        "Microsoft YaHei",
        "DengXian",
    ]
    fontconf = out / "fonts.conf"
    fontconf.write_text(
        "<fontconfig>"
        + "".join("<dir>" + escape(d) + "</dir>" for d in directories)
        + "<cachedir>"
        + escape(str(cache))
        + "</cachedir>"
        + "".join(
            "<alias><family>"
            + escape(name)
            + "</family><prefer><family>Noto Serif SC</family><family>Songti SC</family></prefer></alias>"
            for name in aliases
        )
        + "</fontconfig>"
    )
    environment = {
        **os.environ,
        "FONTCONFIG_FILE": str(fontconf),
        "XDG_CACHE_HOME": str(cache),
    }
    run(
        [
            engine,
            "-env:UserInstallation=" + profile.as_uri(),
            "--headless",
            "--nologo",
            "--nodefault",
            "--norestore",
            "--convert-to",
            extension,
            "--outdir",
            str(out),
            str(source),
        ],
        180,
        env=environment,
    )
    target = out / (source.stem + "." + extension)
    if not target.is_file():
        raise ValueError("Office转换未产生文件")
    return target


def cad_source(source, out):
    if source.suffix.lower() == ".dxf":
        return source
    converter = program("dwg2dxf")
    if not converter:
        raise ValueError("DWG需安装GNU LibreDWG的dwg2dxf；锁文件dwl/dwl2不是图纸")
    target = out / "drawing.dxf"
    run([converter, "-y", "-o", str(target), str(source)], 180)
    if not target.exists():
        raise ValueError("DWG未能转换为DXF")
    return target


_LARGE_CAD = 128 * 1024**2
_cairo_import = threading.Lock()


@lru_cache(maxsize=1)
def _cairo_renderer():
    # On Apple Silicon the default ctypes search does not include Homebrew.
    # Supply only an installed Cairo directory while the native module is loaded.
    with _cairo_import:
        key = "DYLD_FALLBACK_LIBRARY_PATH"
        old = os.environ.get(key)
        if sys.platform == "darwin" and Path("/opt/homebrew/lib/libcairo.2.dylib").is_file():
            os.environ[key] = (old or "/usr/local/lib:/usr/lib") + ":/opt/homebrew/lib"
        try:
            import cairosvg
            return cairosvg
        except (OSError, ImportError) as exc:
            raise ValueError("图纸预览需安装 Cairo 和 CairoSVG，请管理员核对运行环境") from exc
        finally:
            if sys.platform == "darwin":
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old


def _cad_entities(path):
    import ezdxf

    if path.stat().st_size >= _LARGE_CAD:
        # A converted DWG may expand to hundreds of MB. Iterate instead of
        # instantiating the entire drawing, its blocks and all geometry.
        from ezdxf.addons import iterdxf
        types = ("TEXT", "MTEXT", "ATTRIB", "DIMENSION", "INSERT")
        for entity in iterdxf.modelspace(path, types=types, errors="replace"):
            # The streaming reader may also yield unpaired SEQEND markers.
            if entity.dxftype() in types:
                yield "Model", entity
        return

    doc = ezdxf.readfile(path, errors="replace")
    # The modelspace already belongs to doc.layouts.
    for block in doc.layouts:
        for entity in block.query("TEXT MTEXT ATTRIB DIMENSION INSERT"):
            yield block.name, entity


def cad_text(source, checkpoint=None):
    with tempfile.TemporaryDirectory(prefix="safety-cad-") as tmp:
        chunks = []
        for n, (layout, item) in enumerate(_cad_entities(cad_source(source, Path(tmp)))):
            if checkpoint and n % 256 == 0:
                checkpoint()
            for entity in item.attribs if item.dxftype() == "INSERT" else (item,):
                text = (entity.plain_text() if entity.dxftype() == "MTEXT"
                        else str(entity.dxf.get("text", "")))
                if text.strip() and text.strip() != "<>":
                    chunks.append({
                        "text": text,
                        "locator": f"CAD/{layout}/entity[{entity.dxf.handle}]",
                    })
        return chunks


def ocr(path):
    from .ocr import _engine, _ENGINE_LOCK, ordered_ocr_text

    with _ENGINE_LOCK:
        r = _engine()(path if isinstance(path, Image.Image) else str(path))
    return ordered_ocr_text(r.txts, r.boxes)


def video_info(source):
    executable = program("ffprobe")
    if not executable:
        raise ValueError("未安装FFmpeg/ffprobe")
    return json.loads(
        run(
            [
                executable,
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(source),
            ],
            30,
        )
    )


def subtitle_cues(text, track):
    """Keep each embedded subtitle cue separately searchable and seekable."""
    stamp = re.compile(r"(\d{2}:\d{2}:\d{2}[,.]\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2}[,.]\d{3})")

    def seconds(value):
        hour, minute, second = value.replace(",", ".").split(":")
        return int(hour) * 3600 + int(minute) * 60 + float(second)

    for block in re.split(r"\n\s*\n", text.strip()):
        match = stamp.search(block)
        if match:
            content = re.sub(r"<[^>]*>", "", block[match.end():].partition("\n")[2]).strip()
            if content:
                start, end = (seconds(value) for value in match.groups())
                yield {"text": content, "locator": f"video[{start:.3f}s-{end:.3f}s]/subtitle[{track}]"}


FRAME_OCR_VERSION = 2


def frame_texts(source, duration, stats, checkpoint, progress, previous=None):
    """Sample at integer seconds so clicking a hit seeks to the same preview frame."""
    if not 0 < duration <= 7200:
        raise ValueError("视频时长无效")
    interval = max(1, math.ceil(duration / 600))
    previous = previous or {}
    old_times = previous.get("frame_times")
    if old_times is None:
        old_times = [round(i * previous.get("interval", 0), 1)
                     for i in range(previous.get("frames", 0))]
    known = set(old_times)
    progress(f"正在按 {interval} 秒间隔补充画面字幕")
    if checkpoint:
        checkpoint()
    hits = []
    with tempfile.TemporaryDirectory(prefix="safety-frames-") as tmp:
        folder = Path(tmp)
        run([program("ffmpeg"), "-nostdin", "-v", "error", "-i", str(source),
             "-vf", f"fps=fps=1/{interval}:start_time=0:round=up,scale=1280:-2",
             "-frames:v", "600", "-q:v", "2", str(folder / "frame-%04d.jpg")], 300)
        frames = sorted(folder.glob("frame-*.jpg"))
        if not frames:
            raise ValueError("视频未取得画面，请确认视频流可以解码")
        for i, frame in enumerate(frames):
            if checkpoint:
                checkpoint()
            second = i * interval
            if second in known:
                continue
            progress(f"正在识别画面和画面内字幕 {i + 1}/{len(frames)}")
            text = ocr(frame)
            if text:
                hits.append({"text": text, "locator": f"video[{second:.1f}s]/frame-ocr"})
            known.add(float(second))
    stats.update(frames=len(known), frame_times=sorted(known), interval=interval,
                 duration=duration, frame_ocr_version=FRAME_OCR_VERSION)
    return hits


def supplement_project_frames(path, cached, checkpoint, progress):
    """Only append new OCR. Existing evidence IDs, ASR and subtitle tracks stay unchanged."""
    previous = cached["video"]
    stats = dict(previous)
    hits = frame_texts(path, previous["duration"], stats, checkpoint, progress, previous)
    stats["ocr"] = previous.get("ocr", 0) + len(hits)
    blocks = list(cached["blocks"])
    chunks = list(cached["chunks"])
    digest = cached["sha256"]
    for hit in hits:
        block = dict(hit, kind="paragraph")
        eid = hashlib.sha256(f"{digest}:{hit['locator']}:{len(chunks)}".encode()).hexdigest()[:20]
        blocks.append(block)
        chunks.append(dict(block, source=path.name, sha256=digest, offset=0, id=eid))
    return {**cached, "video": stats, "blocks": blocks, "chunks": chunks}


def video_text(source, checkpoint=None, progress=None, stats=None):
    stats = stats if stats is not None else {}
    progress = progress or (lambda message: None)
    progress("正在检查视频和音轨")
    ffmpeg = program("ffmpeg")
    info = video_info(source)
    duration = float(info.get("format", {}).get("duration", 0))
    if not 0 < duration <= 7200:
        raise ValueError("单视频需大于0且不超过2小时，请先分段")
    chunks = []
    with tempfile.TemporaryDirectory(prefix="safety-video-") as tmp:
        folder = Path(tmp)
        chunks.extend(frame_texts(source, duration, stats, checkpoint, progress))
        subtitle_streams = [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle"]
        stats.update(subtitle_tracks=len(subtitle_streams), has_audio=any(
            stream.get("codec_type") == "audio" for stream in info.get("streams", [])))
        progress("正在提取独立字幕轨")
        for track, _ in enumerate(subtitle_streams[:8]):
            if checkpoint:
                checkpoint()
            subtitle = folder / f"subtitle-{track}.srt"
            try:
                run([ffmpeg, "-nostdin", "-v", "error", "-i", str(source),
                     "-map", f"0:s:{track}", str(subtitle)], 60)
                chunks.extend(subtitle_cues(subtitle.read_text(encoding="utf-8-sig", errors="replace"), track + 1))
            except ValueError:
                continue  # Burned-in and visible subtitles are sampled via frame OCR.
        if stats["has_audio"]:
            if os.environ.get("ANSHE_LOW_MEMORY") == "1":
                # OCR and Whisper run in sequence, so free the detector before loading ASR.
                import gc
                from .ocr import _engine, _ENGINE_LOCK
                with _ENGINE_LOCK:
                    _engine.cache_clear()
                gc.collect()
            progress("正在提取音轨并用本机 Whisper 转写语音")
            audio = folder / "audio.wav"
            run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(source),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    str(audio),
                ],
                300,
            )
            location = Path(
                os.environ.get(
                    "ENTERPRISE_ASR_MODEL",
                    str(
                        Path(__file__).resolve().parent.parent
                        / ".enterprise/models/whisper-small"
                    ),
                )
            )
            output = folder / "speech.json"
            with output.open("wb") as stream:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-X", "utf8",
                        "-m",
                        "safety_report.enterprise_asr",
                        str(audio),
                        str(location),
                    ],
                    stdout=stream,
                    stderr=subprocess.DEVNULL,
                    cwd=str(Path(__file__).resolve().parent.parent),
                )
                start = time.monotonic()
                try:
                    while process.poll() is None:
                        if checkpoint:
                            checkpoint()
                        if time.monotonic() - start > 1800:
                            raise ValueError("本地语音识别超时，请拆分视频")
                        time.sleep(0.25)
                    if process.returncode:
                        raise ValueError("本地语音识别失败，请核对Whisper模型与音轨")
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
            chunks.extend(json.loads(output.read_text(encoding="utf-8")))
    stats.update(ocr=sum("/frame-ocr" in c["locator"] for c in chunks),
                 subtitles=sum("/subtitle[" in c["locator"] for c in chunks),
                 speech=sum("/asr" in c["locator"] for c in chunks))
    return chunks


def project_video(path, checkpoint=None, progress=None):
    stats = {}
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    entries = video_text(path, checkpoint, progress, stats)
    blocks, chunks = [], []
    for i, entry in enumerate(entries):
        block = {**entry, "kind": "paragraph"}
        blocks.append(block)
        eid = hashlib.sha256(f"{digest}:{entry['locator']}:{i}".encode()).hexdigest()[:20]
        chunks.append({**block, "source": path.name, "sha256": digest, "offset": 0, "id": eid})
    return {"file": path.name, "sha256": digest, "video": stats, "blocks": blocks,
            "chunks": chunks, "warnings": [] if chunks else ["未识别到画面文字、字幕或语音"]}


def font(size):
    for name in [
        str(
            Path(__file__).resolve().parent.parent / "web/fonts/LXGWWenKai-Regular.ttf"
        ),
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]:
        if Path(name).is_file():
            return ImageFont.truetype(name, size)
    return ImageFont.load_default(size=size)


def watermark_layer(size, label, light=False):
    """Draw once at high resolution, then repeat a translucent, staggered stamp."""
    width, height = size
    name, *identity = " ".join(str(label).split()).rsplit(" / ", 2)
    caption = name[:12] + (f"  ·  {identity[0]}" if identity else "")
    stamp_time = identity[-1] if len(identity) == 2 else ""
    scale = max(12, min(26, round(width / 62)))
    face, small = font(scale * 2), font(round(scale * 1.65))
    w = int(max(face.getlength(caption), small.getlength(stamp_time))) + 20
    tile = Image.new("RGBA", (w, scale * (6 if stamp_time else 3)))
    ink = (255, 255, 255, 43) if light else (49, 68, 88, 36)
    draw = ImageDraw.Draw(tile)
    draw.text((w // 2, scale * 1.5), caption, font=face, fill=ink, anchor="mm")
    if stamp_time:
        draw.text((w // 2, scale * 4), stamp_time, font=small, fill=ink, anchor="mm")
    tile = tile.rotate(24, resample=Image.Resampling.BICUBIC, expand=True)
    tile.thumbnail((min(width, tile.width // 2), min(height, tile.height // 2)))
    layer = Image.new("RGBA", size)
    dx, dy = max(tile.width + scale * 3, width // 3), max(tile.height + scale * 3, width // 5)
    x0, y0 = (width - tile.width) // 2, (height - tile.height) // 2
    for row in range(-height // dy, height // dy + 1):
        for col in range(-width // dx - 1, width // dx + 1):
            layer.paste(tile, (x0 + col * dx + (row % 2) * dx // 2, y0 + row * dy))
    return layer


def watermark(image, label, *, cad=False):
    image = image.convert("RGB")
    image.thumbnail((4100, 4100) if cad else (2200, 3200))
    light = image.resize((1, 1)).convert("L").getpixel((0, 0)) < 128
    overlay = watermark_layer(image.size, label, light)
    image.paste(overlay, mask=overlay.getchannel("A"))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=94 if cad else 85)
    return buf.getvalue()


_OFFICE_CACHE_BYTES = 256 * 1024 * 1024
_conversion_lock = threading.Lock()


def office_pdf(store, did, revision, filename):
    """Reuse only encrypted layout. Access checks and stamping still run on every page."""
    from cryptography.exceptions import InvalidTag

    suffix = Path(filename).suffix.lower()
    if suffix not in OFFICE:
        raise ValueError("不支持的办公文档格式")
    with store.connect() as c:
        row = c.execute(
            "SELECT blob,sha256 FROM revisions WHERE document_id=? AND revision=?", (did, revision)
        ).fetchone()
    if not row:
        raise ValueError("版本不存在")
    aad = f"{store.realm}:office-pdf-v1:{did}:{revision}:{suffix}:{row['sha256']}"
    folder = store.root / "preview-cache"
    target = folder / (hashlib.sha256(aad.encode()).hexdigest() + ".aesgcm")

    def cached():
        try:
            return store.open(target.read_bytes(), aad)
        except (OSError, ValueError, InvalidTag):
            return None

    if pdf := cached():
        return pdf
    # Avoid concurrent LibreOffice launches on a cache miss, including an upload
    # being prepared at the same time as the first interactive preview.
    with _conversion_lock:
        if pdf := cached():
            return pdf
        with tempfile.TemporaryDirectory(prefix="safety-office-view-") as tmp:
            source = Path(tmp) / ("document" + suffix)
            source.write_bytes(store.open(
                (store.blobs / row["blob"]).read_bytes(), f"{store.realm}:{did}:{revision}"
            ))
            pdf = convert_office(source, source.parent).read_bytes()
        if not pdf.startswith(b"%PDF-"):
            raise ValueError("文档转换结果无效")
        _save_layout(store, folder, target, aad, pdf)
        return pdf


def _save_layout(store, folder, target, aad, payload):
    if len(payload) + 28 <= _OFFICE_CACHE_BYTES:
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                sealed = Path(tmp) / "sealed"
                sealed.write_bytes(store.seal(payload, aad))
                sealed.replace(target)
            total = 0
            for file in sorted(folder.glob("*.aesgcm"), key=lambda f: f.stat().st_mtime_ns, reverse=True):
                total += file.stat().st_size
                if total > _OFFICE_CACHE_BYTES:
                    file.unlink(missing_ok=True)
        except OSError:
            pass  # A read-only or full cache must not block the current preview.


_cad_lock = threading.Lock()


def cad_page(store, did, revision, source, page):
    """Reuse the unmarked raster only within this domain and file revision."""
    if page != 1:
        return preview(source, page)
    from cryptography.exceptions import InvalidTag
    aad = f"{store.realm}:cad-raster-v1:{did}:{revision}"
    folder = store.root / "preview-cache"
    target = folder / (hashlib.sha256(aad.encode()).hexdigest() + ".aesgcm")
    with _cad_lock:
        try:
            payload = store.open(target.read_bytes(), aad)
            with Image.open(io.BytesIO(payload[2:])) as image:
                return image.copy(), int.from_bytes(payload[:2], "big")
        except (OSError, ValueError, InvalidTag):
            pass
        image, count = preview(source, page)
        buf = io.BytesIO()
        buf.write(count.to_bytes(2, "big"))
        image.save(buf, "PNG")
        _save_layout(store, folder, target, aad, buf.getvalue())
        return image, count



def pdf_page(source, page):
    import pypdfium2
    from .assets import PDF_LOCK

    if not 1 <= page <= 10000:
        raise ValueError("页码无效")
    with PDF_LOCK, pypdfium2.PdfDocument(source) as pdf:
        count = len(pdf)
        if page > count:
            raise ValueError("页码超出范围")
        p = pdf[page - 1]
        try:
            bitmap = p.render(scale=min(2, 2200 / max(p.get_size())))
            try:
                return bitmap.to_pil().copy(), count
            finally:
                bitmap.close()
        finally:
            p.close()


def preview(source, page=1):
    """Never return original bytes from this function, including PDF/Office/video."""
    page = int(page)
    if not 1 <= page <= 10000:
        raise ValueError("页码无效")
    ext = source.suffix.lower()
    if ext in IMAGES:
        with Image.open(source) as im:
            count = getattr(im, "n_frames", 1)
            if page > count:
                raise ValueError("页码超出范围")
            im.seek(page - 1)
            return im.copy(), count
    with tempfile.TemporaryDirectory(prefix="safety-preview-") as tmp:
        folder = Path(tmp)
        if ext in VIDEO:
            info = video_info(source)
            count = max(1, math.ceil(float(info["format"]["duration"])))
            if page > count:
                raise ValueError("时间超出视频范围")
            frame = folder / "view.png"
            run(
                [
                    program("ffmpeg"),
                    "-nostdin",
                    "-v",
                    "error",
                    "-ss",
                    str(page - 1),
                    "-i",
                    str(source),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=1600:-2",
                    str(frame),
                ],
                60,
            )
            with Image.open(frame) as im:
                return im.copy(), count
        if ext in {".dwg", ".dxf"}:
            converted = cad_source(source, folder)
            if ext == ".dwg" and converted.stat().st_size >= _LARGE_CAD:
                if page != 1:
                    raise ValueError("大型 DWG 仅提供单页简化总览")
                from .enterprise_cad import overview
                return overview(converted, font)
            import ezdxf
            from ezdxf.addons.drawing import RenderContext, Frontend, layout, config
            from ezdxf.addons.drawing.svg import SVGBackend
            cairosvg = _cairo_renderer()

            drawing = ezdxf.readfile(converted)
            backend = SVGBackend()
            missing = set()

            class CadPreviewFrontend(Frontend):
                def draw_entity(self, entity, properties):
                    # LibreDWG may retain INSERTs whose external block definition is absent.
                    if entity.dxftype() == "INSERT" and entity.block() is None:
                        missing.add(entity.dxf.name)
                        return
                    try:
                        super().draw_entity(entity, properties)
                    except ValueError as exc:
                        if "knot values required" not in str(exc):
                            raise
                        missing.add("异常样条 " + entity.dxftype())

            CadPreviewFrontend(
                RenderContext(drawing),
                backend,
                config.Configuration(background_policy=config.BackgroundPolicy.WHITE),
            ).draw_layout(drawing.modelspace())
            svg = backend.get_string(layout.Page(0, 0, layout.Units.mm))
            from defusedxml import ElementTree as SafeET
            import xml.etree.ElementTree as ET  # Serialization of our generated SVG only.

            root = SafeET.fromstring(svg)
            view = [float(v) for v in root.attrib["viewBox"].split()]
            horizontal = view[2] >= view[3]
            ratio = max(view[2], view[3]) / max(1, min(view[2], view[3]))
            tiles = min(24, math.ceil(ratio / 1.4)) if ratio > 2 else 0
            count = 1 + tiles
            if page > count:
                raise ValueError("区域编号超出范围")
            if page > 1:
                x, y, w, h = view
                index = page - 2
                if horizontal:
                    w = w / tiles
                    x = x + index * w
                else:
                    h = h / tiles
                    y = y + index * h
                root.set("viewBox", f"{x} {y} {w} {h}")
                root.set("width", str(w))
                root.set("height", str(h))
                svg = ET.tostring(root, encoding="unicode")
            with Image.open(
                io.BytesIO(cairosvg.svg2png(bytestring=svg.encode(), **(
                    {"output_width": 2400} if horizontal else {"output_height": 2400}
                )))
            ) as im:
                from PIL import ImageChops

                rgb = im.convert("RGB")
                bounds = ImageChops.difference(
                    rgb, Image.new("RGB", rgb.size, "white")
                ).getbbox()
                if bounds:
                    rgb = rgb.crop(
                        (
                            max(0, bounds[0] - 20),
                            max(0, bounds[1] - 20),
                            min(rgb.width, bounds[2] + 20),
                            min(rgb.height, bounds[3] + 20),
                        )
                    )
                if not bounds:
                    raise ValueError("未能渲染有效图元，请核对外部参照或上传原图导出的 PDF")
                if missing:
                    note = f"局部预览 · 缺少 {len(missing)} 类图元（含 {sorted(missing)[0][:24]}），请核对原图"
                    canvas = Image.new("RGB", (max(rgb.width, 1000), rgb.height + 48), "#fff0cc")
                    canvas.paste(rgb, (0, 48))
                    ImageDraw.Draw(canvas).text((12, 8), note, fill="#733500", font=font(22))
                    rgb = canvas
                return rgb, count
        if ext in OFFICE:
            source = convert_office(source, folder)
        if source.suffix.lower() == ".pdf":
            return pdf_page(source, page)
        if ext in {".txt", ".md", ".json", ".csv"}:
            text = source.read_text(errors="replace")
            lines = text.splitlines()
            count = max(1, (len(lines) + 39) // 40)
            if page > count:
                raise ValueError("页码超出范围")
            image = Image.new("RGB", (1600, 2100), "white")
            draw = ImageDraw.Draw(image)
            face = font(24)
            for i, line in enumerate(lines[(page - 1) * 40 : page * 40]):
                draw.text((50, 60 + i * 45), line[:80], font=face, fill="#172433")
            return image, count
    raise ValueError("此格式尚无本地预览适配器")


def capabilities():
    # The HTTP status endpoint should not load inference models.
    try:
        _cairo_renderer()
        cad = find_spec("ezdxf") is not None
    except ValueError:
        cad = False
    modules = office_modules(office())
    models = Path(os.environ.get("ENTERPRISE_MODELS_DIR",
                                Path(__file__).resolve().parent.parent / ".enterprise/models"))
    speech = Path(os.environ.get("ENTERPRISE_ASR_MODEL", models / "whisper-small"))
    recognition = Path(os.environ.get("SAFETY_OCR_MODELS_DIR", models / "rapidocr"))
    return {
        "office": all(modules.values()),
        **{"office_" + name: ready for name, ready in modules.items()},
        "cad_dwg": bool(cad and program("dwg2dxf")),
        "video": bool(program("ffmpeg") and program("ffprobe")),
        "asr": find_spec("faster_whisper") is not None and all(
            (speech / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")
        ),
        "ocr": find_spec("rapidocr") is not None and all(
            (recognition / name).is_file() for name in (
                "PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx",
                "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            )
        ),
        "pdf": all(find_spec(name) is not None for name in ("pypdf", "pypdfium2")),
        "images": all(name in Image.registered_extensions() for name in IMAGES),
        "cad_dxf": cad,
    }


def video_clip(source, offset, label, seconds=120):
    """Watermarked playable segment; no source MP4 is sent for preview-only access."""
    offset = float(offset)
    if seconds not in (15, 120):
        raise ValueError("视频片段只支持 15 或 120 秒")
    info = video_info(source)
    duration = float(info["format"]["duration"])
    if not 0 <= offset < duration:
        raise ValueError("视频时间无效")
    with tempfile.TemporaryDirectory(prefix="safety-video-view-") as tmp:
        folder = Path(tmp)
        target = folder / "preview.mp4"
        # A slight shadow keeps the same translucent stamp visible on light footage.
        mark = folder / "overlay.png"
        layer = watermark_layer((1280, 2560), label, light=True)
        shadow = Image.new("RGBA", layer.size)
        shadow.putalpha(layer.getchannel("A"))
        shadow.alpha_composite(layer, (0, 2))
        shadow.save(mark)
        run(
            [
                program("ffmpeg"),
                "-nostdin",
                "-v",
                "error",
                "-ss",
                str(offset),
                "-i",
                str(source),
                "-i",
                str(mark),
                "-t",
                str(seconds),
                "-filter_complex",
                "[0:v]scale=1280:-2[frame];[frame][1:v]overlay=0:(H-h)/2+12*sin(t/9)",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(target),
            ],
            180,
        )
        return target.read_bytes()
