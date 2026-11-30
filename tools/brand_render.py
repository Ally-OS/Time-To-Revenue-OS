"""Deterministic brand renderer: a validated brief plus a brand revision become files. No model, no network.

One layout description (a "scene") is drawn two ways: rasterised with Pillow for PNG and video frames, and written
as a vector PDF with a small built-in writer (standard Helvetica, searchable text). No PDF, browser or
font-rendering dependency is added: Pillow is already a pinned dependency, the encoder is the host's ``ffmpeg``
run as a separate process under a minimal environment, and nothing is bundled or distributed here. The
dependency decisions live in agents/factory/app_forge/brand-render.dependencies.json.

Callers pass a brand revision already resolved and checked for the right scope (tools/brand_package.py). Output is
returned as bytes; this module writes no files and contacts no one.

Revisit: when a format needs a font or codec the current decisions do not cover. Last touched: 2026-11-28.
"""
from __future__ import annotations

import hashlib
import io
import re
import shutil
import subprocess
import tempfile
import zlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FORMATS = ("cover", "carousel", "pdf", "video", "article", "captions")
SLIDE, COVER, VIDEO = (1080, 1350), (1200, 627), (1080, 1920)
SYSTEM_FONTS = {False: ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
                        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                True: ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                       "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")}
SECONDS_PER_SLIDE = 4


class RenderError(RuntimeError):
    def __init__(self, failure_class, detail):
        super().__init__(detail)
        self.failure_class = failure_class


def digest(data):
    return hashlib.sha256(data).hexdigest()


# -- brief --------------------------------------------------------------------------------------------

def _text(value, low, high, name, *, encodable=True):
    if not isinstance(value, str) or not low <= len(value.strip()) <= high or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value):
        raise RenderError("brief_invalid", f"{name} must be {low}-{high} characters of plain text.")
    if encodable:
        try:
            value.encode("cp1252")
        except UnicodeEncodeError:
            raise RenderError("brief_unsupported_character", f"{name} uses a character the standard font cannot draw.") from None
    return value.strip()


def validate_brief(brief):
    """Shape and bounds only. Whether each claim is allowed is the caller's evidence check, not this module's."""
    if not isinstance(brief, dict):
        raise RenderError("brief_invalid", "The brief must be an object.")
    out = {"series": _text(brief.get("series"), 2, 40, "series"),
           "objective": _text(brief.get("objective"), 3, 200, "objective", encodable=False),
           "audience": _text(brief.get("audience"), 3, 200, "audience", encodable=False),
           "cta": _text(brief.get("cta"), 3, 200, "cta", encodable=False),
           "cover_title": _text(brief.get("cover_title"), 3, 90, "cover_title"),
           "cover_subtitle": _text(brief.get("cover_subtitle"), 3, 140, "cover_subtitle")}
    slides = brief.get("slides")
    if not isinstance(slides, list) or not 2 <= len(slides) <= 10:
        raise RenderError("brief_invalid", "A package needs 2 to 10 slides.")
    out["slides"] = []
    for number, slide in enumerate(slides, 1):
        if not isinstance(slide, dict) or set(slide) - {"title", "body", "evidence_ref", "diagram"}:
            raise RenderError("brief_invalid", f"slide {number} has unknown fields.")
        row = {"title": _text(slide.get("title"), 1, 130, f"slide {number} title"),
               "body": _text(slide.get("body") or "", 0, 260, f"slide {number} body"),
               "evidence_ref": _text(slide.get("evidence_ref"), 3, 280, f"slide {number} evidence_ref", encodable=False)}
        diagram = slide.get("diagram")
        if diagram:
            if not isinstance(diagram, list) or not 2 <= len(diagram) <= 4:
                raise RenderError("brief_invalid", f"slide {number} diagram needs 2 to 4 labels.")
            row["diagram"] = [_text(label, 1, 24, f"slide {number} diagram label") for label in diagram]
        out["slides"].append(row)
    out["article"] = _text(brief.get("article") or "", 0, 12000, "article", encodable=False) if brief.get("article") else ""
    out["captions"] = _text(brief.get("captions") or "", 0, 3000, "captions", encodable=False) if brief.get("captions") else ""
    return out


# -- fonts --------------------------------------------------------------------------------------------

class Fonts:
    """Brand fonts when the revision supplies cleared ones, otherwise the host's metric-stable fallback."""

    def __init__(self, brand_fonts=None):
        self.brand = brand_fonts or {}
        self._cache = {}
        self.fallback_used = False

    def get(self, size, bold, *, brand=True):
        key = (size, bold, brand)
        if key not in self._cache:
            data = self.brand.get("heading" if bold else "body") if brand else None
            font = None
            if data:
                try:
                    font = ImageFont.truetype(io.BytesIO(data), size)
                except OSError:
                    font = None
            if font is None:
                self.fallback_used = True
                for path in SYSTEM_FONTS[bold]:
                    if Path(path).is_file():
                        font = ImageFont.truetype(path, size)
                        break
            if font is None:
                raise RenderError("font_unavailable", "No usable font is installed on this host.")
            self._cache[key] = font
        return self._cache[key]


def _wrap(font, text, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if font.getlength(trial) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    return [*lines, line] if line else lines


def _fit(fonts, text, bold, width, height, start, floor, leading, *, brand):
    size = start
    while size >= floor:
        font = fonts.get(size, bold, brand=brand)
        lines = _wrap(font, text, width)
        if all(font.getlength(line) <= width for line in lines) and len(lines) * size * leading <= height:
            return size, lines
        size -= 2
    raise RenderError("text_overflow", f"Text does not fit its box: {text[:40]!r}")


# -- scene: one layout, two outputs -------------------------------------------------------------------

def _scene(kind, size, brand, status, page, count, title, body, diagram, fonts, *, brand_fonts):
    """Return drawing operations in pixels. ``brand_fonts`` selects brand metrics (raster) or the PDF-safe fallback."""
    p = brand["palette"]
    w, h = size
    dark = kind in ("slide", "video") and page in (1, count)
    bg, fg = (p["olive"], p["paper"]) if dark else (p["paper"], p["ink"])
    muted = p["paper"] if dark else p["muted"]
    pad = 90 if w >= 1000 else 60
    top, tsize, bsize, bottom = {"cover": (140, 80, 29, 55), "video": (440, 100, 49, 310), "slide": (220, 91, 42, 92)}[kind]
    ops = [("rect", 0, 0, w, h, bg)]
    mast_y = 220 if kind == "video" else 72
    ops.append(("text", pad, mast_y, brand["name"].upper(), 25, True, fg))
    if status != "approved":
        ops.append(("text", w - pad - round(fonts.get(20, True, brand=brand_fonts).getlength("REVIEW DRAFT")), mast_y + 2, "REVIEW DRAFT", 20, True, muted))
    width = w - 2 * pad
    ops += [("rect", pad, top + 8, 34, 4, p["gold"]),
            ("text", pad + 47, top - 2, (brand_series(brand, kind, page)), 24, False, muted)]
    y = top + 70
    room = (h - bottom - 60 - y - 110) if kind == "cover" else (h - bottom - 200 - y) * (.5 if body else 1)
    tsz, tlines = _fit(fonts, title, True, width, room, tsize, 44, 1.08, brand=brand_fonts)
    for line in tlines:
        ops.append(("text", pad, y, line, tsz, True, fg))
        y += round(tsz * 1.08)
    y += 30
    if body:
        floor_y = h - bottom - (260 if diagram else 70)
        bsz, blines = _fit(fonts, body, False, width, max(60, floor_y - y), bsize, 22, 1.3, brand=brand_fonts)
        for line in blines:
            ops.append(("text", pad, y, line, bsz, False, muted))
            y += round(bsz * 1.3)
    if diagram:
        gap, cell = 16, (width - 16 * (len(diagram) - 1)) // len(diagram)
        for index, label in enumerate(diagram):
            x = pad + index * (cell + gap)
            ops += [("rect", x, h - 400, cell, 4, p["gold"]), ("text", x, h - 372, f"{index + 1:02d}", 20, False, muted)]
            for n, line in enumerate(_wrap(fonts.get(27, False, brand=brand_fonts), label, cell)):
                ops.append(("text", x, h - 336 + n * 34, line, 27, False, fg))
    ops.append(("rect", pad, h - bottom - 48, width, 2, p["gold"]))
    ops.append(("text", pad, h - bottom - 28, brand["public_domain"], 24, False, fg))
    if kind != "cover":
        label = f"{page:02d} / {count:02d}"
        ops.append(("text", w - pad - round(fonts.get(24, False, brand=brand_fonts).getlength(label)), h - bottom - 28, label, 24, False, fg))
    return ops


def brand_series(brand, kind, page):
    return f"{brand.get('_series', '').upper()} · {page:02d}" if kind != "cover" else brand.get("_series", "").upper()


def _hex(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _raster(ops, size, fonts, logo):
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for op in ops:
        if op[0] == "rect":
            _, x, y, w, h, color = op
            draw.rectangle([x, y, x + w - 1, y + h - 1], fill=_hex(color))
        else:
            _, x, y, text, px, bold, color = op
            draw.text((x, y), text, font=fonts.get(px, bold, brand=True), fill=_hex(color))
    if logo is not None:
        image.paste(logo, (90, 56), logo if logo.mode == "RGBA" else None)
    output = io.BytesIO()
    image.save(output, "PNG", optimize=False, compress_level=6)
    return output.getvalue()


# -- PDF ----------------------------------------------------------------------------------------------

def _pdf_text(value):
    return value.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _pdf(pages, size, title):
    """Minimal deterministic PDF 1.4: filled rectangles and Helvetica text per page. No dates, ids or metadata drift."""
    scale = .75
    w, h = size
    objects = []

    def add(body):
        objects.append(body)
        return len(objects)

    regular = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    page_ids, pages_id = [], len(objects) + 1 + 2 * len(pages)
    for ops in pages:
        out = []
        for op in ops:
            r, g, b = (c / 255 for c in _hex(op[-1]))
            if op[0] == "rect":
                _, x, y, rw, rh, _ = op
                out.append(f"{r:.4f} {g:.4f} {b:.4f} rg {x * scale:.2f} {(h - y - rh) * scale:.2f} {rw * scale:.2f} {rh * scale:.2f} re f")
            else:
                _, x, y, text, px, is_bold, _ = op
                baseline = (h - y - px * .92) * scale
                out.append(f"BT {r:.4f} {g:.4f} {b:.4f} rg /{'F2' if is_bold else 'F1'} {px * scale:.2f} Tf {x * scale:.2f} {baseline:.2f} Td (" + _pdf_text(text).decode("latin-1") + ") Tj ET")
        stream = zlib.compress("\n".join(out).encode("latin-1"), 6)
        content = add(b"<< /Filter /FlateDecode /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page_ids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> /Contents %d 0 R >>"
                            % (pages_id, w * scale, h * scale, regular, bold, content)))
    assert len(objects) + 1 == pages_id
    add(b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in page_ids) + b"] /Count %d >>" % len(page_ids))
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    info = add(b"<< /Title (" + _pdf_text(title) + b") /Producer (TTROS brand renderer) >>")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R /ID [<%s> <%s>] >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1, catalog, info, hashlib.md5(title.encode()).hexdigest().encode(), hashlib.md5(title.encode()).hexdigest().encode(), xref)
    return bytes(out)


# -- video --------------------------------------------------------------------------------------------

def _encoder():
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    listing = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20, env={"PATH": "/usr/bin:/bin"}).stdout
    if " libx264 " in listing:
        return exe, "libx264", "mp4", ["-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    if " libvpx-vp9 " in listing:
        return exe, "libvpx-vp9", "webm", ["-pix_fmt", "yuv420p", "-b:v", "1M"]
    return None


def _video(frames):
    found = _encoder()
    if not found:
        raise RenderError("video_encoder_unavailable", "No supported video encoder is installed.")
    exe, codec, ext, extra = found
    with tempfile.TemporaryDirectory(prefix="brand-video-") as temp:
        temp = Path(temp)
        for number, data in enumerate(frames, 1):
            (temp / f"f{number}.png").write_bytes(data)
        lines = "".join(f"file 'f{n}.png'\nduration {SECONDS_PER_SLIDE}\n" for n in range(1, len(frames) + 1)) + f"file 'f{len(frames)}.png'\n"
        (temp / "list.txt").write_text(lines)
        target = temp / f"out.{ext}"
        command = [exe, "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", "list.txt",
                   "-t", str(len(frames) * SECONDS_PER_SLIDE), "-r", "25", "-c:v", codec, "-threads", "1",
                   "-fflags", "+bitexact", "-flags:v", "+bitexact", "-map_metadata", "-1", *extra, target.name]
        try:
            subprocess.run(command, cwd=temp, check=True, capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin"})
        except (subprocess.SubprocessError, OSError) as exc:
            raise RenderError("video_render_failed", f"The encoder failed: {str(getattr(exc, 'stderr', exc))[:200]}") from None
        data = target.read_bytes()
    return data, ext, codec


# -- package ------------------------------------------------------------------------------------------

def render_package(brand, brand_sha, status, brief, formats, *, font_bytes=None, logo_bytes=None):
    """Render the requested formats. Returns {'files': {name: bytes}, 'meta': {...}}; never writes or sends."""
    unknown = set(formats) - set(FORMATS)
    if unknown or not formats:
        raise RenderError("format_unsupported", "Unsupported format: " + ", ".join(sorted(map(str, unknown)))[:100])
    brief = validate_brief(brief)
    brand = {**brand, "_series": brief["series"]}
    fonts, pdf_fonts = Fonts(font_bytes), Fonts(None)
    logo = None
    if logo_bytes:
        with Image.open(io.BytesIO(logo_bytes)) as source:
            source = source.convert("RGBA")
            logo = source.resize((max(1, round(source.width * 56 / source.height)), 56))
    slides = brief["slides"]
    count = len(slides)
    files, meta = {}, {}

    def scenes(kind, size, source_fonts, brand_fonts):
        return [_scene(kind, size, brand, status, n, count, s["title"], s["body"], s.get("diagram"), source_fonts, brand_fonts=brand_fonts)
                for n, s in enumerate(slides, 1)]

    if "cover" in formats:
        ops = _scene("cover", COVER, brand, status, 1, 1, brief["cover_title"], brief["cover_subtitle"], None, fonts, brand_fonts=True)
        files["cover.png"] = _raster(ops, COVER, fonts, logo)
    if "carousel" in formats:
        for n, ops in enumerate(scenes("slide", SLIDE, fonts, True), 1):
            files[f"slide-{n:02d}.png"] = _raster(ops, SLIDE, fonts, logo)
    if "pdf" in formats:
        files["carousel.pdf"] = _pdf(scenes("slide", SLIDE, pdf_fonts, False), SLIDE, f"{brand['name']} {brief['series']}")
    if "video" in formats:
        frames = [_raster(ops, VIDEO, fonts, logo) for ops in scenes("video", VIDEO, fonts, True)]
        data, ext, codec = _video(frames)
        files[f"video.{ext}"] = data
        meta["video"] = {"codec": codec, "width": VIDEO[0], "height": VIDEO[1], "seconds": count * SECONDS_PER_SLIDE, "audio": False}
    if "article" in formats:
        if not brief["article"]:
            raise RenderError("brief_invalid", "The article format needs article text in the brief.")
        files["article.md"] = (brief["article"].rstrip() + "\n").encode("utf-8")
    if "captions" in formats:
        if not brief["captions"]:
            raise RenderError("brief_invalid", "The captions format needs caption text in the brief.")
        files["captions.md"] = (brief["captions"].rstrip() + "\n").encode("utf-8")
    if {"carousel", "pdf", "video"} & set(formats):
        files["alt-text.txt"] = "\n".join(f"Slide {n}: {s['title']} {s['body']}" for n, s in enumerate(slides, 1)).encode("utf-8") + b"\n"
    meta.update(font="brand" if font_bytes and not fonts.fallback_used else "fallback", logo=bool(logo_bytes),
                brand_status=status, formats=sorted(formats), model_calls=0)
    return {"files": files, "meta": meta, "brief": brief}
