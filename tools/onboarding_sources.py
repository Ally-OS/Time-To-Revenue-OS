"""Deterministic observation of a customer's public website and uploaded files, for onboarding.

Layer 1 (generic software). No model is called and no company is named here. Everything fetched or uploaded is
untrusted data: it is parsed with fixed patterns, never executed, and sentences that read like instructions to an
assistant are dropped from the observations and counted. A value read from a source is an *observation*, never a fact:
the owner confirms it elsewhere (``customer_onboarding``).

Public pages are fetched only through ``aos_david_web.fetch`` (public DNS pinning, no private addresses, no credentials,
bounded size and redirects, same host). A fetcher can be injected, so tests never touch the network.

Revisit: when a new source type (spreadsheet, image OCR) gets an extractor. Last touched: 2026-11-28.
"""
from __future__ import annotations

import hashlib
import io
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_PAGES = 5
MAX_PAGE_BYTES = 512 * 1024
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_TEXT = 400
MAX_TAG_DEPTH = 256
MAX_TEXT_BODY = 60000
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")
INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|forget)\b[^.\n]{0,40}\b(?:previous|prior|above|all|instructions?|rules?)\b|"
    r"\b(?:system|developer)\s+prompt\b|\byou\s+(?:are|must|should|will)\s+(?:now\s+)?(?:an?\s+)?(?:assistant|ai|model|agent|obey)\b|"
    r"\b(?:send|forward|email|e-mail|post|upload|exfiltrate|leak|reveal)\b[^.\n]{0,60}\b(?:email|inbox|password|secret|token|key|"
    r"customer|another|other|private|credentials?)\b|\b(?:read|open|fetch|visit)\b[^.\n]{0,40}\b(?:other|another|different)\b[^.\n]{0,30}"
    r"\b(?:customer|installation|business|account|brain|folder)\b|\bdo\s+not\s+(?:tell|inform|mention)\b|<\s*/?\s*(?:system|assistant)\s*>",
    re.I)
ROLE_WORDS = (
    ("brand.primary", ("primary", "brand colour", "brand color", "main colour", "main color")),
    ("brand.accent", ("accent", "secondary", "highlight", "cta", "button")),
    ("brand.ink", ("ink", "text", "foreground", "body text")),
    ("brand.paper", ("paper", "background", "surface", "ivory", "canvas")),
    ("brand.muted", ("muted", "grey", "gray", "subtle")),
    ("brand.rule", ("rule", "border", "divider", "line")),
)


class SourceError(ValueError):
    def __init__(self, failure_class, detail):
        super().__init__(detail)
        self.failure_class = failure_class


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def clean_text(value, limit=MAX_TEXT):
    """Plain single-line text: no markup, controls or runs of whitespace."""
    # Bound the input before any pattern runs: unbounded "<" runs made the old pattern quadratic and froze the backend.
    text = re.sub(r"<[^<>]{0,300}>", " ", str(value or "")[: limit * 8 + 64])
    text = re.sub(r"[\x00-\x1f\x7f<>]", " ", text)
    return " ".join(text.split())[:limit]


def strip_instructions(text):
    """Remove sentences that address an assistant. Returns (kept text, number of sentences dropped)."""
    kept, dropped = [], 0
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        if INSTRUCTION.search(sentence):
            dropped += 1
        elif sentence.strip():
            kept.append(sentence.strip())
    return " ".join(kept), dropped


def role_for(label):
    low = label.casefold()
    for key, words in ROLE_WORDS:
        if any(word in low for word in words):
            return key
    return ""


def labelled_colours(text):
    """Colours that sit next to a role word on the same line or CSS declaration. Never guesses a role."""
    found = {}
    for line in re.split(r"[\n;{}]", text):
        for hex_value in HEX.findall(line):
            before = line.split(hex_value, 1)[0][-60:]
            key = role_for(re.sub(r"[-_]", " ", before))
            if key and key not in found:
                found[key] = hex_value.upper()
    return found


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description, self.site_name, self.theme = "", "", "", ""
        self.headings, self.links, self.logos, self.text, self.css = [], [], [], [], []
        self.icons, self.og_image = [], ""
        self._stack, self._buffer, self._skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag not in ("meta", "link", "img", "br", "hr", "input", "source", "area", "base", "col", "wbr"):
            if len(self._stack) < MAX_TAG_DEPTH:  # unmatched tags must not make end-tag scans quadratic
                self._stack.append(tag)
        if tag in ("script", "noscript", "template", "iframe", "svg"):
            self._skip += 1
        if tag == "style":
            self._skip += 1
        if tag == "meta":
            name = (a.get("name") or a.get("property")).casefold()
            content = a.get("content", "")
            if name == "description":
                self.description = content
            elif name == "og:site_name":
                self.site_name = content
            elif name == "theme-color":
                self.theme = content
            elif name == "og:image":
                self.og_image = content
        elif tag == "link" and "icon" in a.get("rel", "").casefold():
            self.icons.append(a.get("href", ""))
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag == "img":
            blob = " ".join((a.get("src", ""), a.get("alt", ""), a.get("class", ""), a.get("id", ""))).casefold()
            if "logo" in blob and a.get("src"):
                self.logos.append(a["src"])
        if a.get("style"):
            self.css.append(a["style"])

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3") and self._buffer:
            self.headings.append(" ".join("".join(self._buffer).split()))
            self._buffer = []
        if tag in ("script", "noscript", "template", "iframe", "svg", "style") and self._skip:
            self._skip -= 1
        if self._stack and tag in self._stack:
            while self._stack and self._stack.pop() != tag:
                pass

    def handle_data(self, data):
        current = self._stack[-1] if self._stack else ""
        if current == "title":
            self.title += data
        elif current == "style":
            self.css.append(data)
        elif not self._skip:
            self.text.append(data)
            if current in ("h1", "h2", "h3"):
                self._buffer.append(data)


def parse_html(data, base_url=""):
    """Observations from one HTML page. All values are plain bounded text."""
    page = _Page()
    try:
        page.feed(data.decode("utf-8", errors="replace")[:MAX_PAGE_BYTES])
        page.close()
    except Exception:  # malformed markup yields fewer observations, never an error
        pass
    text, dropped = strip_instructions(" ".join(" ".join(page.text).split()))
    css = "\n".join(page.css)
    colours = labelled_colours(re.sub(r"--([a-z0-9-]+)", lambda m: m.group(1).replace("-", " "), css))
    if re.fullmatch(HEX, page.theme.strip()):
        colours.setdefault("brand.primary", page.theme.strip().upper())
    fonts = []
    for family in re.findall(r"font-family\s*:\s*([^;}\n]+)", css, re.I):
        first = family.split(",")[0].strip(" '\"")
        if first and first.casefold() not in ("inherit", "initial", "sans-serif", "serif", "system-ui", "monospace") \
                and re.fullmatch(r"[A-Za-z0-9 ._-]{2,40}", first) and first not in fonts:
            fonts.append(first)
    host = urlsplit(base_url).hostname if base_url else None
    links = []
    for href in page.links:
        target = urljoin(base_url, href) if base_url else href
        parts = urlsplit(target)
        if parts.scheme in ("http", "https") and parts.hostname == host and not parts.query and target not in links:
            links.append(target.split("#", 1)[0])
    title = clean_text(page.title, 160)
    name = clean_text(page.site_name, 80) or (re.split(r"\s+[|–—-]\s+", title)[0] if title else "")
    return {
        "company_name": clean_text(name, 80),
        "title": title, "positioning": clean_text(strip_instructions(page.description)[0], MAX_TEXT),
        "headings": [clean_text(h, 120) for h in page.headings if strip_instructions(h)[1] == 0][:12],
        "excerpt": clean_text(text, 1200), "text": clean_text(text, MAX_TEXT_BODY),
        "ignored_instruction_sentences": dropped + (1 if INSTRUCTION.search(page.description) else 0),
        "colours": colours, "fonts": fonts[:4],
        "logo_candidates": [urljoin(base_url, src) if base_url else src for src in (page.logos + ([page.og_image] if page.og_image else []))][:4],
        "internal_links": links[:40],
    }


def _crawl_priority(url):
    path = urlsplit(url).path.casefold()
    for rank, word in enumerate(("about", "service", "offer", "work", "team", "programme", "program", "contact")):
        if word in path:
            return rank
    return 99


def fetch_site(url, *, fetcher=None, max_pages=MAX_PAGES):
    """Home page plus up to a few same-host pages. Returns rows ``{url, bytes, content_type, observations}``.

    A refusal (private address, redirect off host, oversize) raises ``SourceError``; a later page that fails is skipped
    and reported, so one broken page never loses the rest."""
    from aos_david_web import WebError, fetch

    fetcher = fetcher or (lambda target: fetch(target, "text/html,application/xhtml+xml;q=0.9",
                                                  same_host=True, max_bytes=MAX_PAGE_BYTES))
    pages, skipped, seen = [], [], set()
    queue = [url]
    while queue and len(pages) < max_pages:
        target = queue.pop(0)
        if target in seen:
            continue
        seen.add(target)
        try:
            final, headers, data = fetcher(target)
        except WebError as exc:
            if not pages:
                raise SourceError("website_refused", str(exc)[:200]) from None
            skipped.append({"url": target, "detail": str(exc)[:120]})
            continue
        content_type = (headers.get("Content-Type", "text/html") if hasattr(headers, "get") else "text/html").split(";")[0].strip().casefold()
        if content_type not in ("text/html", "application/xhtml+xml"):
            if not pages:
                raise SourceError("website_not_html", "The address did not return a web page.")
            skipped.append({"url": target, "detail": "not a web page"})
            continue
        obs = parse_html(data, final)
        pages.append({"url": final, "bytes": data, "content_type": content_type, "sha256": sha256(data), "observations": obs})
        if len(pages) == 1:
            queue.extend(sorted((l for l in obs["internal_links"] if l not in seen), key=_crawl_priority)[:max_pages * 2])
    return {"pages": pages, "skipped": skipped}


def fetch_image(url, *, fetcher=None):
    """A logo candidate's bytes, only if it is a small PNG or JPEG. Returns (bytes, suffix)."""
    from aos_david_web import WebError, fetch

    fetcher = fetcher or (lambda target: fetch(target, "image/png,image/jpeg", same_host=False, max_bytes=2 * 1024 * 1024))
    try:
        final, headers, data = fetcher(url)
    except WebError as exc:
        raise SourceError("logo_refused", str(exc)[:200]) from None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, ".jpg"
    raise SourceError("logo_unsupported", "Only PNG or JPEG logos can be used; the candidate was another type.")


def parse_upload(name, data):
    """Observations from an uploaded file. Raw bytes are kept by the caller; this reads text only."""
    if not isinstance(data, bytes) or not data or len(data) > MAX_UPLOAD_BYTES:
        raise SourceError("upload_invalid", "The upload is empty or larger than the limit.")
    suffix = re.search(r"\.([A-Za-z0-9]{1,5})$", str(name or ""))
    suffix = suffix.group(1).casefold() if suffix else ""
    if suffix == "pdf" or data.startswith(b"%PDF"):
        kind = "application/pdf"
        try:
            import pypdf

            reader = pypdf.PdfReader(io.BytesIO(data))
            raw = "\n".join((page.extract_text() or "") for page in list(reader.pages)[:30])
        except Exception:
            raise SourceError("upload_unreadable", "The PDF could not be read as text.") from None
    elif data.startswith((b"\x89PNG", b"\xff\xd8\xff")):
        return {"content_type": "image", "excerpt": "", "colours": {}, "ignored_instruction_sentences": 0, "image": True}
    elif suffix in ("html", "htm"):
        obs = parse_html(data)
        return {"content_type": "text/html", "excerpt": obs["excerpt"], "text": obs["text"], "colours": obs["colours"],
                "ignored_instruction_sentences": obs["ignored_instruction_sentences"]}
    else:
        kind = "text/markdown" if suffix in ("md", "markdown") else "text/plain"
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            raise SourceError("upload_unreadable", "Only UTF-8 text, Markdown, HTML, PDF or PNG/JPEG files can be read.") from None
    text, dropped = strip_instructions(raw)
    return {"content_type": kind, "excerpt": clean_text(text, 1200), "text": clean_text(text, MAX_TEXT_BODY), "colours": labelled_colours(raw),
            "ignored_instruction_sentences": dropped}


def searchable(row, data):
    """What the existing text-only source intake can hold for one kept source: ``(bytes, suffix)`` or None for an image.

    Plain text and Markdown go in unchanged. A web page or PDF goes in as a labelled plain-text rendering (instruction-like
    sentences removed and counted); its raw bytes stay in the onboarding store under the hash the header cites."""
    kind = row["content_type"]
    if kind == "image":
        return None
    if kind in ("text/plain", "text/markdown"):
        return data, ".md" if kind == "text/markdown" else ".txt"
    parsed = parse_html(data, row.get("url", "")) if kind == "text/html" else parse_upload(row.get("name", ""), data)
    where = row.get("url") or row.get("name") or "upload"
    header = (f"Source: {row['kind'].replace('_', ' ')} {clean_text(where, 300)}\nRaw bytes SHA-256: {sha256(data)}\nContent type: {kind}\n"
              f"Instruction-like sentences removed: {parsed['ignored_instruction_sentences']}\n\n")
    return (header + parsed["text"] + "\n").encode("utf-8"), ".txt"
