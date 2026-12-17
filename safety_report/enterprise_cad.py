"""Bounded 2D overview of large LibreDWG ASCII exports, without a full SVG scene."""
import math
import mmap
import re
import time
from PIL import Image, ImageDraw

# dwg2dxf writes fixed-width group codes. Only its generated file is accepted.
KINDS = {b"LINE", b"LWPOLYLINE", b"ARC", b"CIRCLE", b"INSERT", b"TEXT", b"MTEXT", b"SPLINE"}


def groups(data, newline):
    fields = data.split(newline)
    pairs = list(zip(fields[::2], fields[1::2]))
    return {k.strip(): v for k, v in pairs}, pairs


def overview(path, font):
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        return render(data, font)


def render(data, font):
    header = data[:65536]
    newline = b"\r\n" if b"\r\n" in header else b"\n"
    mark = newline + b"  0" + newline

    def extent(key):
        match = re.search(key + rb"\r?\n 10\r?\n([^\r\n]+)\r?\n 20\r?\n([^\r\n]+)", header)
        if not match:
            raise ValueError("缺少 CAD 图纸范围，请上传原图导出的 PDF")
        return complex(float(match[1]), float(match[2]))

    lo, hi = extent(rb"\$EXTMIN"), extent(rb"\$EXTMAX")
    span = hi - lo
    if not (0 < span.real < 1e16 and 0 < span.imag < 1e16):
        raise ValueError("CAD 图幅异常，请上传原图导出的 PDF")
    scale = 4000 / max(span.real, span.imag)
    width = max(1024, round(span.real * scale) + 40)
    height = round(span.imag * scale) + 100
    image = Image.new("RGB", (width, height), "white")
    pen = ImageDraw.Draw(image)
    blocks = {}
    start = data.find(newline.join((b"", b"  2", b"BLOCKS", b"")))
    model = data.find(newline.join((b"", b"  2", b"ENTITIES", b"")))
    if model < 0:
        raise ValueError("缺少 CAD 实体区")
    # Index block byte ranges, without keeping a million DXF entities in RAM.
    if 0 <= start < model:
        cursor = start
        while True:
            a = data.find(mark + b"BLOCK" + newline, cursor, model)
            if a < 0:
                break
            a += len(mark) + 5 + len(newline)
            b = data.find(mark, a, model)
            end = data.find(mark + b"ENDBLK" + newline, a, model)
            if b < 0 or end < 0:
                break
            g, _ = groups(data[a:b], newline)
            if b"2" in g:
                blocks[g[b"2"]] = (b, end, complex(float(g.get(b"10", 0)), float(g.get(b"20", 0))))
            cursor = end + len(mark)
    deadline = time.monotonic() + 95
    remaining = 3_000_000
    drawn = 0
    text_font = font(15)

    def paint(begin, end, origin, vx, vy, stack):
        nonlocal remaining, drawn
        pos = data.find(mark, begin, end)
        while pos >= 0 and remaining > 0:
            remaining -= 1
            if remaining % 2048 == 0 and time.monotonic() > deadline:
                remaining = 0
                return
            a = pos + len(mark)
            b = data.find(newline, a, min(a+64, end))
            pos = data.find(mark, a, end)
            limit = end if pos < 0 else pos
            if b < 0 or limit - a > 2_000_000:
                continue
            kind = data[a:b]
            if kind == b"ENDSEC":
                return
            if kind not in KINDS:
                continue
            g, pairs = groups(data[b+len(newline):limit], newline)
            if g.get(b"67", b"").strip() == b"1" or g.get(b"60", b"").strip() == b"1":
                continue
            try:
                xy = origin + vx * float(g[b"10"]) + vy * float(g[b"20"])
                if kind == b"INSERT":
                    key = g[b"2"]
                    if key not in blocks or key in stack or len(stack) >= 24:
                        continue
                    left, right, base = blocks[key]
                    angle = math.radians(float(g.get(b"50", 0)))
                    c, s = math.cos(angle), math.sin(angle)
                    x = (vx*c + vy*s) * float(g.get(b"41", 1))
                    y = (vy*c - vx*s) * float(g.get(b"42", 1))
                    paint(left, right, xy-x*base.real-y*base.imag, x, y, stack+(key,))
                    continue
                if kind in (b"TEXT", b"MTEXT"):
                    if float(g.get(b"40", 0))*abs(vy) >= 12 and 0 <= xy.real < width and 0 <= xy.imag < height:
                        label = g[b"1"].decode("gb18030", "replace")[:80]
                        pen.text((xy.real, xy.imag-14), label, font=text_font, fill="#123c80")
                    continue
                if kind == b"LINE":
                    points = [xy, origin + vx*float(g[b"11"]) + vy*float(g[b"21"])]
                elif kind in (b"CIRCLE", b"ARC"):
                    radius = float(g[b"40"])
                    angle = float(g.get(b"50", 0))
                    sweep = (float(g.get(b"51", 360))-angle) % 360 or 360
                    steps = min(64, max(4, int(radius*abs(vx)*sweep/180)))
                    angles = (math.radians(angle + sweep*i/steps) for i in range(steps+1))
                    points = [xy + radius*(vx*math.cos(t)+vy*math.sin(t)) for t in angles]
                else:
                    xs = [float(v) for k,v in pairs if k.strip()==b"10"]
                    ys = [float(v) for k,v in pairs if k.strip()==b"20"]
                    points = [origin + vx*x + vy*y for x,y in zip(xs,ys)]
                    if points and int(g.get(b"70", 0)) & 1:
                        points.append(points[0])
                if len(points) < 2 or any(abs(pt) > 1e6 or not math.isfinite(abs(pt)) for pt in points):
                    continue
                color = "#1268a3" if g.get(b"62", b"").strip() in (b"4", b"5") else "#27394a"
                pen.line([(round(pt.real), round(pt.imag)) for pt in points],
                         fill=color)
                drawn += 1
            except (ValueError, KeyError, OverflowError):
                continue

    paint(model, len(data), complex(20-lo.real*scale, height-20+lo.imag*scale), scale, -1j*scale, ())
    if not drawn:
        raise ValueError("无可显示的平面图元，请提供 PDF")
    pen.rectangle((0,0,width,52), fill="#fff0cc")
    title = "大型 CAD 简化预览" if remaining else "大型 CAD 局部预览（达到渲染上限）"
    pen.text((14,8), title + " · 文字、曲线、图层和外部参照可能失真或缺失，请以原图为准", fill="#733500", font=font(21))
    return image, 1
