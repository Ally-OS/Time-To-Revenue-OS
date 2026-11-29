"""TTROS Websites & Digital: evidence-first competitor SEO content strategy v1.

Deterministic strategy planning only: no search, model, connector, repository mutation,
publication or scheduled task. Reuse the existing Website Preparation / aos_jobs
execution and release hold. Input research is untrusted until human/source checked.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

VERSION = "competitive-comparisons-v1"
PAGE_TYPES = ("alternatives", "our_vs_competitor", "competitor_vs_competitor", "competitor_review", "best_for_use_case")
PRIORITY = {"alternatives": 1, "competitor_review": 2, "our_vs_competitor": 3,
            "competitor_vs_competitor": 4, "best_for_use_case": 5}
MAX_COMPETITORS = 10


def _clean(value, limit=180):
    return " ".join(str(value or "").split())[:limit]


def _slug(value):
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text)).strip("-")[:100]


def _url_text(url):
    # Browsers discard controls in URLs and normalize backslashes: reject ambiguity.
    return isinstance(url, str) and bool(url) and not any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in unquote(url))


def _http(url):
    if not _url_text(url):
        return False
    try:
        p = urlsplit(url)
        _ = p.port  # also validate malformed/out-of-range ports
        return p.scheme in ("https", "http") and bool(p.hostname) and not p.username and not p.password
    except ValueError:
        return False


def _cta_url(url):
    if _http(url):
        return True
    if not _url_text(url) or not url.startswith("/"):
        return False
    decoded = unquote(url)
    return not decoded.startswith("//") and not urlsplit(decoded).netloc


def _iso(value):
    try:
        return bool(value) and dt.date.fromisoformat(value) <= dt.date.today()
    except (TypeError, ValueError):
        return False


def _source_claims(spec):
    claims = spec.get("claims") or []
    return [c for c in claims if isinstance(c, dict) and _clean(c.get("claim"))
            and _http(c.get("source_url")) and _iso(c.get("checked_on"))]


def research_gaps(spec):
    """Missing evidence/approval signals. Never fabricate ranking, metrics or claims."""
    gaps = []
    for field, label in [("business", "business name"), ("category", "offer category"),
                         ("audience", "specific buyer audience"), ("offer_difference", "defensible differentiator"),
                         ("author", "real named author"), ("cta_label", "buyer-appropriate CTA"),
                         ("cta_url", "verified CTA destination")]:
        if not _clean(spec.get(field)):
            gaps.append(f"missing {label}")
    if spec.get("cta_url") and not _cta_url(spec["cta_url"]):
        gaps.append("CTA must be an absolute HTTP(S) URL or local path")
    competitors = spec.get("competitors")
    if not isinstance(competitors, list) or not competitors:
        gaps.append("at least one relevant competitor is required")
    elif len(competitors) > MAX_COMPETITORS:
        gaps.append("too many competitors; narrow to ten or fewer")
    elif len({_slug(c.get('name') if isinstance(c, dict) else c) for c in competitors}) != len(competitors):
        gaps.append("competitor names must be unique")
    if not _source_claims(spec):
        gaps.append("no dated, source-linked, factual comparison claim")
    if not _clean(spec.get("comparison_method")):
        gaps.append("explain comparison method or actual hands-on testing")
    if not _clean(spec.get("bias_disclosure")):
        gaps.append("disclose that the publisher is a competitor")
    if not _clean(spec.get("buyer_problem")):
        gaps.append("document why this buyer is evaluating alternatives")
    if spec.get("search_metrics") and not isinstance(spec["search_metrics"], dict):
        gaps.append("keyword metrics must be a source-linked object")
    elif isinstance(spec.get("search_metrics"), dict):
        for word, data in spec["search_metrics"].items():
            if not isinstance(data, dict) or not _http(data.get("source_url")) or not _iso(data.get("checked_on")):
                gaps.append(f"unverified keyword metrics: {word}")
            if not isinstance(data, dict):
                continue
            for key in ("volume", "difficulty"):
                if key in data and (type(data[key]) not in (int, float) or (type(data[key]) is float and not math.isfinite(data[key])) or data[key] < 0):
                    gaps.append(f"invalid {key} for keyword: {word}")
    for c in spec.get("claims") or []:
        if not isinstance(c, dict) or not _clean(c.get("claim")) or not _http(c.get("source_url")) or not _iso(c.get("checked_on")):
            gaps.append("comparison claim has missing fact/source/check date")
    return sorted(set(gaps))


def _name(c):
    return _clean(c.get("name") if isinstance(c, dict) else c, 80)


def _page(kind, spec, first, second=""):
    business, category, audience = (_clean(spec.get(k), 80) for k in ("business", "category", "audience"))
    if kind == "alternatives":
        keyword = f"{first} alternatives"
        title = f"{first} alternatives for {audience}" if audience else f"{first} alternatives"
        slug = f"{_slug(first)}-alternatives"
    elif kind == "competitor_review":
        keyword, title, slug = f"{first} review", f"{first} review: who is it right for?", f"{_slug(first)}-review"
    elif kind == "our_vs_competitor":
        keyword = f"{business} vs {first}"
        title, slug = f"{business} vs {first}: practical comparison", f"{_slug(business)}-vs-{_slug(first)}"
    elif kind == "competitor_vs_competitor":
        keyword = f"{first} vs {second}"
        title = f"{first} vs {second} vs {business}: which fits?"
        slug = f"{_slug(first)}-vs-{_slug(second)}-vs-{_slug(business)}"
    else:
        keyword = f"best {category} for {audience}"
        title = f"Best {category} for {audience}: evaluation guide"
        slug = f"best-{_slug(category)}-for-{_slug(audience)}"
    outline = [
        "Quick verdict by buyer use case (include when not to choose us)",
        "How this comparison was researched, what was tested, and evidence dates",
        "Objective comparison table: scope, pricing or pricing unknown, capabilities and constraints",
        "Buyer pain points and differentiators, each backed by attributable evidence",
        "When each option is a better fit, including competitors",
        "Practical next step and intent-matched CTA",
        "Sources, author, methodology, conflict-of-interest disclosure and last checked date",
    ]
    gaps = research_gaps(spec)
    if kind == "competitor_vs_competitor" and not second:
        gaps.append("two competitors required for three-way comparison")
    return {"kind": kind, "priority": PRIORITY[kind], "keyword": keyword, "keyword_metrics":
            (spec.get("search_metrics") if isinstance(spec.get("search_metrics"), dict) else {}).get(
                keyword, {"volume": None, "difficulty": None, "note": "not measured"}),
            "title": title, "h1": title, "slug": slug, "intent": "high-intent comparison/evaluation",
            "audience": audience, "primary_cta": {"label": _clean(spec.get("cta_label")), "url": _clean(spec.get("cta_url"))},
            "outline": outline, "source_claims": _source_claims(spec),
            "author": _clean(spec.get("author")), "bias_disclosure": _clean(spec.get("bias_disclosure")),
            "research_gaps": gaps, "readiness": "editorial_review" if not gaps else "research_required",
            "never_claim": ["ranking position", "AI answer placement", "conversion rate", "price", "product capability"]}


def build_plan(spec):
    """Generate at most 2+3*N draft briefs. Pure and reproducible."""
    if not isinstance(spec, dict):
        raise ValueError("SEO strategy input must be an object")
    if len(json.dumps(spec, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 15000:
        raise ValueError("SEO research payload exceeds 15KB")
    for key in ("business", "category", "audience", "client_scope", "buyer_problem", "offer_difference",
                "author", "cta_label", "cta_url", "comparison_method", "bias_disclosure"):
        if key in spec and not isinstance(spec[key], str):
            raise ValueError(f"{key} must be text")
    if spec.get("claims") is not None and not isinstance(spec['claims'], list):
        raise ValueError("claims must be an array")
    if len(spec.get('claims') or []) > 25:
        raise ValueError("SEO evidence must contain 25 claims or fewer")
    if spec.get("competitors") is not None and not isinstance(spec["competitors"], list):
        raise ValueError("competitors must be an array")
    if any(not isinstance(c, (dict, str)) or not _name(c) or not _slug(_name(c))
           for c in spec.get('competitors') or []):
        raise ValueError("competitors need non-empty names with usable slugs")
    if any(isinstance(c, dict) and not isinstance(c.get('name'), str)
           for c in spec.get('competitors') or []):
        raise ValueError("competitor names must be text")
    if any(not isinstance(c, dict) or not all(isinstance(c.get(k), str)
           for k in ('claim', 'source_url', 'checked_on')) for c in spec.get('claims') or []):
        raise ValueError("claims require text claim, source_url and checked_on fields")
    competitors = [_name(c) for c in spec.get("competitors") or [] if _name(c)]
    if len(competitors) > MAX_COMPETITORS:
        raise ValueError("at most ten competitors")
    pages = []
    for c in competitors:
        pages.append(_page("alternatives", spec, c))
        pages.append(_page("competitor_review", spec, c))
        pages.append(_page("our_vs_competitor", spec, c))
    if len(competitors) >= 2:
        pages.append(_page("competitor_vs_competitor", spec, competitors[0], competitors[1]))
    if _clean(spec.get("category")) and _clean(spec.get("audience")):
        pages.append(_page("best_for_use_case", spec, ""))
    pages.sort(key=lambda p: (p["priority"], p["slug"]))
    paths = {p["slug"]: f"/comparisons/{p['slug']}/" for p in pages}
    for p in pages:
        p["suggested_path"] = paths[p["slug"]]
        p["internal_links"] = [dict(path=paths[q["slug"]], title=q["title"]) for q in pages
                               if q["slug"] != p["slug"] and q["priority"] <= p["priority"]+2][:5]
    return {"version": VERSION, "scope": _clean(spec.get("client_scope")) or "global",
            "business": _clean(spec.get("business")), "buyer_problem": _clean(spec.get("buyer_problem")),
            "offer_difference": _clean(spec.get("offer_difference")),
            "sequencing": "alternatives → review → versus → best-for; publish only evidence-ready pages",
            "pages": pages, "next_action": "research and approve the first alternatives page before drafting or publishing",
            "distribution_drafts": ["LinkedIn original editorial angle (not a duplicate of the site page)",
                                    "Optional original expert Q&A video plus accessible transcript"],
            "measurement": ["page impressions/clicks (Search Console)", "engaged sessions", "CTA clicks",
                            "consented leads", "booked meetings", "qualified opportunities", "attributed revenue"],
            "publish": "held; owner authorization and existing TTROS deployment path required"}


def validate_submission(seo, order):
    """Validate optional SEO page attached to an existing Website Preparation order."""
    if seo is None:
        return []
    if not isinstance(seo, dict):
        return ["SEO strategy must be an object"]
    kind = seo.get("kind")
    problems = []
    if len(json.dumps(seo, ensure_ascii=False).encode("utf-8")) > 15000:
        return ["SEO research payload exceeds 15KB"]
    if seo.get("version") != VERSION:
        problems.append("unsupported SEO strategy version")
    if kind not in PAGE_TYPES:
        problems.append("unsupported SEO content type")
    spec = seo.get("research")
    if not isinstance(spec, dict):
        return problems + ["SEO strategy requires an evidence-backed research object"]
    if spec.get('client_scope') and spec['client_scope'] != order.get('client_scope'):
        problems.append("SEO research client-scope mismatch")
    try:
        plan = build_plan(spec)
    except (ValueError, TypeError) as exc:
        return problems + [f"SEO: {exc}"]
    matched = [p for p in plan["pages"] if p["kind"] == kind and p["slug"] == seo.get("slug")]
    if len(matched) != 1:
        problems.append("SEO selected kind/slug not in generated plan")
    else:
        if matched[0]["research_gaps"]:
            problems.extend("SEO: " + msg for msg in matched[0]["research_gaps"])
        if matched[0]["title"] not in str(order.get("request") or ""):
            problems.append("SEO work order must name its generated page title")
        target = seo.get("target_path")
        if target not in (order.get("affected_paths") or []):
            problems.append("SEO target path must be one of the affected paths")
        if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", target) or ".." in target.split("/"):
            problems.append("SEO target path must be a safe relative path")
        checks = order.get("acceptance_checks") or []
        if not any(c.get("path") == target and c.get("contains") == matched[0]["h1"] for c in checks if isinstance(c, dict)):
            problems.append("SEO acceptance must check the generated H1 in the target source")
    return sorted(set(problems))



class _SourceMarkup(HTMLParser):
    """Conservative literal HTML/JSX extraction, never evaluating worker code.

    Ignores comments, scripts, head metadata and explicitly hidden markup. Dynamic
    headings/hrefs cannot be proven by this source gate and fail closed.
    """
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.text, self.headings, self.links = [], [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        jsx_link = tag == 'link' and self.get_starttag_text().startswith('<Link')
        if tag in self.VOID or tag == 'link' and not jsx_link:
            return
        hidden = (bool(self.stack and self.stack[-1]['hidden']) or tag in {'script', 'style', 'head', 'template'}
                  or 'hidden' in attrs or attrs.get('aria-hidden') == 'true'
                  or bool(re.search(r'display\s*:\s*none|visibility\s*:\s*hidden', attrs.get('style') or '', re.I)))
        link = {'href': attrs.get('href'), 'text': []} if tag == 'a' or jsx_link else None
        heading = [] if tag == 'h1' else None
        self.stack.append({'tag': tag, 'hidden': hidden, 'link': link, 'heading': heading})
        if not hidden:
            if link is not None: self.links.append(link)
            if heading is not None: self.headings.append(heading)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]['tag'] == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if not self.stack or self.stack[-1]['hidden']:
            return
        self.text.append(data)
        for frame in self.stack:
            if frame['link'] is not None: frame['link']['text'].append(data)
            if frame['heading'] is not None: frame['heading'].append(data)


def output_quality_issues(seo, source_text):
    """Check literal source markup; this does not establish factual truth or render JS."""
    if not isinstance(seo, dict) or not isinstance(source_text, str):
        return ["SEO rendered page is unavailable"]
    spec = seo.get("research") or {}
    pages = build_plan(spec)["pages"]
    match = next((p for p in pages if p["kind"] == seo.get("kind") and p["slug"] == seo.get("slug")), None)
    if match is None:
        return ["SEO source cannot match a declared plan page"]
    parsed = _SourceMarkup()
    try:
        parsed.feed(re.sub(r'\{?/\*.*?\*/\}?', '', source_text, flags=re.S))
    except (AssertionError, ValueError):
        return ['SEO source markup cannot be inspected safely']
    norm = lambda value: ' '.join(str(value or '').split()).casefold()
    text = norm(' '.join(parsed.text))
    expected = {"named author": spec.get("author"), "comparison bias disclosure": spec.get("bias_disclosure")}
    issues = [f"SEO source lacks {name}" for name, value in expected.items()
              if not value or norm(value) not in text]
    if not any(norm(match['h1']) in norm(' '.join(h)) for h in parsed.headings):
        issues.append("SEO source lacks page heading in literal H1 markup")
    if not any(link['href'] == spec.get('cta_url') and norm(spec.get('cta_label')) in norm(' '.join(link['text']))
               for link in parsed.links):
        issues.append("SEO source lacks call to action with the agreed destination")
    if not any(link['href'] == c['source_url'] and norm(' '.join(link['text']))
               for c in _source_claims(spec) for link in parsed.links):
        issues.append("SEO source does not link a dated factual comparison source")
    return issues


def work_order_page(spec, kind, slug, *, project, repository, client_scope, target_path,
                    branch, source_references):
    """Construct a proposed prepared-work-order input; no work or file is created."""
    plan = build_plan({**spec, "client_scope": client_scope})
    matches = [p for p in plan["pages"] if p["kind"] == kind and p["slug"] == slug]
    if len(matches) != 1:
        raise ValueError("requested content page does not exist")
    p = matches[0]
    return {"project": project, "repository": repository, "client_scope": client_scope,
            "request": f"Create evidence-based SEO comparison page: {p['title']}. Include the researched fact table, author, bias disclosure, contextual internal links, and primary CTA; do not invent claims.",
            "branch": branch, "affected_paths": [target_path],
            "source_references": source_references,
            "acceptance_checks": [{"path": target_path, "contains": p["h1"]}],
            "seo_strategy": {"version": VERSION, "kind": kind, "slug": slug,
                             "target_path": target_path, "research": {**spec, "client_scope": client_scope}},
            "allowed_actions": ["edit", "test", "build", "local_preview", "local_commit"]}


# ---------------------------------------------------------------------------
# SEO01 deterministic technical SEO runner (ttros.seo.acceptance-input.v1).
# Pure function over a supplied public-only snapshot: no network, model, connector,
# filesystem or clock access. Protected paths are refused, never inspected.
# ---------------------------------------------------------------------------
TECH_VERSION = "technical-seo-v1"
INPUT_SCHEMA = "ttros.seo.acceptance-input.v1"
RECEIPT_SCHEMA = "ttros.seo.technical-receipt.v1"
PROTECTED_PREFIXES = ("/admin", "/api", "/account", "/login", "/signin", "/auth", "/case", "/cases",
                      "/customer", "/customers", "/review", "/reviews", "/internal", "/private",
                      "/dashboard", "/intake", "/upload", "/uploads", "/download", "/downloads")
MAX_SNAPSHOT_BYTES = 2_000_000
MAX_ROUTES = 50


def is_protected_path(path):
    """True for application/customer/admin paths the SEO gate must never inspect or index.

    The path is judged after repeated percent-decoding, removal of ;parameters and resolution of
    dot segments, so /a/../admin, /./admin, /%2e%2e/admin and /admin;x are all protected. A
    candidate is protected when ANY of its raw, decoded or normalised forms is protected.
    """
    text = str(path or "").split("?")[0].split("#")[0]
    forms = {text}
    for _ in range(3):
        text = unquote(text)
        forms.add(text)
    for form in list(forms):
        segments = []
        for part in form.replace("\\", "/").split("/"):
            part = part.split(";")[0].strip().lower()
            if part == "..":
                if segments:
                    segments.pop()
            elif part not in ("", "."):
                segments.append(part)
        forms.add("/" + "/".join(segments))
        forms.add(re.sub(r"/+", "/", "/" + form.lower().lstrip("/")))
    return any(f == pre or f.startswith(pre + "/") for f in forms for pre in PROTECTED_PREFIXES)


class _TechMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.titles, self.h1, self.meta, self.canonicals, self.jsonld = [], [], [], [], []
        self.lang = None
        self.images = []
        self._in = None
        self._buf = []
        self._ld_type = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang")
        elif tag == "meta":
            self.meta.append(a)
        elif tag == "link" and "canonical" in (a.get("rel") or "").lower().split():
            self.canonicals.append(a.get("href"))
        elif tag == "img":
            self.images.append(a)
        elif tag in ("title", "h1"):
            self._in, self._buf = tag, []
        elif tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._in, self._buf = "ld", []

    def handle_endtag(self, tag):
        key = {"title": "title", "h1": "h1", "script": "ld"}.get(tag)
        if key and self._in == key:
            text = "".join(self._buf)
            {"title": self.titles, "h1": self.h1, "ld": self.jsonld}[key].append(text)
            self._in = None

    def handle_data(self, data):
        if self._in:
            self._buf.append(data)


def _norm_url(url):
    p = urlsplit(url)
    path = p.path or "/"
    return f"{p.scheme.lower()}://{(p.hostname or '').lower()}{'' if p.port in (None, 80, 443) else ':%d' % p.port}{path}"


def _robots_rules(text):
    groups, cur, sitemaps = [], None, []
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if cur is None or cur["rules"]:
                cur = {"agents": [], "rules": []}
                groups.append(cur)
            cur["agents"].append(value.lower())
        elif key in ("allow", "disallow") and cur is not None:
            cur["rules"].append((key, value))
        elif key == "sitemap":
            sitemaps.append(value)
    return groups, sitemaps


def _robots_allows(groups, path):
    chosen = next((g for g in groups if "*" in g["agents"]), None)
    if chosen is None:
        return True
    best, allowed = -1, True
    for kind, pattern in chosen["rules"]:
        if not pattern:
            continue
        rx = re.escape(pattern).replace(r"\*", ".*")
        if rx.endswith(r"\$"):
            rx = rx[:-2] + "$"
        if re.match(rx, path) and len(pattern) > best:
            best, allowed = len(pattern), kind == "allow"
    return allowed


def _ld_issues(blocks):
    out = []
    for raw in blocks:
        try:
            data = json.loads(raw)
        except ValueError:
            out.append("invalid JSON-LD block")
            continue
        for item in (data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []):
            if not isinstance(item, dict) or not item.get("@type"):
                out.append("JSON-LD item lacks @type")
            elif "@context" not in (data if isinstance(data, dict) else item) and "@context" not in item:
                out.append("JSON-LD lacks @context")
    return out


def _check(findings, cid, status, detail, route=None):
    findings.append({"id": cid, "status": status, "detail": detail, **({"route": route} if route else {})})


def _inspect_public_page(findings, route, domain, groups, robots_present):
    url, side = route["url"], route["target"]
    path = urlsplit(url).path or "/"
    r = lambda cid, ok, ok_msg, bad_msg, level="fail": _check(findings, cid, "pass" if ok else level, ok_msg if ok else bad_msg, path)
    headers = {str(k).lower(): str(v) for k, v in (side.get("headers") or {}).items()}
    r("http.status", side.get("status") == 200, "HTTP 200", f"HTTP status {side.get('status')} is not 200")
    r("http.content_type", "text/html" in headers.get("content-type", ""), "HTML content type", "content-type is not text/html")
    r("https.scheme", urlsplit(url).scheme == "https", "HTTPS URL", "page URL is not HTTPS")
    xrobots = headers.get("x-robots-tag", "").lower()
    p = _TechMarkup()
    try:
        p.feed(str(side.get("html") or ""))
    except (AssertionError, ValueError):
        _check(findings, "html.parse", "fail", "HTML cannot be parsed safely", path)
        return
    meta = {(m.get("name") or "").lower(): m.get("content", "") for m in p.meta if m.get("name")}
    directives = (meta.get("robots", "") + "," + meta.get("googlebot", "") + "," + xrobots).lower()
    r("index.noindex", "noindex" not in directives and "none" not in [d.strip() for d in directives.split(",")],
      "indexable by meta and X-Robots-Tag", "page carries a noindex directive")
    r("index.nofollow", "nofollow" not in directives, "links followable", "page carries nofollow", "warn")
    r("robots.allows_path", (not robots_present) or _robots_allows(groups, path), "robots.txt allows page", "robots.txt disallows this page")
    t = [" ".join(x.split()) for x in p.titles]
    r("meta.title", len(t) == 1 and 10 <= len(t[0]) <= 70, f"single title ({len(t[0]) if t else 0} chars)",
      "exactly one title of 10-70 characters required")
    d = [" ".join(m.get("content", "").split()) for m in p.meta if (m.get("name") or "").lower() == "description"]
    r("meta.description", len(d) == 1 and 50 <= len(d[0]) <= 170, f"single description ({len(d[0]) if d else 0} chars)",
      "exactly one meta description of 50-170 characters required")
    r("meta.h1", len([h for h in p.h1 if h.strip()]) == 1, "exactly one H1", f"{len(p.h1)} H1 elements; exactly one required")
    r("meta.lang", bool((p.lang or "").strip()), "html lang set", "html lang attribute missing")
    r("meta.viewport", any((m.get("name") or "").lower() == "viewport" for m in p.meta), "viewport meta present", "viewport meta missing")
    r("meta.charset", any("charset" in m for m in p.meta), "charset declared", "charset meta missing", "warn")
    canon = p.canonicals
    if len(canon) != 1 or not _http(canon[0] or ""):
        _check(findings, "canonical.valid", "fail", "exactly one absolute HTTP(S) canonical link required", path)
    else:
        c = urlsplit(canon[0])
        r("canonical.https", c.scheme == "https", "canonical is HTTPS", "canonical is not HTTPS")
        r("canonical.domain", (c.hostname or "").lower() == domain, "canonical on scoped domain", f"canonical host {c.hostname} outside scope {domain}")
        r("canonical.self", _norm_url(canon[0]) == _norm_url(url), "self-referencing canonical", "canonical points to a different URL (page not canonical)")
        r("canonical.clean", not c.query and not c.fragment, "canonical has no query/fragment", "canonical contains query or fragment", "warn")
    ld = _ld_issues(p.jsonld)
    if p.jsonld:
        r("structured_data.valid", not ld, f"{len(p.jsonld)} JSON-LD block(s) valid", "; ".join(sorted(set(ld))))
    else:
        _check(findings, "structured_data.valid", "info", "no JSON-LD present (optional)", path)
    missing = [i.get("src", "?") for i in p.images if "alt" not in i]
    r("images.alt", not missing, "all images carry alt", f"{len(missing)} image(s) lack alt attribute", "warn")
    r("redirect.none", not route.get("redirects"), "no redirect hop", "page served through redirects; submit final URL")


def run_technical_seo(snapshot):
    """Deterministic technical SEO verdict for a public-only snapshot.

    Returns a receipt: pass only when no check fails. Preview responses must be
    non-indexable; target responses must be indexable. Never fetches anything.
    """
    if not isinstance(snapshot, dict):
        raise ValueError("SEO snapshot must be an object")
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError("SEO snapshot exceeds 2MB")
    if snapshot.get("schema") != INPUT_SCHEMA:
        raise ValueError(f"unsupported SEO snapshot schema; expected {INPUT_SCHEMA}")
    scope = snapshot.get("scope") if isinstance(snapshot.get("scope"), dict) else {}
    domain = str(scope.get("domain") or "").lower()
    if not re.fullmatch(r"[a-z0-9.-]+", domain) or "." not in domain:
        raise ValueError("snapshot scope requires a bare domain")
    routes = snapshot.get("routes")
    if not isinstance(routes, list) or not routes or len(routes) > MAX_ROUTES:
        raise ValueError("snapshot requires 1-50 routes")
    target = snapshot.get("target") if isinstance(snapshot.get("target"), dict) else {}
    findings, refused, inspected = [], [], []
    robots_text = target.get("robots")
    groups, declared_maps = _robots_rules(robots_text)
    robots_present = isinstance(robots_text, str) and bool(robots_text.strip())
    _check(findings, "robots.present", "pass" if robots_present else "fail",
           "robots.txt supplied" if robots_present else "robots.txt missing or empty")
    _check(findings, "robots.sitemap_declared", "pass" if declared_maps else "warn",
           f"{len(declared_maps)} sitemap declared" if declared_maps else "robots.txt declares no Sitemap")
    for m in declared_maps:
        if not _http(m) or (urlsplit(m).hostname or "").lower() != domain:
            _check(findings, "robots.sitemap_scope", "fail", "robots Sitemap URL is invalid or outside scoped domain")
    public_urls = set()
    for route in routes:
        url = route.get("url") if isinstance(route, dict) else None
        if not _http(url or "") or (urlsplit(url).hostname or "").lower() != domain:
            refused.append({"url": str(url)[:200], "reason": "outside scoped domain or invalid URL"})
            continue
        path = urlsplit(url).path or "/"
        if is_protected_path(path):
            refused.append({"url": url, "reason": "protected application path; not inspected"})
            continue
        public_urls.add(_norm_url(url))
        inspected.append(path)
        if not isinstance(route.get("target"), dict):
            _check(findings, "route.target", "fail", "route has no target response", path)
            continue
        _inspect_public_page(findings, route, domain, groups, robots_present)
        prev = route.get("preview")
        if isinstance(prev, dict):
            ph = {str(k).lower(): str(v) for k, v in (prev.get("headers") or {}).items()}
            blocked = "noindex" in ph.get("x-robots-tag", "").lower() or bool(
                re.search(r'<meta[^>]+name=["\']robots["\'][^>]*noindex', str(prev.get("html") or ""), re.I))
            _check(findings, "preview.noindex", "pass" if blocked else "fail",
                   "preview is non-indexable" if blocked else "preview environment is indexable", path)
            if _http(url):
                pc = _TechMarkup()
                pc.feed(str(prev.get("html") or ""))
                tc = _TechMarkup()
                tc.feed(str((route["target"]).get("html") or ""))
                same = (pc.titles, pc.h1, pc.canonicals) == (tc.titles, tc.h1, tc.canonicals)
                _check(findings, "preview.parity", "pass" if same else "warn",
                       "preview and target metadata match" if same else "preview and target title/H1/canonical differ", path)
        rendered = route["target"].get("rendered_html") or (prev or {}).get("rendered_html")
        if rendered:
            rp, sp = _TechMarkup(), _TechMarkup()
            rp.feed(str(rendered)); sp.feed(str(route["target"].get("html") or (prev or {}).get("html") or ""))
            same = (rp.titles, rp.h1, rp.canonicals) == (sp.titles, sp.h1, sp.canonicals)
            _check(findings, "render.parity", "pass" if same else "fail",
                   "rendered DOM keeps source metadata" if same else "script rewrites title/H1/canonical after load", path)
    # Sitemap
    sm = target.get("sitemap")
    entries = []
    if not isinstance(sm, str) or not sm.strip():
        _check(findings, "sitemap.present", "fail", "sitemap missing or empty")
    else:
        try:
            if re.search(r"<!DOCTYPE|<!ENTITY", sm, re.I):
                raise ValueError("DTD/entities not allowed")
            root = ET.fromstring(sm)
            ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
            if root.tag != ns + "urlset":
                raise ValueError("root must be sitemap urlset")
            entries = [(e.findtext(ns + "loc") or "").strip() for e in root.findall(ns + "url")]
            _check(findings, "sitemap.valid", "pass", f"valid sitemap with {len(entries)} URL(s)")
        except (ET.ParseError, ValueError) as exc:
            _check(findings, "sitemap.valid", "fail", f"sitemap invalid: {exc}")
    if entries:
        bad = [u for u in entries if not _http(u) or (urlsplit(u).hostname or "").lower() != domain or urlsplit(u).scheme != "https"]
        _check(findings, "sitemap.scope", "fail" if bad else "pass", f"{len(bad)} sitemap URL(s) not HTTPS on scoped domain" if bad else "all sitemap URLs HTTPS on scoped domain")
        leaked = [u for u in entries if _http(u) and is_protected_path(urlsplit(u).path)]
        _check(findings, "sitemap.protected", "fail" if leaked else "pass", f"sitemap lists {len(leaked)} protected path(s)" if leaked else "no protected path in sitemap")
        dup = len(entries) - len({_norm_url(u) for u in entries if _http(u)})
        _check(findings, "sitemap.unique", "fail" if dup else "pass", f"{dup} duplicate sitemap URL(s)" if dup else "sitemap URLs unique")
        listed = {_norm_url(u) for u in entries if _http(u)}
        missing = sorted(public_urls - listed)
        _check(findings, "sitemap.covers_public", "fail" if missing else "pass", f"public page(s) absent from sitemap: {missing}" if missing else "inspected public pages are in sitemap")
        blocked = [u for u in entries if _http(u) and robots_present and not _robots_allows(groups, urlsplit(u).path or "/")]
        _check(findings, "sitemap.robots_conflict", "fail" if blocked else "pass", f"{len(blocked)} sitemap URL(s) blocked by robots.txt" if blocked else "no sitemap/robots conflict")
    if not inspected:
        _check(findings, "routes.inspectable", "fail", "no public route could be inspected")
    counts = {k: sum(f["status"] == k for f in findings) for k in ("pass", "fail", "warn", "info")}
    return {"schema": RECEIPT_SCHEMA, "runner": TECH_VERSION, "input_schema": INPUT_SCHEMA,
            "input_sha256": hashlib.sha256(raw).hexdigest(), "scope": {"domain": domain, "revision": scope.get("revision")},
            "verdict": "pass" if not counts["fail"] else "fail", "summary": counts,
            "inspected_paths": inspected, "refused": refused, "findings": findings,
            "limits": ["Snapshot-based: no live fetch, rendering, ranking, indexation or Search Console claim.",
                       "Structured-data check is syntactic, not Google rich-result eligibility.",
                       "Protected application paths are refused and never inspected."]}


def run_job(root, job):
    """Job executor for kind "website_audit", action "technical_seo". Deterministic; no model.

    executor.input.snapshot_path: relative path to a committed public-only snapshot inside the root.
    """
    import aos_jobs

    usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "exact": True}
    refuse = lambda cls, detail: {"status": "refused", "failure_class": cls, "detail": detail, "output": None,
                                  "usage": usage, "artifacts": [], "proposed_effects": []}
    rel = (job["executor"].get("input") or {}).get("snapshot_path")
    if not isinstance(rel, str) or not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return refuse("input_path", "snapshot_path must be a relative path inside the root")
    base = Path(root).resolve()
    target = (base / rel).resolve()
    if base not in target.parents or not target.is_file() or (base / rel).is_symlink():
        return refuse("input_path", "snapshot is outside the root or is not a regular file")
    if target.stat().st_size > MAX_SNAPSHOT_BYTES:
        return refuse("input_size", "snapshot exceeds 2MB")
    try:
        receipt = run_technical_seo(json.loads(target.read_text(encoding="utf-8")))
    except ValueError as exc:  # includes JSON decode errors
        return refuse("input_invalid", str(exc))
    artifact = aos_jobs.write_job_artifact(root, job["id"], "technical-seo-receipt.json",
                                           json.dumps(receipt, indent=1, sort_keys=True) + "\n")
    summary = f"technical SEO {receipt['verdict']}: {receipt['summary']['fail']} failed, {receipt['summary']['warn']} warnings"
    return {"status": "ok", "agent": "website_audit.technical_seo", "summary": summary, "usage": usage,
            "output": {"summary": summary, "verdict": receipt["verdict"], "counts": receipt["summary"],
                       "input_sha256": receipt["input_sha256"], "refused": receipt["refused"],
                       "failed_checks": sorted({f["id"] for f in receipt["findings"] if f["status"] == "fail"})},
            "artifacts": [artifact], "proposed_effects": []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--technical", action="store_true", help="run the technical SEO gate on an acceptance-input snapshot")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    plan = run_technical_seo(data) if args.technical else build_plan(data)
    result = json.dumps(plan, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
