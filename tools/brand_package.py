"""Versioned, company-scoped brand packages: the generic half of brand onboarding and content production.

Code here holds no company facts. A brand package is private company data (layer 3) stored under
``company/brand/<scope>/`` for one registered client scope:

    revisions/<sha256>.json   immutable brand revision (identity = hash of its canonical JSON)
    assets/<sha256>.<ext>     logo, font and image bytes referenced by that revision
    state.json                approved and candidate revision pointers and the approval history
    BRAND.md                  readable projection of the approved revision (derived, never authoritative)

Approval is a separate act recorded in state.json, so approving never changes a revision's identity.
Existing company knowledge (positioning, voice, the Human Language Profile) is referenced, never copied.
A website observation is a candidate, not an approval. Nothing here sends, publishes or spends.

Revisit: when a second brand surface (video intro, newsletters) needs another token family.
Last touched: 2026-11-28.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
from pathlib import Path

SCHEMA = 1
BASE = Path("company/brand")
REQUIRED_COLORS = ("ink", "paper", "olive", "gold", "muted", "rule")
HEX = re.compile(r"#[0-9a-fA-F]{6}")
SHA = re.compile(r"[a-f0-9]{64}")
SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]{0,79}")
NAME = re.compile(r"[a-z0-9_]{1,32}")
TEXT = re.compile(r"[^\x00-\x1f\x7f<>]{1,400}")  # no controls or markup in any brand string
DOMAIN = re.compile(r"(?:[a-z0-9-]{1,63}\.)+[a-z]{2,24}")
ASSET_TYPES = {"logo": {".png", ".jpg"}, "font": {".ttf", ".otf"}, "image": {".png", ".jpg"}}
RIGHTS = {"owned", "licensed", "owner_approved"}
MAX_ASSET = 2 * 1024 * 1024
FONT_ROLES = ("heading", "body")


class BrandError(RuntimeError):
    def __init__(self, failure_class, detail):
        super().__init__(detail)
        self.failure_class = failure_class


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def contrast(a, b):
    def lum(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return sum(k * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4) for k, v in zip((.2126, .7152, .0722), parts))
    low, high = sorted((lum(a), lum(b)))
    return (high + .05) / (low + .05)


def _directory(root, scope):
    """The one place a scope's data lives. The scope must be registered and enabled in this installation."""
    if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
        raise BrandError("brand_scope_denied", "A registered client scope is required.")
    from business_brain_scope import ClientScopeError, load_registry

    try:
        load_registry(Path(root) / "context/client_scope_registry.json").resolve_scope(scope)
    except ClientScopeError:
        raise BrandError("brand_scope_denied", "That client scope is not registered or is disabled.") from None
    path = Path(root).resolve() / BASE / scope.replace(":", "__")
    if path.parent.is_symlink() or path.is_symlink():
        raise BrandError("brand_store_unsafe", "The brand store must not be a symbolic link.")
    return path


def _write(path, data):
    from aos_queue_storage import durable_replace_text

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise BrandError("brand_store_unsafe", "The brand store must not contain symbolic links.")
    durable_replace_text(path, data)


def _state(directory):
    try:
        state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return {"approved": state.get("approved"), "candidate": state.get("candidate"), "history": state.get("history") or []}


# -- validation ---------------------------------------------------------------------------------------

def readiness(doc):
    """Blocking problems stop approval; gaps are honest limits that appear on every receipt."""
    blocking, gaps = [], []
    if not isinstance(doc, dict):
        return ["brand document is not an object"], gaps
    for key in ("name", "positioning", "direction"):
        if not isinstance(doc.get(key), str) or not TEXT.fullmatch(doc[key]):
            blocking.append(f"{key} is required (plain text, 1-400 characters)")
    if not isinstance(doc.get("public_domain"), str) or not DOMAIN.fullmatch(doc["public_domain"]):
        blocking.append("public_domain must be a bare domain such as example.com")
    palette = doc.get("palette")
    if not isinstance(palette, dict) or not set(REQUIRED_COLORS) <= palette.keys():
        blocking.append("palette needs " + ", ".join(REQUIRED_COLORS))
    elif not all(NAME.fullmatch(k) and isinstance(v, str) and HEX.fullmatch(v) for k, v in palette.items()):
        blocking.append("every palette colour must be a #RRGGBB hex value")
    else:
        for fg, bg, label in (("ink", "paper", "ink on paper"), ("paper", "olive", "paper on olive"),
                              ("muted", "paper", "muted on paper")):
            if contrast(palette[fg], palette[bg]) < 4.5:
                blocking.append(f"contrast below 4.5:1 for {label}")
    for key in ("hlp_ref", "label"):
        if doc.get(key) is not None and (not isinstance(doc[key], str) or not TEXT.fullmatch(doc[key])):
            blocking.append(f"{key} must be plain text")
    refs = doc.get("positioning_refs", [])
    if not isinstance(refs, list) or len(refs) > 20 or any(not isinstance(r, str) or not TEXT.fullmatch(r) for r in refs):
        blocking.append("positioning_refs must be up to 20 plain references")
    sources = doc.get("source_refs", [])
    if (not isinstance(sources, list) or len(sources) > 20 or any(
            not isinstance(r, dict) or not r or any(not isinstance(v, str) or not TEXT.fullmatch(v) for v in r.values()) for r in sources)):
        blocking.append("source_refs must be up to 20 records of plain text")
    kinds = doc.get("typography", {})
    if not isinstance(kinds, dict) or set(kinds) - {"heading", "body", "font_assets"} or any(
            not isinstance(kinds.get(k, ""), str) or (kinds.get(k) and not TEXT.fullmatch(kinds[k])) for k in ("heading", "body")):
        blocking.append("typography allows heading, body and font_assets only")
    elif not isinstance(kinds.get("font_assets", {}), dict):
        blocking.append("font_assets must map a role to a registered asset")
    assets = doc.get("assets") if isinstance(doc.get("assets"), dict) else {}
    for ident, row in assets.items():
        usable = isinstance(row, dict) and row.get("rights") in RIGHTS and SHA.fullmatch(str(row.get("sha256")))
        if not usable:
            blocking.append(f"asset {str(ident)[:40]} lacks verified rights or a content hash")
    typography = doc.get("typography") if isinstance(doc.get("typography"), dict) else {}
    for role in FONT_ROLES:
        ref = (typography.get("font_assets") or {}).get(role) if isinstance(typography.get("font_assets"), dict) else None
        if ref and (ref not in assets or assets[ref].get("kind") != "font"):
            blocking.append(f"{role} font asset is not a registered font asset")
        elif not ref:
            gaps.append(f"no licensed {role} font supplied; the renderer uses its fallback")
    logo = (doc.get("logo") or {}).get("asset") if isinstance(doc.get("logo"), dict) else None
    if logo and (logo not in assets or assets[logo].get("kind") != "logo"):
        blocking.append("logo is not a registered logo asset")
    if not logo:
        gaps.append("no approved logo asset; a text masthead is used")
    if not doc.get("hlp_ref"):
        gaps.append("no Human Language Profile reference")
    if not doc.get("source_refs"):
        gaps.append("no recorded sources for the visual identity")
    return blocking, gaps


def _clean(doc, scope):
    allowed = {"name", "public_domain", "positioning", "direction", "palette", "typography", "logo", "hlp_ref",
               "positioning_refs", "source_refs", "assets", "label"}
    unknown = set(doc) - allowed
    if unknown:
        raise BrandError("brand_invalid", "Unknown brand fields: " + ", ".join(sorted(map(str, unknown)))[:200])
    return {"schema": SCHEMA, "scope": scope, **{k: doc[k] for k in sorted(doc)}}


# -- assets -------------------------------------------------------------------------------------------

def add_asset(root, scope, filename, data, *, kind, rights, provenance):
    """Store verified bytes by hash. Returns the asset row to place in a brand revision's ``assets``."""
    directory = _directory(root, scope)
    suffix = Path(str(filename)).suffix.lower()
    if kind not in ASSET_TYPES or suffix not in ASSET_TYPES[kind] or not isinstance(data, bytes) or not 16 < len(data) <= MAX_ASSET:
        raise BrandError("brand_asset_invalid", "Unsupported asset type or size.")
    if rights not in RIGHTS or not isinstance(provenance, str) or not TEXT.fullmatch(provenance):
        raise BrandError("brand_asset_rights", "An asset needs a stated right (owned, licensed or owner_approved) and provenance.")
    try:
        from PIL import Image, ImageFont

        if kind == "font":
            ImageFont.truetype(io.BytesIO(data), 20)
        else:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > 24_000_000:
                    raise ValueError("too large")
    except Exception:
        raise BrandError("brand_asset_invalid", "The asset could not be opened as its declared type.") from None
    sha = digest(data)
    _write_bytes(directory / "assets" / f"{sha}{suffix}", data)
    return {"kind": kind, "sha256": sha, "ext": suffix, "rights": rights, "provenance": provenance, "bytes": len(data)}


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise BrandError("brand_store_unsafe", "The brand store must not contain symbolic links.")
    if path.exists() and digest(path.read_bytes()) == digest(data):
        return
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def asset_bytes(root, scope, doc, ident):
    """Bytes of a rights-cleared asset of this revision, re-verified against its recorded hash."""
    row = (doc.get("assets") or {}).get(ident)
    if not isinstance(row, dict) or row.get("rights") not in RIGHTS:
        raise BrandError("brand_asset_rights", "That asset is not cleared for use.")
    path = _directory(root, scope) / "assets" / f"{row['sha256']}{row['ext']}"
    if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != row["sha256"]:
        raise BrandError("brand_asset_missing", "A referenced asset is missing or changed.")
    return path.read_bytes()


# -- revisions ----------------------------------------------------------------------------------------

def onboard(root, scope, doc, *, actor):
    """Record a candidate revision. Same content is the same revision (idempotent); nothing is approved."""
    directory = _directory(root, scope)
    revision = _clean(doc, scope)
    blocking, gaps = readiness(revision)
    sha = digest(canon(revision))
    path = directory / "revisions" / f"{sha}.json"
    if not path.exists():
        _write(path, json.dumps(revision, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    state = _state(directory)
    if state["candidate"] != sha and state["approved"] != sha:
        state["candidate"] = sha
        state["history"].append({"event": "candidate", "revision": sha, "by": str(actor)[:80], "at": _now(),
                                 "supersedes": state["approved"]})
    _write(directory / "state.json", json.dumps(state, indent=1) + "\n")
    return {"revision": sha, "status": "approved" if state["approved"] == sha else "candidate",
            "blocking": blocking, "gaps": gaps, "approvable": not blocking}


def approve(root, scope, sha, *, approver):
    """Owner approval of an exact revision. The caller authenticates the approver; this records it."""
    directory = _directory(root, scope)
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or not (directory / "revisions" / f"{sha}.json").is_file():
        raise BrandError("brand_revision_unknown", "That brand revision does not exist for this scope.")
    doc = json.loads((directory / "revisions" / f"{sha}.json").read_text(encoding="utf-8"))
    blocking, _ = readiness(doc)
    if digest(canon(doc)) != sha or doc.get("scope") != scope or blocking:
        raise BrandError("brand_not_approvable", "; ".join(blocking) or "The stored revision does not match its identity.")
    state = _state(directory)
    if state["approved"] != sha:
        state["history"].append({"event": "approved", "revision": sha, "by": str(approver)[:80], "at": _now(),
                                 "supersedes": state["approved"]})
        state["approved"] = sha
        if state["candidate"] == sha:
            state["candidate"] = None
    _write(directory / "state.json", json.dumps(state, indent=1) + "\n")
    _write(directory / "BRAND.md", projection(doc, sha))
    return {"revision": sha, "status": "approved"}


def resolve(root, scope, revision=None, *, allow_candidate=False):
    """The revision a job may render with, checked against the scope. Raises a classed BrandError."""
    directory = _directory(root, scope)
    state = _state(directory)
    approved, candidate = state["approved"], state["candidate"]
    if revision is not None and (not isinstance(revision, str) or not SHA.fullmatch(revision)):
        raise BrandError("brand_revision_invalid", "A brand revision is a 64-character content hash.")
    known = {sha for sha in (approved, candidate if allow_candidate else None) if sha}
    if revision is not None and revision not in known:
        exists = (directory / "revisions" / f"{revision}.json").is_file()
        raise BrandError("brand_revision_stale" if exists else "brand_revision_unknown",
                         "That brand revision is not current for this scope." if exists
                         else "That brand revision does not exist for this scope.")
    sha = revision or approved or (candidate if allow_candidate else None)
    if not sha:
        raise BrandError("brand_not_approved", "This scope has no approved brand revision."
                         + (" A candidate exists; the operator may explicitly allow it for review." if candidate else ""))
    try:
        doc = json.loads((directory / "revisions" / f"{sha}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BrandError("brand_revision_unknown", "The brand revision is unavailable.") from None
    if digest(canon(doc)) != sha or doc.get("scope") != scope:
        raise BrandError("brand_revision_corrupt", "The stored brand revision does not match its identity or scope.")
    blocking, gaps = readiness(doc)
    if blocking:
        raise BrandError("brand_invalid", "; ".join(blocking)[:400])
    return doc, sha, ("approved" if sha == approved else "candidate"), gaps


def status(root, scope):
    directory = _directory(root, scope)
    state = _state(directory)
    out = {"scope": scope, "approved": state["approved"], "candidate": state["candidate"], "history": state["history"][-10:]}
    for key in ("candidate", "approved"):
        if state[key]:
            try:
                doc = json.loads((directory / "revisions" / f"{state[key]}.json").read_text(encoding="utf-8"))
                out[f"{key}_readiness"] = dict(zip(("blocking", "gaps"), readiness(doc)))
            except (OSError, ValueError):
                out[f"{key}_readiness"] = {"blocking": ["revision unreadable"], "gaps": []}
    return out


def projection(doc, sha):
    """BRAND.md: a readable projection of one revision. References, not copies, of company knowledge."""
    lines = [f"# {doc['name']} brand", "", f"Revision `{sha}`. Derived from the immutable revision file; edit by onboarding a new revision.", "",
             f"- Positioning: {doc['positioning']}", f"- Direction: {doc['direction']}", f"- Domain: {doc['public_domain']}",
             f"- Human Language Profile: {doc.get('hlp_ref') or 'not set'}", "", "## Palette"]
    lines += [f"- {key}: {value}" for key, value in sorted(doc["palette"].items())]
    lines += ["", "## Assets"]
    lines += [f"- {key}: {row['kind']} sha256={row['sha256'][:12]} rights={row['rights']} ({row['provenance']})"
              for key, row in sorted((doc.get("assets") or {}).items())] or ["- none"]
    lines += ["", "## Sources"] + [f"- {row.get('source')} ({row.get('authority')})" for row in doc.get("source_refs") or []]
    return "\n".join(lines) + "\n"


def main(argv=None):
    """Owner-run onboarding: ``onboard`` records a candidate from a JSON file, ``approve`` approves an exact revision,
    ``status`` reports readiness. Nothing here is reachable from a Job; approval is a human act."""
    import argparse
    import os

    parser = argparse.ArgumentParser(description="Versioned brand packages (candidate, readiness, approval).")
    parser.add_argument("action", choices=("onboard", "approve", "status"))
    parser.add_argument("--scope", required=True, help="registered client scope id")
    parser.add_argument("--brand", type=Path, help="brand JSON (onboard)")
    parser.add_argument("--revision", help="exact revision hash (approve)")
    parser.add_argument("--by", default=os.environ.get("USER", "operator"))
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("AOS_ROOT") or Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    try:
        if args.action == "onboard":
            out = onboard(args.root, args.scope, json.loads(args.brand.read_text(encoding="utf-8")), actor=args.by)
        elif args.action == "approve":
            out = approve(args.root, args.scope, args.revision, approver=args.by)
        else:
            out = status(args.root, args.scope)
    except (BrandError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "failure_class": getattr(exc, "failure_class", "input_invalid"), "detail": str(exc)[:300]}))
        return 1
    print(json.dumps({"ok": True, **out}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
