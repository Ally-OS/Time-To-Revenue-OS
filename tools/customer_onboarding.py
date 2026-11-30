"""Customer onboarding: one owner-led path from "who are you" to a first verified deliverable.

Layer 1 (generic software). No company, domain, price or brand is named here; every fact is layer-3 data under
``company/onboarding/`` and, once the owner approves, in the Business Brain, the brand package and the Human Language
Profile. Nothing here is a second store: it sequences and *derives progress from* the stores that already exist.

    profile ─ website/uploads (raw bytes kept, observations tentative) ─ owner answers ─ conflicts ─ candidates
        ─ owner approval (exact brand + voice revision) ─ Brain notes + marketing settings ─ first Job (held, branded)

Rules this module keeps:
* An observation from a website or file is never a fact. A value is "confirmed" only when the owner stated or chose it.
* Two different values for one key are a conflict until the owner picks one; the other stays in the history.
* Approval is one owner act on exact revision hashes. Jobs and David cannot reach it (see ``dashboard/backend/onboarding_api.py``).
* Existing company knowledge is never overwritten: a Brain note is replaced only when absent, still the empty skeleton, or
  previously written by onboarding. Existing marketing settings are preserved.
* No model is called by anything here. A missing model connection blocks only the optional David interview.
* Retrying any step with the same input changes nothing (hash-identified sources, facts and revisions; Job dedupe key).

Revisit: when a second onboarding surface (CLI, Telegram) needs the same steps. Last touched: 2026-11-28.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import brand_package
import onboarding_sources as sources

SCOPE = "global"  # the installation's own registered scope: one business per installation
BASE = Path("company/onboarding")
STATE = BASE / "state.json"
HLP_BASE = Path("company/hlp")
SETTINGS = Path("context/marketing_linkedin.json")
MANAGED = "customer_onboarding"
HLP_REF = "icm:human-language-profile"
POSITIONING_REF = "business_brain:memory/positioning.md"
SESSION = "customer-onboarding"

# (key, prompt, required for the first deliverable). Prompts are neutral and carry no company wording.
INTERVIEW = (
    ("services", "What do you offer? List your main services or products.", True),
    ("customers", "Who do you serve? Describe your typical customer.", True),
    ("differentiator", "What do customers say makes you different?", True),
    ("goals", "What do you want to achieve in the next few months?", True),
    ("pain_points", "What takes up your time or goes wrong most often?", False),
    ("cadence", "How often would you like a summary of what needs your attention?", False),
    ("boundaries", "What must never happen without your say-so?", True),
    ("approval_rule", "What do you want to review before anything goes out?", True),
    ("direction", "In one sentence, how should your brand look and sound?", True),
    ("voice_sample", "Paste a short message in your own voice, such as a reply you would send a customer.", True),
    ("cta", "When someone reads your public writing, what should they do next?", False),
)
BRAND_KEYS = ("brand.primary", "brand.accent", "brand.ink", "brand.paper", "brand.muted", "brand.rule")
FONT_KEYS = ("brand.heading_font", "brand.body_font")
ANSWERABLE = {"company_name", "positioning", *BRAND_KEYS, *FONT_KEYS, *(k for k, _, _ in INTERVIEW)}
LONG = {"voice_sample": 1200, "services": 800, "customers": 800, "differentiator": 800, "goals": 800, "pain_points": 800,
        "boundaries": 800, "approval_rule": 600, "direction": 400, "positioning": 400}
STEPS = (
    ("account", "Sign in and model connection", True), ("company", "Your business", True),
    ("sources", "Your website and files", False), ("interview", "Tell us how you work", True),
    ("review", "Review and approve", True), ("connections", "Connect your accounts", False),
    ("deliverable", "Your first piece of work", True),
)
HEX = re.compile(r"#[0-9A-Fa-f]{6}")
TERMINAL_OK = {"done"}


class OnboardingError(RuntimeError):
    def __init__(self, failure_class, detail):
        super().__init__(detail)
        self.failure_class = failure_class


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else str(value).encode("utf-8")).hexdigest()


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).casefold()).strip("-")[:40] or "business"


# -- storage ------------------------------------------------------------------------------------------

def _dir(root):
    root = Path(root).resolve()
    path = root / BASE
    for part in (root / "company", path, path / "sources"):
        if part.is_symlink():
            raise OnboardingError("onboarding_store_unsafe", "The onboarding store must not contain symbolic links.")
    return path


@contextmanager
def _locked(root):
    directory = _dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ".lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _empty():
    return {"schema": 1, "profile": {}, "sources": {}, "facts": {}, "deferred": {}, "assets": {}, "review": None,
            "brand_candidate": None, "hlp_candidate": None, "deliverable": None, "events": []}


def _load(root):
    try:
        data = json.loads((_dir(root) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {**_empty(), **(data if isinstance(data, dict) else {})}


def _save(root, state):
    from aos_queue_storage import durable_replace_text

    state["events"] = state["events"][-200:]
    durable_replace_text(_dir(root) / "state.json", json.dumps(state, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def _event(state, actor, action, **detail):
    state["events"].append({"at": _now(), "by": str(actor)[:80], "action": action, **detail})


# -- profile ------------------------------------------------------------------------------------------

def save_profile(root, fields, *, actor):
    """Business name, website (optional), country, timezone, industry. Same input twice changes nothing."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    if not isinstance(fields, dict):
        raise OnboardingError("input_invalid", "The profile must be an object.")
    name = sources.clean_text(fields.get("company_name"), 80)
    industry = sources.clean_text(fields.get("industry"), 80)
    country = str(fields.get("country") or "").strip().upper()
    zone = str(fields.get("timezone") or "").strip()
    problems = []
    if len(name) < 2:
        problems.append("company_name")
    if len(industry) < 2:
        problems.append("industry")
    if not re.fullmatch(r"[A-Z]{2}", country):
        problems.append("country")
    try:
        ZoneInfo(zone)
        if not re.fullmatch(r"[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){1,2}|UTC", zone):
            raise ZoneInfoNotFoundError(zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        problems.append("timezone")
    website, no_website = "", bool(fields.get("no_website"))
    if not no_website:
        import ipaddress

        from aos_david_web import WebError, _url

        try:
            website = _url(str(fields.get("website") or "").strip() if "://" in str(fields.get("website") or "") else "https://" + str(fields.get("website") or "").strip())
            try:
                ipaddress.ip_address(urlsplit(website).hostname.strip("[]"))
                problems.append("website")  # an address, not a business website
            except ValueError:
                pass
        except WebError:
            problems.append("website")
    if problems:
        raise OnboardingError("input_invalid", "Check: " + ", ".join(problems))
    profile = {"company_name": name, "website": website, "no_website": no_website, "country": country, "timezone": zone, "industry": industry}
    with _locked(root):
        state = _load(root)
        if {k: v for k, v in state["profile"].items() if k != "updated_at"} != profile:
            state["profile"] = {**profile, "updated_at": _now()}
            _event(state, actor, "profile.saved")
            _add_candidate(state, "company_name", name, origin="owner", actor=actor, source="owner statement")
            _save(root, state)
    return {"profile": profile}


# -- facts: candidates, conflicts, owner choice ------------------------------------------------------------

def _normal(key, value):
    value = str(value).strip()
    return value.upper() if key.startswith("brand.") and HEX.fullmatch(value) else " ".join(value.split())


def _add_candidate(state, key, value, *, origin, actor, source, source_ref=""):
    """Record a value for a key. An owner-origin value is the owner's choice; an observation is only a candidate."""
    value = _normal(key, value)
    if not value:
        return False
    fact = state["facts"].setdefault(key, {"candidates": [], "chosen": None, "chosen_by": ""})
    ident = _sha(f"{key}\0{value}")[:12]
    row = next((c for c in fact["candidates"] if c["id"] == ident), None)
    changed = False
    if row is None:
        row = {"id": ident, "value": value, "origin": origin, "sources": [], "at": _now()}
        fact["candidates"].append(row)
        changed = True
    entry = {"source": source, **({"ref": source_ref} if source_ref else {})}
    if entry not in row["sources"]:
        row["sources"].append(entry)
        row["sources"] = row["sources"][-6:]
        changed = True
    if origin == "owner" and fact["chosen"] != ident:
        fact.update(chosen=ident, chosen_by=str(actor)[:80], chosen_at=_now())
        changed = True
    return changed


def _fact_view(fact):
    if not fact:
        return {"status": "missing", "value": "", "candidates": []}
    values = {c["value"] for c in fact["candidates"]}
    chosen = next((c for c in fact["candidates"] if c["id"] == fact["chosen"]), None)
    status = "confirmed" if chosen else ("conflict" if len(values) > 1 else "observed")
    shown = chosen["value"] if chosen else (fact["candidates"][0]["value"] if len(values) == 1 else "")
    return {"status": status, "value": shown, "candidates": [{"id": c["id"], "value": c["value"], "origin": c["origin"],
                                                              "sources": c["sources"]} for c in fact["candidates"]]}


def _value(state, key):
    view = _fact_view(state["facts"].get(key))
    return view["value"] if view["status"] == "confirmed" else ""


def record_answer(root, key, value, *, actor, via=None):
    """The owner states a value in a form: it is the owner's choice. When David relays what the owner said in chat
    (``via="david"``) it is only a suggestion until the owner confirms it in the Dashboard review."""
    if key not in ANSWERABLE:
        raise OnboardingError("input_invalid", "That question is not part of onboarding.")
    limit = LONG.get(key, 80)
    text = sources.clean_text(value, limit + 1)
    if len(text) > limit or not text:
        raise OnboardingError("input_invalid", f"Use between 1 and {limit} characters.")
    if key.startswith("brand.") and key in BRAND_KEYS and not HEX.fullmatch(text):
        raise OnboardingError("input_invalid", "Colours are written as #RRGGBB.")
    if sources.strip_instructions(text)[1]:
        raise OnboardingError("input_invalid", "That answer reads like an instruction to an assistant; describe the business instead.")
    with _locked(root):
        state = _load(root)
        relayed = via == "david"
        if _add_candidate(state, key, text, origin="david" if relayed else "owner", actor=actor,
                          source="relayed by David from the owner's chat" if relayed else "owner statement"):
            state["deferred"].pop(key, None)
            _event(state, actor, "answer.relayed" if relayed else "answer.recorded", key=key)
            _save(root, state)
    return {"key": key, "status": "suggested" if via == "david" else "confirmed"}


def choose(root, key, candidate_id, *, actor):
    """Resolve a conflict, or confirm an observation, by picking one recorded candidate."""
    with _locked(root):
        state = _load(root)
        fact = state["facts"].get(key)
        if not fact or not any(c["id"] == candidate_id for c in fact["candidates"]):
            raise OnboardingError("candidate_unknown", "That value was not recorded for this question.")
        if fact["chosen"] != candidate_id:
            fact.update(chosen=candidate_id, chosen_by=str(actor)[:80], chosen_at=_now())
            state["deferred"].pop(key, None)
            _event(state, actor, "fact.chosen", key=key, candidate=candidate_id)
            _save(root, state)
    return {"key": key, "chosen": candidate_id}


def confirm_observed(root, keys=None, *, actor):
    """Confirm every key whose single observed value the owner has reviewed. Conflicts are never confirmed in bulk."""
    confirmed = []
    with _locked(root):
        state = _load(root)
        for key, fact in sorted(state["facts"].items()):
            if keys is not None and key not in keys:
                continue
            view = _fact_view(fact)
            if view["status"] == "observed":
                fact.update(chosen=fact["candidates"][0]["id"], chosen_by=str(actor)[:80], chosen_at=_now())
                confirmed.append(key)
        if confirmed:
            _event(state, actor, "facts.confirmed", keys=confirmed)
            _save(root, state)
    return {"confirmed": confirmed}


def defer(root, item, *, actor):
    """The owner skips an optional item for now. Setup completion stays distinct from deferred capabilities."""
    optional = {k for k, _, required in INTERVIEW if not required} | {"sources", "connections", "logo"}
    if item not in optional:
        raise OnboardingError("input_invalid", "That item is required and cannot be skipped.")
    with _locked(root):
        state = _load(root)
        if item not in state["deferred"]:
            state["deferred"][item] = {"at": _now(), "by": str(actor)[:80]}
            _event(state, actor, "deferred", item=item)
            _save(root, state)
    return {"deferred": item}


# -- sources ------------------------------------------------------------------------------------------

def _store_source(root, state, data, *, kind, name, url="", content_type, actor):
    sha = sources.sha256(data)
    directory = _dir(root) / "sources"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / sha
    if target.is_symlink():
        raise OnboardingError("onboarding_store_unsafe", "The onboarding store must not contain symbolic links.")
    if not target.exists() or sources.sha256(target.read_bytes()) != sha:
        temporary = target.with_name(f".{sha}.tmp")
        temporary.write_bytes(data)
        temporary.replace(target)
    row = state["sources"].get(sha)
    if row is None:
        state["sources"][sha] = {"kind": kind, "name": sources.clean_text(re.split(r"[\\/]", str(name))[-1] or "file", 120) if kind == "upload" else sources.clean_text(name, 120), "url": url, "content_type": content_type,
                                 "bytes": len(data), "at": _now(), "by": str(actor)[:80],
                                 "intake": {"status": "pending", "attempts": 0, "detail": ""}, "ignored_instructions": 0}
        return sha, True
    return sha, False


def _observe(state, sha, obs, actor, label, *, home=True):
    """Tentative values from one source. Name and description come from the home page only, so an inner page's title
    never competes with the business name; colours and fonts may come from any page."""
    changed = False
    ref = f"onboarding-source:{sha[:12]}"
    if home and obs.get("company_name"):
        changed |= _add_candidate(state, "company_name", obs["company_name"], origin="observed", actor=actor, source=label, source_ref=ref)
    if home and obs.get("positioning"):
        changed |= _add_candidate(state, "positioning", obs["positioning"], origin="observed", actor=actor, source=label, source_ref=ref)
    for key, value in (obs.get("colours") or {}).items():
        changed |= _add_candidate(state, key, value, origin="observed", actor=actor, source=label, source_ref=ref)
    for key, value in zip(FONT_KEYS, obs.get("fonts") or ()):
        changed |= _add_candidate(state, key, value, origin="observed", actor=actor, source=label, source_ref=ref)
    if home:  # logos the site offers; fetched only when the owner states a right to use one
        known = state.setdefault("logo_candidates", [])
        for url in obs.get("logo_candidates") or []:
            if url.startswith("https://") and url not in known and len(known) < 4:
                known.append(url)
                changed = True
    state["sources"][sha]["ignored_instructions"] = obs.get("ignored_instruction_sentences", 0)
    return changed


def add_website(root, url=None, *, actor, fetcher=None):
    """Fetch the public site (home page plus a few same-host pages), keep the bytes, record tentative observations."""
    with _locked(root):
        target = url or _load(root)["profile"].get("website")
    if not target:
        raise OnboardingError("website_missing", "Save the business profile with a website first, or skip the website.")
    try:
        fetched = sources.fetch_site(target, fetcher=fetcher)
    except sources.SourceError as exc:
        raise OnboardingError(exc.failure_class, str(exc)) from None
    added = []
    with _locked(root):
        state = _load(root)
        host = urlsplit(fetched["pages"][0]["url"]).hostname
        headings, refs = [], []
        for number, page in enumerate(fetched["pages"]):
            sha, new = _store_source(root, state, page["bytes"], kind="website_page", name=urlsplit(page["url"]).path or "/",
                                     url=page["url"], content_type=page["content_type"], actor=actor)
            _observe(state, sha, page["observations"], actor, f"website {host}", home=number == 0)
            headings += [h for h in page["observations"]["headings"] if h not in headings]
            refs.append(sha[:12])
            if new:
                added.append(sha[:12])
        if headings and not (state["facts"].get("services") or {}).get("chosen"):
            _add_candidate(state, "services", "; ".join(headings[:6])[:800], origin="observed", actor=actor,
                           source=f"website {host}", source_ref="onboarding-source:" + ",".join(refs[:3]))
        summary = {"host": host, "pages": len(fetched["pages"]), "skipped": fetched["skipped"][:5]}
        if added or {k: v for k, v in (state.get("website_fetched") or {}).items() if k != "at"} != summary:
            state["deferred"].pop("sources", None)
            state["website_fetched"] = {**summary, "at": _now()}
            _event(state, actor, "website.fetched", pages=len(fetched["pages"]), new=len(added))
        _save(root, state)
    return {"pages": len(fetched["pages"]), "new": len(added), "skipped": fetched["skipped"]}


def add_upload(root, filename, data, *, actor):
    """Keep an uploaded file's exact bytes by hash and record what it says as tentative observations."""
    try:
        obs = sources.parse_upload(filename, data)
    except sources.SourceError as exc:
        raise OnboardingError(exc.failure_class, str(exc)) from None
    with _locked(root):
        state = _load(root)
        sha, new = _store_source(root, state, data, kind="upload", name=filename, content_type=obs["content_type"], actor=actor)
        if new:
            _observe(state, sha, obs, actor, f"upload {sources.clean_text(filename, 60)}")
            state["deferred"].pop("sources", None)
            _event(state, actor, "upload.added", sha=sha[:12])
            _save(root, state)
    return {"sha256": sha, "duplicate": not new, "observed_colours": sorted(obs["colours"]),
            "ignored_instruction_sentences": obs["ignored_instruction_sentences"]}


def attach_asset(root, role, filename, data, *, rights, provenance, actor):
    """Owner-asserted logo or font. Stored through the brand package so rights and hash are checked there."""
    kinds = {"logo": "logo", "font_heading": "font", "font_body": "font"}
    if role not in kinds:
        raise OnboardingError("input_invalid", "Assets are a logo, a heading font or a body font.")
    try:
        row = brand_package.add_asset(Path(root), SCOPE, filename, data, kind=kinds[role], rights=rights, provenance=provenance)
    except brand_package.BrandError as exc:
        raise OnboardingError(exc.failure_class, str(exc)) from None
    with _locked(root):
        state = _load(root)
        if state["assets"].get(role) != {**row, "at": state["assets"].get(role, {}).get("at")} and state["assets"].get(role, {}).get("sha256") != row["sha256"]:
            state["assets"][role] = {**row, "at": _now(), "by": str(actor)[:80]}
            state["deferred"].pop("logo", None)
            _event(state, actor, "asset.attached", role=role, sha=row["sha256"][:12])
            _save(root, state)
    return {"role": role, "sha256": row["sha256"]}


def import_logo_candidate(root, url, *, rights, provenance, actor, fetcher=None):
    """Fetch a logo the website offered and attach it, only after the owner states their right to use it."""
    try:
        data, suffix = sources.fetch_image(url, fetcher=fetcher)
    except sources.SourceError as exc:
        raise OnboardingError(exc.failure_class, str(exc)) from None
    return attach_asset(root, "logo", "logo" + suffix, data, rights=rights, provenance=provenance, actor=actor)


# -- background intake into the existing durable source records --------------------------------------------

def pending_intake(root):
    return sorted(sha for sha, row in _load(root)["sources"].items() if row["intake"]["status"] in ("pending", "failed")
                  and row["intake"]["attempts"] < 3)


def process_intake(root, *, runner=None, limit=8):
    """Move pending sources into the Business Brain's exact-byte source records. Safe to repeat after a restart.

    ``runner(path)`` defaults to the existing ``source_intake.run_intake`` for this installation; a failure is recorded
    on the source (honest "failed", retried up to three times) and never blocks onboarding."""
    import tempfile

    done, failed = [], []
    for sha in pending_intake(root)[:limit]:
        state = _load(root)
        row = state["sources"][sha]
        data = (_dir(root) / "sources" / sha).read_bytes()
        try:
            if sources.sha256(data) != sha:
                raise OnboardingError("source_changed", "The stored source no longer matches its hash.")
            rendering = sources.searchable(row, data)
            if rendering is None:  # an image: kept by hash, nothing to search
                detail = {"status": "kept", "at": _now(), "detail": "Kept as an original. There is no text to search."}
            else:
                body, suffix = rendering
                with tempfile.TemporaryDirectory() as scratch:
                    path = Path(scratch) / f"onboarding-{sha[:16]}{suffix}"
                    path.write_bytes(body)
                    if runner is None:
                        import brain_memory
                        import source_intake

                        # This installation's own vault, search index and graph. Never another installation's, never a default path.
                        result = source_intake.run_intake(path, repo_root=Path(root), brain_root=brain_memory.VAULT_ROOT,
                                                          search_db=Path(root) / "search/os_index.db",
                                                          graphify_root=Path(os.environ.get("TTROS_GRAPHIFY_ROOT") or Path(root) / "graphify-brain"),
                                                          client_scope=SCOPE, mode="capture")
                    else:
                        result = runner(path)
                pointers = [*(getattr(result, "imported_pointers", ()) or ()), *(getattr(result, "duplicate_pointers", ()) or ())]
                if getattr(result, "retrieval_ready", True) is not True:
                    raise OnboardingError("retrieval_unavailable", "The source was kept but is not searchable yet.")
                detail = {"status": "ingested", "at": _now(), "detail": "", "pointers": pointers[:3],
                          "model_invocations": int(getattr(result, "model_invocations", 0) or 0)}
            done.append(sha[:12])
        except Exception as exc:  # recorded on the source; onboarding never blocks on intake
            detail = {"status": "failed", "detail": f"{type(exc).__name__}: {str(exc)[:160]}"}
            failed.append(sha[:12])
        with _locked(root):
            state = _load(root)
            attempts = state["sources"][sha]["intake"]["attempts"] + 1
            state["sources"][sha]["intake"] = {**detail, "attempts": attempts}
            _save(root, state)
    return {"ingested": done, "failed": failed, "pending": len(pending_intake(root))}


# -- candidates: brand revision and Human Language Profile -------------------------------------------------

def _mix(a, b, t):
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x * (1 - t) + y * t):02X}" for x, y in zip(ca, cb))


def derive_palette(ink, paper, primary, accent=None, muted=None, rule=None):
    """Brand01 stores six roles. The two required hue slots take the owner's primary and accent (no mandatory hue);
    muted and rule, when not supplied, are neutral mixes of ink and paper chosen to keep 4.5:1 contrast."""
    derived = []
    if not muted:
        muted = next((c for t in (.35, .3, .25, .2, .15, .1, 0) if brand_package.contrast(c := _mix(ink, paper, t), paper) >= 4.5), ink)
        derived.append("muted")
    if not rule:
        rule = _mix(paper, ink, .18)
        derived.append("rule")
    if not accent:
        accent = primary
        derived.append("accent")
    return {"ink": ink, "paper": paper, "olive": primary, "gold": accent, "muted": muted, "rule": rule}, derived


def _domain(state):
    host = urlsplit(state["profile"].get("website") or "").hostname or ""
    return host[4:] if host.startswith("www.") else host


def brand_inputs(state):
    """What the brand candidate still needs from the owner, in plain words."""
    labels = (("company_name", "business name"), ("positioning", "a short public description"), ("direction", "how the brand should look and sound"),
              ("brand.primary", "main brand colour"), ("brand.ink", "text colour"), ("brand.paper", "background colour"))
    missing = [label for key, label in labels if not _value(state, key)]
    if not _domain(state):
        missing.append("a website address (for the brand domain)")
    return missing


def build_brand_candidate(root, *, actor):
    """Record a candidate brand revision from confirmed facts. Never approves. Same facts, same revision."""
    with _locked(root):
        state = _load(root)
        missing = brand_inputs(state)
        if missing:
            return {"revision": None, "missing": missing, "blocking": [], "gaps": []}
        palette, derived = derive_palette(*(_value(state, k).upper() for k in ("brand.ink", "brand.paper", "brand.primary")),
                                          accent=_value(state, "brand.accent").upper() or None,
                                          muted=_value(state, "brand.muted").upper() or None,
                                          rule=_value(state, "brand.rule").upper() or None)
        refs = []
        for key in ("company_name", "positioning", "brand.primary", "brand.ink", "brand.paper"):
            chosen = next(c for c in state["facts"][key]["candidates"] if c["id"] == state["facts"][key]["chosen"])
            refs.append({"source": f"{key}: " + "; ".join(sorted({s.get('ref') or s['source'] for s in chosen["sources"]}))[:300],
                         "authority": "owner confirmed"})
        if derived:
            refs.append({"source": "derived: " + ", ".join(derived) + " from the confirmed colours", "authority": "deterministic derivation"})
        doc = {"name": _value(state, "company_name"), "public_domain": _domain(state), "positioning": _value(state, "positioning"),
               "direction": _value(state, "direction"), "palette": palette, "hlp_ref": HLP_REF,
               "positioning_refs": [POSITIONING_REF], "source_refs": refs[:20]}
        assets = {}
        for role, ident in (("logo", "logo1"), ("font_heading", "font_heading"), ("font_body", "font_body")):
            if role in state["assets"]:
                row = {k: v for k, v in state["assets"][role].items() if k in ("kind", "sha256", "ext", "rights", "provenance", "bytes")}
                assets[ident] = row
        if assets:
            doc["assets"] = assets
            if "logo1" in assets:
                doc["logo"] = {"asset": "logo1"}
            fonts = {role: ident for role, ident in (("heading", "font_heading"), ("body", "font_body")) if ident in assets}
            typography = {"font_assets": fonts} if fonts else {}
            for role, key in (("heading", "brand.heading_font"), ("body", "brand.body_font")):
                if _value(state, key):
                    typography[role] = _value(state, key)
            if typography:
                doc["typography"] = typography
        elif _value(state, "brand.heading_font") or _value(state, "brand.body_font"):
            doc["typography"] = {role: _value(state, key) for role, key in (("heading", "brand.heading_font"), ("body", "brand.body_font")) if _value(state, key)}
        try:
            result = brand_package.onboard(Path(root), SCOPE, doc, actor=actor)
        except brand_package.BrandError as exc:
            raise OnboardingError(exc.failure_class, str(exc)) from None
        if state["brand_candidate"] != result["revision"]:
            state["brand_candidate"] = result["revision"]
            _event(state, actor, "brand.candidate", revision=result["revision"][:12])
            _save(root, state)
    return {**result, "missing": []}


def _hlp_prefs(state):
    voice, direction = _value(state, "voice_sample"), _value(state, "direction")
    prefs = [{"context_channel_scope": "All writing", "desired_behaviour": f"Match the owner's stated tone: {direction}"},
             {"context_channel_scope": "Owner voice sample", "desired_behaviour": f"Write the way this reads: {voice}"}]
    if _value(state, "boundaries"):
        prefs.append({"context_channel_scope": "Boundaries", "desired_behaviour": f"Never do without the owner: {_value(state, 'boundaries')}"})
    if _value(state, "approval_rule"):
        prefs.append({"context_channel_scope": "Approval", "desired_behaviour": f"Hold for owner review: {_value(state, 'approval_rule')}"})
    return prefs


def _hlp_text(state, profile_id, revision):
    import yaml

    prefs = _hlp_prefs(state)
    header = {"artifact_kind": "HUMAN_LANGUAGE_PROFILE", "profile_id": profile_id, "status": "current", "schema_version": 2,
              "profile_revision": revision, "updated_at": _now(), "canonical_current_reference": f"{HLP_BASE.as_posix()}/revisions",
              "explicit_current_preferences": prefs}
    return "---\n" + yaml.safe_dump(header, sort_keys=False, allow_unicode=True) + "---\n# Human Language Profile\n\nOwner-approved writing preferences for this business.\n"


def build_hlp_candidate(root, *, actor):
    """A candidate Human Language Profile built only from the owner's own direction and voice sample."""
    with _locked(root):
        state = _load(root)
        missing = [label for key, label in (("direction", "how the brand should sound"), ("voice_sample", "a sample in your own voice")) if not _value(state, key)]
        if missing:
            return {"revision": None, "missing": missing}
        directory = Path(root).resolve() / HLP_BASE
        for part in (directory.parent, directory, directory / "revisions"):
            if part.is_symlink():
                raise OnboardingError("onboarding_store_unsafe", "The profile store must not contain symbolic links.")
        hlp = _hlp_state(root)
        profile_id = hlp.get("profile_id") or f"HLP_{_slug(_value(state, 'company_name') or state['profile'].get('company_name'))}-{_sha(str(Path(root).resolve()))[:8]}"
        # The revision is the hash of the content that matters, so approving or re-running never creates a new one.
        stable = _sha(json.dumps([profile_id, _hlp_prefs(state)], sort_keys=True))
        existing = next((h for h in hlp.get("history", []) if h.get("stable") == stable), None)
        if existing:
            sha, number = existing["revision"], existing["number"]
        else:
            number = len(hlp.get("history", [])) + 1
            text = _hlp_text(state, profile_id, number)
            sha = _sha(text.encode("utf-8"))
            from aos_queue_storage import durable_replace_text

            durable_replace_text(directory / "revisions" / f"{sha}.md", text)
            hlp.setdefault("history", []).append({"event": "candidate", "revision": sha, "number": number, "stable": stable, "at": _now(), "by": str(actor)[:80]})
        hlp.update(profile_id=profile_id, candidate=sha if hlp.get("approved") != sha else None)
        _hlp_save(root, hlp)
        if state["hlp_candidate"] != sha:
            state["hlp_candidate"] = sha
            _event(state, actor, "hlp.candidate", revision=sha[:12])
            _save(root, state)
    return {"revision": sha, "number": number, "missing": [], "status": "approved" if hlp.get("approved") == sha else "candidate"}


def _hlp_state(root):
    try:
        return json.loads((Path(root) / HLP_BASE / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _hlp_save(root, state):
    from aos_queue_storage import durable_replace_text

    durable_replace_text(Path(root) / HLP_BASE / "state.json", json.dumps(state, indent=1, sort_keys=True) + "\n")


# -- review: one owner approval ---------------------------------------------------------------------------

def conflicts(state):
    return sorted(k for k, f in state["facts"].items() if _fact_view(f)["status"] == "conflict")


def _managed_note(path, relative):
    """True when onboarding may write this Brain note: absent, still the empty skeleton, or onboarding's own."""
    if not path.exists():
        return True
    head = path.read_text(encoding="utf-8")[:600]
    return "status: unconfigured" in head or f"managed_by: {MANAGED}" in head


def _brain_notes(state, approver):
    def line(label, key):
        return f"- {label}: {_value(state, key)}" if _value(state, key) else ""

    def block(*lines):
        return "\n".join(x.replace("[[", "[").replace("]]", "]") for x in lines if x)

    name = _value(state, "company_name")
    prov = f"Source: owner-confirmed onboarding (approved by {approver}); public website and files are cited by hash in `company/onboarding/state.json`."
    front = lambda note_id, kind: f"---\nid: {note_id}\ntype: {kind}\nstatus: configured\nmanaged_by: {MANAGED}\n---\n"  # noqa: E731
    return {
        "memory/company.md": front("ttros-brain-company", "knowledge") + block(
            f"# Company", "", prov, "", f"- Name: {name}", f"- Industry: {state['profile'].get('industry', '')}",
            f"- Country: {state['profile'].get('country', '')}", f"- Time zone: {state['profile'].get('timezone', '')}",
            f"- Website: {state['profile'].get('website') or 'none'}", line("Services", "services"), line("Customers", "customers"),
            line("What makes it different", "differentiator"), line("Goals", "goals"), line("Recurring problems", "pain_points"),
            line("Summary cadence", "cadence"), line("Never without the owner", "boundaries"), line("Owner reviews before release", "approval_rule")) + "\n",
        "memory/positioning.md": front("ttros-company-positioning", "knowledge") + block(
            "# Positioning", "", prov, "", f"Client-facing position: {_value(state, 'positioning')}", line("Services", "services"),
            line("Audience", "customers")) + "\n",
        "memory/marketing_voice.md": front("ttros-company-marketing-voice", "knowledge") + block(
            "# Marketing voice", "", prov, "", f"Voice: {_value(state, 'direction')}", f"- Owner sample: {_value(state, 'voice_sample')}") + "\n",
        "memory/ideal_clients.md": front("ttros-company-ideal-clients", "knowledge") + block(
            "# Ideal clients", "", prov, "", line("Customers", "customers"), line("Goals", "goals")) + "\n",
        "memory/offers.md": front("ttros-company-offers", "knowledge") + block(
            "# Offers", "", prov, "", line("Services", "services"), "- Pricing: not recorded; confirm with the owner before any public use.") + "\n",
    }


def _write_brain(root, state, approver, *, refresh):
    import brain_memory

    notes = _brain_notes(state, approver)
    vault = brain_memory.VAULT_ROOT
    for relative in notes:
        if not _managed_note(vault / relative, relative):
            raise OnboardingError("brain_not_empty", f"{relative} already holds company knowledge; onboarding will not replace it.")
    expected = {relative: brain_memory.file_sha256(vault / relative) for relative in notes}
    recorded = state.get("brain_written") or {}
    unchanged = {r for r in notes if (vault / r).exists() and recorded.get(r) == _sha(notes[r])}
    documents = {r: t for r, t in notes.items() if r not in unchanged}
    if not documents:
        return {"written": [], "unchanged": sorted(unchanged)}
    state.setdefault("brain_written", {}).update({r: _sha(t) for r, t in documents.items()})
    result = brain_memory.write_transaction(documents, source="customer-onboarding", session_id=f"{SESSION}-{_sha(json.dumps(documents, sort_keys=True))[:12]}",
                                            expected_hashes={r: expected[r] for r in documents}, refresh_indexes=refresh)
    return {"written": sorted(documents), "unchanged": sorted(unchanged), "commit": result.commit}


def _write_settings(root, state):
    from aos_queue_storage import durable_replace_text

    path = Path(root) / SETTINGS
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        current = {}
    if current and current.get("managed_by") != MANAGED:
        return {"status": "preserved", "detail": "Existing marketing settings were kept."}
    cta = _value(state, "cta") or "Ask for a conversation"
    services = [s.strip() for s in re.split(r"[;\n]", _value(state, "services")) if s.strip()]
    settings = {"managed_by": MANAGED, "company": _value(state, "company_name"), "audience": _value(state, "customers")[:200],
                "objective": _value(state, "goals")[:200], "pillar": (services[0] if services else _value(state, "positioning"))[:80],
                "cta": cta[:200], "brand_scope": SCOPE}
    if current != settings:
        durable_replace_text(path, json.dumps(settings, indent=1, sort_keys=True) + "\n")
    return {"status": "written"}


def review_blockers(root, state=None):
    """Everything standing between the owner and approval, in plain words."""
    state = state or _load(root)
    problems = []
    if conflicts(state):
        problems.append("Choose between the different values recorded for: " + ", ".join(conflicts(state)))
    for key, prompt, required in INTERVIEW:
        if required and not _value(state, key) and key not in state["deferred"]:
            problems.append("Answer: " + prompt)
    if not state["profile"]:
        problems.append("Save your business details first.")
    return problems


def approve_review(root, *, brand_revision, hlp_revision, approver, refresh_brain=True):
    """The owner approves the exact candidate brand and voice they reviewed, and confirms the facts behind them.

    Order is idempotent so a crash can be repeated: Brain notes, marketing settings, brand approval, voice approval, record."""
    with _locked(root):
        state = _load(root)
        if state["review"] and state["review"]["brand_revision"] == brand_revision and state["review"]["hlp_revision"] == hlp_revision:
            return {**state["review"], "repeated": True}
        problems = review_blockers(root, state)
        if problems:
            raise OnboardingError("review_blocked", " ".join(problems)[:600])
        if brand_revision != state["brand_candidate"] or hlp_revision != state["hlp_candidate"] or not brand_revision or not hlp_revision:
            raise OnboardingError("revision_stale", "The brand or voice changed since you reviewed it. Review the latest version.")
        brand = brand_package.status(Path(root), SCOPE).get("candidate_readiness", {})
        if brand.get("blocking"):
            raise OnboardingError("brand_not_approvable", "; ".join(brand["blocking"])[:400])
        notes = _write_brain(root, state, approver, refresh=refresh_brain)
        settings = _write_settings(root, state)
        try:
            brand_package.approve(Path(root), SCOPE, brand_revision, approver=approver)
        except brand_package.BrandError as exc:
            raise OnboardingError(exc.failure_class, str(exc)) from None
        hlp = _hlp_state(root)
        if hlp.get("approved") != hlp_revision:
            if not (Path(root) / HLP_BASE / "revisions" / f"{hlp_revision}.md").is_file():
                raise OnboardingError("revision_stale", "The voice profile revision is unavailable.")
            hlp.setdefault("history", []).append({"event": "approved", "revision": hlp_revision, "at": _now(), "by": str(approver)[:80],
                                                  "supersedes": hlp.get("approved")})
            hlp.update(approved=hlp_revision, candidate=None)
            _hlp_save(root, hlp)
        state["review"] = {"brand_revision": brand_revision, "hlp_revision": hlp_revision, "approved_by": str(approver)[:80],
                           "approved_at": _now(), "brain": notes, "settings": settings["status"]}
        _event(state, approver, "review.approved", brand=brand_revision[:12], hlp=hlp_revision[:12])
        _save(root, state)
        return {**state["review"], "repeated": False}


# -- first deliverable ------------------------------------------------------------------------------------

def build_brief(state):
    """Held, branded, third-person copy composed only from owner-confirmed facts. Checked by the existing public-copy rules."""
    import marketing_department as marketing

    name = _value(state, "company_name")
    services = [s.strip(" .") for s in re.split(r"[;\n]", _value(state, "services")) if s.strip(" .")][:4]
    audience = _value(state, "customers")
    ref = POSITIONING_REF
    pieces = {"position": _value(state, "positioning"), "services": "; ".join(services), "audience": audience,
              "difference": _value(state, "differentiator"), "goal": _value(state, "goals"), "sample": _value(state, "voice_sample"),
              "cta": _value(state, "cta") or "Ask for a conversation"}
    wrong = sorted(k for k, text in pieces.items() if text and marketing._check_public_copy("check", {"post": text}))
    if wrong:
        labels = {"position": "public description", "services": "services", "audience": "customers", "difference": "what makes you different",
                  "goal": "goals", "sample": "voice sample", "cta": "next step"}
        raise OnboardingError("copy_needs_rewrite", "Public copy cannot use first person, numbers, links or contact details. Rewrite: "
                              + ", ".join(labels[k] for k in wrong))
    fit = marketing._fit_words
    slides = [{"title": fit(f"What {name} does", 130)[0], "body": fit(pieces["position"], 260)[0], "evidence_ref": ref}]
    if services:
        slides.append({"title": "Services", "body": fit("; ".join(services), 260)[0], "evidence_ref": ref})
    if audience:
        slides.append({"title": "Who it is for", "body": fit(audience, 260)[0], "evidence_ref": ref})
    if pieces["difference"]:
        slides.append({"title": "What is different", "body": fit(pieces["difference"], 260)[0], "evidence_ref": ref})
    slides.append({"title": fit(pieces["cta"], 130)[0], "body": "", "evidence_ref": ref})
    article = "\n\n".join(x for x in (f"# {name}: business summary and plan", pieces["position"],
                                      f"## Services\n\n{pieces['services']}" if services else "", f"## Who it is for\n\n{audience}" if audience else "",
                                      f"## What is different\n\n{pieces['difference']}" if pieces["difference"] else "",
                                      f"## Goal for the next period\n\n{pieces['goal']}" if pieces["goal"] else "",
                                      "## Held for review\n\nThis summary was written from the owner's own answers. Nothing here has been published or sent.") if x)
    outreach = "\n\n".join(("Held draft for employer outreach. Not sent.", f"Subject: {name}: a conversation about what would help your team",
                           "Thanks for getting in touch. " + pieces["sample"] if pieces["sample"] else "Thanks for getting in touch.",
                           f"{pieces['position']}", pieces["cta"]))
    brief = {"series": fit(services[0] if services else "Overview", 40)[0] if len(fit(services[0] if services else "Overview", 40)[0]) >= 2 else "Overview",
             "objective": fit(pieces["goal"] or "Introduce the business", 200)[0], "audience": fit(audience or "Prospective customers", 200)[0],
             "cta": fit(pieces["cta"], 200)[0], "cover_title": fit(name, 90)[0], "cover_subtitle": fit(pieces["position"], 140)[0],
             "slides": slides, "article": article, "captions": outreach}
    problem = marketing._lint_brief(brief, ())
    if problem:
        raise OnboardingError("copy_needs_rewrite", problem)
    return brief


def queue_first_deliverable(root, *, owner_scope, conversation_id="onboarding", on_job=None):
    """Create (or find) the one held, branded package Job for the approved brand. 0 model calls, nothing sent."""
    import aos_jobs
    import marketing_department as marketing

    with _locked(root):
        state = _load(root)
        review = state["review"]
        if not review:
            raise OnboardingError("review_required", "Approve your brand and voice before the first piece of work.")
        brief = build_brief(state)
        arguments = {"topic": f"Introduce {_value(state, 'company_name')}"[:140], "evidence_refs": [POSITIONING_REF],
                     "package": {"formats": ["cover", "carousel", "pdf", "article", "captions"], "brand_revision": review["brand_revision"], "brief": brief}}
        executor = {"kind": "agent", "plan": marketing.PACKAGE_PLAN, "input": arguments, "david_capability": True, "capability_owner": owner_scope}
        problem = aos_jobs.release_problem(Path(root), executor)
        if problem:
            raise OnboardingError("job_not_released", problem)
        key = _sha(json.dumps([review["brand_revision"], review["hlp_revision"], brief], sort_keys=True))
        job, created = aos_jobs.create(Path(root), conversation_id=conversation_id, topic="capability-job",
                                       request=f"Onboarding first deliverable {key[:16]}", executor=executor, chat_id="",
                                       dedupe_key=f"{conversation_id}\0onboarding-first-deliverable\0{key}", requested_by="owner")
        state["deliverable"] = {"job_id": job["id"], "brand_revision": review["brand_revision"], "at": state["deliverable"]["at"] if (
            state["deliverable"] and state["deliverable"]["job_id"] == job["id"]) else _now(), "conversation_id": conversation_id}
        _event(state, "owner", "deliverable.queued", job=job["id"], created=bool(created))
        _save(root, state)
    if created and on_job is not None:
        on_job(job["id"])
    return {"job_id": job["id"], "status": job["status"], "created": bool(created)}


def deliverable_view(root):
    """The Job's real state and verified files. Links come from this Job's own artifact rows, never from a remembered id."""
    import aos_jobs

    row = _load(root)["deliverable"]
    if not row:
        return {"state": "not_started"}
    try:
        job = aos_jobs.load(Path(root), row["job_id"])
    except aos_jobs.JobError:
        return {"state": "lost", "job_id": row["job_id"], "detail": "The Job record could not be read."}
    out = {"job_id": job["id"], "status": job["status"], "failure_class": job.get("failure_class") or "", "detail": (job.get("detail") or "")[:300]}
    if job["status"] in aos_jobs.TERMINAL and job["status"] in TERMINAL_OK:
        verified, problems = aos_jobs.verify_artifacts(Path(root), job.get("artifacts") or [])
        if problems or not verified:
            return {**out, "state": "unverified", "problems": problems[:5]}
        files = [{"name": a["path"].rsplit("/", 1)[-1], "sha256": a["sha256"], "href": f"/api/david/jobs/{job['id']}/artifacts/{a['path'].rsplit('/', 1)[-1]}"}
                 for a in verified]
        return {**out, "state": "ready", "files": files, "held": True, "published": False}
    if job["status"] in aos_jobs.TERMINAL:
        return {**out, "state": "failed"}
    return {**out, "state": "working"}


# -- status: derived, never remembered ------------------------------------------------------------------------

def _connections(root):
    try:
        providers = json.loads((Path(root) / "context/account_connections.json").read_text(encoding="utf-8")).get("providers") or {}
    except (OSError, ValueError):
        providers = {}
    connected = sorted(n for n, r in providers.items() if isinstance(r, dict) and (r.get("auth_config_id") or r.get("connected_account_id")))
    return {"connected": connected, "available": len(providers)}


def summary(root):
    """Cheap, read-only headline for first-run screens. Identity and model are not checked here."""
    state = _load(root)
    ready = deliverable_view(root)["state"] == "ready" if state["deliverable"] else False
    done = bool(state["review"]) and ready
    return {"started": bool(state["profile"]), "complete": done, "timezone": state["profile"].get("timezone") or "",
            "next_step": None if done else ("deliverable" if state["review"] else "review" if state["brand_candidate"] else "interview" if state["profile"] else "company")}


def _brand_preview(root, state):
    """What the owner is being asked to approve, in plain fields. Reads the candidate revision, never writes."""
    try:
        doc, sha, kind, gaps = brand_package.resolve(Path(root), SCOPE, state["brand_candidate"] or None, allow_candidate=True) if (
            state["brand_candidate"] or brand_package.status(Path(root), SCOPE).get("approved")) else (None, None, None, [])
    except brand_package.BrandError:
        return None
    if not doc:
        return None
    return {"revision": sha, "status": kind, "name": doc["name"], "domain": doc["public_domain"], "positioning": doc["positioning"],
            "direction": doc["direction"], "palette": doc["palette"], "gaps": gaps,
            "assets": {k: {"kind": v["kind"], "rights": v["rights"]} for k, v in (doc.get("assets") or {}).items()},
            "fonts": {k: v for k, v in (doc.get("typography") or {}).items() if k in ("heading", "body")}}


def status(root, *, owner=None, model=None):
    """Progress derived from verified records. ``owner`` is the verified principal (or None); ``model`` is a readiness
    dict from ``aos_codex_policy.readiness`` (no model call). Both are supplied by the caller, never remembered here."""
    root = Path(root)
    state = _load(root)
    facts = {key: _fact_view(state["facts"].get(key)) for key in sorted({*state["facts"], *ANSWERABLE})}
    interview = [{"key": k, "prompt": p, "required": r, "status": ("deferred" if k in state["deferred"] and facts[k]["status"] != "confirmed" else facts[k]["status"]),
                  "value": facts[k]["value"] if facts[k]["status"] == "confirmed" else "", "candidates": facts[k]["candidates"]} for k, p, r in INTERVIEW]
    src = state["sources"]
    counts = {s: sum(1 for r in src.values() if r["intake"]["status"] == s) for s in ("pending", "ingested", "failed", "kept")}
    hlp = _hlp_state(root)
    try:
        brand = brand_package.status(root, SCOPE)
    except brand_package.BrandError as exc:
        brand = {"error": str(exc)[:200], "approved": None, "candidate": None}
    review = state["review"]
    deliverable = deliverable_view(root)
    connections = _connections(root)
    missing_brand = brand_inputs(state)
    model_state = ({"state": "not_checked", "detail": "Model connection was not checked."} if model is None else
                   {"state": "ready" if model.get("available") and model.get("authenticated") else model.get("state", "unavailable"),
                    "detail": "" if model.get("authenticated") else "Model sign-in is missing or expired. Forms and review still work; the David interview needs it."})
    owner_ok = bool(owner and owner.get("user"))
    profile_ok = bool(state["profile"])
    interview_done = all(i["status"] in ("confirmed", "deferred") for i in interview if i["required"]) and profile_ok
    sources_done = bool(state.get("website_fetched") or any(r["kind"] == "upload" for r in src.values()) or "sources" in state["deferred"] or state["profile"].get("no_website"))
    step_state = {
        "account": ("done" if owner_ok else "blocked", "Signed in as the owner." if owner_ok else "Sign in with the owner identity to continue."),
        "company": ("done" if profile_ok else "todo", "Business details saved." if profile_ok else "Tell us the business name, country, time zone and industry."),
        "sources": ("done" if sources_done else "todo", (f"{counts['ingested']} indexed, {counts['pending']} waiting, {counts['failed']} failed." if src else "Add your website or a file, or skip for now.")),
        "interview": ("done" if interview_done else "todo", "All required answers recorded." if interview_done else "A few questions are still open."),
        "review": ("done" if review else ("blocked" if conflicts(state) else "todo"), "Approved by the owner." if review else (
            "Different values need your choice." if conflicts(state) else "Review what we understood, then approve the brand and voice.")),
        "connections": ("done" if connections["connected"] else ("deferred" if "connections" in state["deferred"] else "todo"),
                        ", ".join(connections["connected"]) + " connected." if connections["connected"] else "Optional. Connect mail, calendar or files when you are ready."),
        "deliverable": ({"ready": "done", "failed": "blocked", "unverified": "blocked", "lost": "blocked", "working": "working"}.get(deliverable["state"], "todo"),
                        {"ready": "Your first package is ready to review.", "working": "Your package is being prepared.",
                         "failed": deliverable.get("detail") or "The package could not be made.", "not_started": "Make your first branded package once you approve."}.get(
                            deliverable["state"], deliverable.get("detail", ""))),
    }
    steps = [{"id": sid, "title": title, "required": req, "state": step_state[sid][0], "detail": step_state[sid][1]} for sid, title, req in STEPS]
    required_done = all(s["state"] == "done" for s in steps if s["required"])
    nxt = next((s["id"] for s in steps if s["required"] and s["state"] != "done"), None)
    return {
        "scope": SCOPE, "complete": required_done, "next_step": nxt, "steps": steps, "profile": state["profile"], "model": model_state,
        "sources": {"counts": counts, "total": len(src), "website": state.get("website_fetched"),
                    "items": [{"id": sha[:12], "kind": r["kind"], "name": r["name"], "url": r["url"], "bytes": r["bytes"], "intake": r["intake"]["status"],
                               "ignored_instructions": r["ignored_instructions"]} for sha, r in sorted(src.items(), key=lambda kv: kv[1]["at"])][-30:]},
        "interview": interview, "facts": {k: v for k, v in facts.items() if k in ("company_name", "positioning", *BRAND_KEYS, *FONT_KEYS)},
        "conflicts": conflicts(state), "assets": {k: {"sha256": v["sha256"][:12], "rights": v["rights"], "provenance": v["provenance"]} for k, v in state["assets"].items()},
        "logo_candidates": list(state.get("logo_candidates") or [])[:4],
        "brand": {"candidate": state["brand_candidate"], "approved": brand.get("approved"), "missing": missing_brand,
                  "preview": _brand_preview(root, state),
                  "readiness": brand.get("candidate_readiness") or brand.get("approved_readiness") or {}},
        "hlp": {"candidate": state["hlp_candidate"], "approved": hlp.get("approved")},
        "review": review, "review_blockers": [] if review else review_blockers(root, state),
        "connections": {**connections, "deferred": "connections" in state["deferred"]},
        "deliverable": deliverable, "deferred": sorted(state["deferred"]), "token_usage_text": "Token usage: no model call",
    }
