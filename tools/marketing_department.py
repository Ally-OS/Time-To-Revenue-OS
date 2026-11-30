"""Company-scoped editorial inputs and review for the existing marketing.content plan."""

from dataclasses import replace
from difflib import SequenceMatcher
from hashlib import sha256
import json
import re

from aos_agents.plans import load_plan, run_plan
from aos_agents.runtime import _default_brain_read, _schema_error, empty_usage
from aos_icm import PROFILE_REF

PLAN = "marketing.content@0.1.0"
# Owner-supplied copy rendered in code: no drafting agent is called, so only the retrieval tool has to be released.
PACKAGE_PLAN = "marketing.package@0.1.0"
SETTINGS = "context/marketing_linkedin.json"
POSITIONING = "business_brain:memory/positioning.md"
VOICE = "business_brain:memory/marketing_voice.md"
ICP = "business_brain:memory/ideal_clients.md"
OFFERS = "business_brain:memory/offers.md"
METHOD = "business_brain:memory/website_and_content.md"
# Use the expressly client-facing description and the approved diagnose-first process.
# Currency-sensitive offers, examples and internal doctrine never become claim sources.
APPROVED_EXCERPTS = ("Client-facing position:", "Diagnose before prescribing.")
WORKFLOW = "workflows/linkedin_content/published"
EXPERIENCE = re.compile(r"\b(?:I|we|my|our)\b", re.IGNORECASE)
PRIVATE_CONTACT = re.compile(r"https?://|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\+?\d[\d ().-]{7,}\d")
INFLATED = re.compile(r"\b(?:game.chang\w*|revolutionary|unlock\w*|disrupt\w*|guru|ninja|bot army|ai magic)\b", re.I)


def canonical(ref):
    """The full plan reference this module runs, or None."""
    if isinstance(ref, str):
        for plan in (PLAN, PACKAGE_PLAN):
            if ref.strip() in {plan, plan.split("@", 1)[0]}:
                return plan
    return None


def is_plan(ref):
    return canonical(ref) is not None


def _stop(status, failure, message, plan=PLAN):
    return {"status": status, "plan": plan, "failure_class": failure, "detail": message,
            "output": {"missing": [message]} if status == "needs_input" else None,
            "usage": empty_usage(), "steps": [], "artifacts": [], "proposed_effects": []}


def run(payload, env, plan=PLAN):
    """Assemble one scoped brief. Claims can cite only the company positioning excerpt."""
    from aos_david_forge import admission

    def stop(status, failure, message):
        return _stop(status, failure, message, plan)

    if problem := admission(env.resolved_root(), "plan", plan):
        return stop("refused", "agent_not_released", problem)
    problem = _schema_error(payload, load_plan(plan, env.resolved_root())["input_schema"])
    if problem:
        return stop("refused", "input_schema_violation", problem)
    try:
        settings = json.loads((env.resolved_root() / SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return stop("needs_input", "marketing_context_missing", "Configure the company LinkedIn brief for this installation.")
    required = ("company", "audience", "objective", "pillar", "cta")
    if not isinstance(settings, dict) or any(not isinstance(settings.get(key), str) or not settings[key].strip()
                                             for key in required):
        return stop("needs_input", "marketing_context_missing", "The company LinkedIn brief is incomplete.")
    if payload.get("company", settings["company"]) != settings["company"]:
        return stop("refused", "company_scope_denied", "No approved LinkedIn context is configured for that company.")
    executor = (env.item or {}).get("executor") or {}
    if executor.get("david_capability") is not True or not executor.get("capability_owner"):
        return stop("refused", "marketing_operator_required", "LinkedIn drafts require a verified David Job.")
    if set(payload.get("evidence_refs", ())) - {POSITIONING, VOICE, ICP, OFFERS, METHOD}:
        return stop("needs_input", "marketing_evidence_not_approved",
                     "A scoped company source with explicit approval for this claim is required.")
    package = payload.get("package")
    if plan == PACKAGE_PLAN and not (isinstance(package, dict) and package.get("brief")):
        return stop("needs_input", "marketing_brief_required", "This plan renders copy the owner supplied; it never drafts.")
    brand = None
    if package is not None:
        brand = _brand_preflight(env, settings, package)
        if isinstance(brand, dict):
            return brand
    read = env.brain_read or _default_brain_read
    records = {}
    for ref in (POSITIONING, VOICE, ICP, OFFERS, METHOD):
        try:
            record = read("global", ref)
            if record["content"].strip():
                records[ref] = record
        except (LookupError, OSError, ValueError, RuntimeError):
            continue
    positioning = records.get(POSITIONING, {})
    lines = positioning.get("content", "").splitlines()
    selected = [line for line in lines if line.startswith(APPROVED_EXCERPTS)]
    if not selected or VOICE not in records:
        return stop("needs_input", "marketing_context_missing", "Client-facing positioning and canonical marketing voice are required.")
    excerpt = "\n".join(selected)
    voice = next((line for line in records[VOICE]["content"].splitlines() if line.startswith("Voice: ")), "")
    if not voice:
        return stop("needs_input", "marketing_context_missing", "Canonical writing preferences are missing from the marketing voice record.")

    if package is not None and package.get("brief"):
        return _supplied_package(payload, env, settings, records, brand, package, plan)

    def claim_reader(scope, ref):
        if scope != "global" or ref != POSITIONING:
            raise PermissionError("Outside this company's approved LinkedIn claim sources.")
        return {**positioning, "content": excerpt}

    # The existing writer reads the operator profile through its own ICM grant.
    # Only the approved positioning excerpt goes into its factual source blocks.
    brief = {k: payload[k] for k in ("topic", "confidential_terms") if k in payload}
    brief.update(evidence_refs=[POSITIONING], style_refs=[PROFILE_REF],
                 audience=payload.get("audience") or settings["audience"], cta=payload.get("cta") or settings["cta"],
                 angle=(f"{voice[:125]} Lead with one workflow diagnosis. No first person, numbers, links or outcomes. "
                        + (payload.get("angle") or ""))[:300])
    result = run_plan(PLAN, brief, replace(env, brain_read=claim_reader),
                      context_revision=sha256(excerpt.encode("utf-8")).hexdigest(), before_step=_check_public_copy)
    if result["status"] != "ok":
        return result

    output = result["output"]
    post = output["post"]["post"]
    history = repetition(post, env.resolved_root())
    flags = ["Review phrasing that overlaps with recorded published posts."] if history["matches"] else []

    output["review"] = {
        "publication_state": "held",
        "company": settings["company"],
        "audience": brief["audience"],
        "objective": payload.get("objective") or settings["objective"],
        "pillar": payload.get("pillar") or settings["pillar"],
        "cta": output["post"]["cta"],
        "proof": output["sources"],
        "operator_voice": next((row for row in result["evidence_refs"] if row["ref"] == PROFILE_REF), None),
        "context": [{"ref": ref, "use": use, "status": "available" if ref in records else "missing"}
                    for ref, use in ((POSITIONING, "client-facing positioning and method"),
                                     (VOICE, "private writing guidance"), (ICP, "internal audience hypothesis"),
                                     (OFFERS, "dated offer background"), (METHOD, "company editorial guidance"))],
        "missing": ["Approved client outcomes, metrics and first-person experiences were not supplied.",
                    *(["No recorded published LinkedIn post bodies were available."] if not history["checked"] else [])],
        "repetition": history,
        "flags": flags,
        "claim_review": "Exact source quotes and citation references checked. Review each claim for meaning and public use.",
    }
    if package is not None:
        failure = _attach_package(result, env, settings, brand, package, _brief_from_post(output["post"], settings, payload, brand),
                                 payload.get("confidential_terms") or ())
        if failure:
            return failure
    return result


def _check_public_copy(step, inputs):
    if step != "check":
        return ""
    post = inputs["post"]
    if EXPERIENCE.search(post):
        return "Use reader-facing advice until an operator experience is explicitly approved."
    if re.search(r"\d", post) or PRIVATE_CONTACT.search(post):
        return "This draft includes a number, link or contact detail that needs explicit public-copy evidence."
    if "—" in post or INFLATED.search(post):
        return "Revise the draft to follow the operator's punctuation and wording preferences."
    return ""


def _words(text):
    return re.findall(r"[a-z0-9]+", text.casefold())


def repetition(post, root):
    """Compare only recorded published text. Report missing or bounded coverage honestly."""
    folder = root / WORKFLOW
    paths = sorted(folder.glob("*.md"), reverse=True)[:20] if not folder.is_symlink() else []
    candidate = _words(post)
    checked, matches = 0, []
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8") as handle:
                prior = _words(handle.read(8_000))
        except (OSError, UnicodeError):
            continue
        if len(prior) < 15:
            continue
        checked += 1
        shared = SequenceMatcher(None, candidate, prior, autojunk=False).find_longest_match().size
        if shared >= max(12, len(candidate) // 3):
            matches.append(path.name)
    return {"status": "checked" if checked else "unavailable", "checked": checked, "matches": matches}


def save_edit(root, job_id, owner, expected_revision, text):
    """Save an operator edit alongside the verified original, under the Job lock."""
    import aos_jobs

    text = text.strip()
    if not text or len(text) > 1300 or type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("A draft must contain 1 to 1,300 characters and a valid revision.")
    with aos_jobs._locked(root, job_id):
        job = aos_jobs.load(root, job_id)
        spec = job["executor"]
        output = ((job.get("result") or {}).get("output") or {}).get("value") or {}
        if (not owner or owner != spec.get("capability_owner") or not is_plan(spec.get("plan"))
                or job["status"] != "done" or (output.get("review") or {}).get("publication_state") != "held"):
            raise aos_jobs.JobError("Unknown held draft.")
        previous = job.get("marketing_edit") or {}
        revision = previous.get("revision", 0)
        if previous.get("text") == text:
            return previous
        if revision != expected_revision:
            raise aos_jobs.JobError("The draft changed. Refresh before saving your edits.")
        saved = {"revision": revision + 1, "text": text, "publication_state": "held"}
        job["marketing_edit"] = saved
        aos_jobs.save(root, job)
        return saved


# -- branded asset package -------------------------------------------------------------------------------
# Rendering is deterministic code (tools/brand_render.py) over the company's brand revision
# (tools/brand_package.py). It adds no model call, sends nothing and leaves publication held.

DEFAULT_FORMATS = ("cover", "carousel", "pdf", "captions")
MEDIA_TYPES = {".png": "image/png", ".pdf": "application/pdf", ".mp4": "video/mp4", ".webm": "video/webm",
               ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".json": "application/json"}
PACKAGE_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\.(?:png|pdf|mp4|webm|md|txt|json)")
LIMITS = ["Slide and caption text is checked for bounds and public-copy rules, not for factual entailment.",
          "Publication, scheduling and performance are not part of this Job."]


def media_type(name):
    return MEDIA_TYPES.get("." + name.rsplit(".", 1)[-1], "application/octet-stream")


def _brand_preflight(env, settings, package):
    """Resolve the brand before any model call. Returns a stop result, or the resolved revision tuple."""
    import brand_package

    scope = settings.get("brand_scope")
    if not isinstance(scope, str) or not scope:
        return _stop("needs_input", "brand_scope_missing", "Register this installation's brand scope in its marketing settings.")
    try:
        return scope, *brand_package.resolve(env.resolved_root(), scope, package.get("brand_revision"),
                                             allow_candidate=package.get("use_candidate_brand") is True)
    except brand_package.BrandError as exc:
        return _stop("needs_input" if exc.failure_class == "brand_not_approved" else "refused", exc.failure_class, str(exc))


def _fit_words(text, limit):
    """Longest whole-word prefix within the limit, and the remainder."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text, ""
    cut = text.rfind(" ", 0, limit + 1)
    cut = cut if cut > 0 else limit
    return text[:cut].rstrip(), text[cut:].strip()


def _brief_from_post(post, settings, payload, brand):
    """A slide brief made only from sentences of the already verified post. No model call."""
    ref = post["sources"][0]["ref"] if post.get("sources") else POSITIONING
    paragraphs = [line.strip() for line in post["body"].splitlines() if line.strip()][:8]
    hook, hook_rest = _fit_words(post["hook"], 130)
    slides = [{"title": hook, "body": _fit_words(hook_rest, 260)[0], "evidence_ref": ref}]
    for line in paragraphs:
        title, rest = _fit_words(line, 130)
        slides.append({"title": title, "body": _fit_words(rest, 260)[0], "evidence_ref": ref})
    cta, cta_rest = _fit_words(post["cta"], 130)
    slides.append({"title": cta, "body": _fit_words(cta_rest, 260)[0], "evidence_ref": ref})
    pillar = payload.get("pillar") or settings["pillar"]
    title = hook if len(post["hook"]) <= 90 else _fit_words(pillar, 90)[0]
    subtitle = _fit_words(payload.get("audience") or settings["audience"], 140)[0] if title == hook else _fit_words(pillar, 140)[0]
    return {"series": _fit_words(pillar, 40)[0], "objective": payload.get("objective") or settings["objective"],
            "audience": payload.get("audience") or settings["audience"], "cta": post["cta"],
            "cover_title": title, "cover_subtitle": subtitle, "slides": slides[:10],
            "captions": "LinkedIn draft (held, citations verified)\n\n" + post["post"]}


def _lint_brief(brief, confidential):
    texts = [brief["cover_title"], brief["cover_subtitle"], brief["cta"], brief.get("article") or "", brief.get("captions") or "",
             *(part for slide in brief["slides"] for part in (slide["title"], slide["body"], *slide.get("diagram", ())))]
    lowered = [text.casefold() for text in texts]
    for term in confidential or ():
        if any(term.casefold() in text for text in lowered):
            return "A confidential term appears in the package copy."
    for text in texts:
        if problem := _check_public_copy("check", {"post": text}):
            return problem
    return ""


def _write_files(env, files):
    """Write bytes where Jobs verifies artifacts, atomically. Returns artifact rows with hashes."""
    from aos_agents.runtime import ARTIFACTS_DIR
    from aos_job_ids import storage_key

    job = env.job
    if not job or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", job):
        raise ValueError("A package is written only inside a Job.")
    base = env.resolved_root() / ARTIFACTS_DIR / storage_key(job)
    base.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, data in files.items():
        if not PACKAGE_FILE.fullmatch(name):
            raise ValueError(f"not a valid artifact name: {name[:60]}")
        path = base / name
        if path.is_symlink():
            raise ValueError("The Job artifact directory must not contain symbolic links.")
        temporary = path.with_name(name + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        rows.append({"ref": f"artifact:{storage_key(job)}/{name}", "path": path.relative_to(env.resolved_root()).as_posix(),
                     "job_id": job, "sha256": sha256(data).hexdigest()})
    return rows


def _render_files(env, brand, package, brief, formats):
    import brand_package
    import brand_render

    scope, doc, revision, status, gaps = brand
    root = env.resolved_root()
    fonts = {role: brand_package.asset_bytes(root, scope, doc, ref) for role in brand_package.FONT_ROLES
             if (ref := ((doc.get("typography") or {}).get("font_assets") or {}).get(role))}
    logo = (doc.get("logo") or {}).get("asset")
    rendered = brand_render.render_package(doc, revision, status, brief, formats, font_bytes=fonts or None,
                                           logo_bytes=brand_package.asset_bytes(root, scope, doc, logo) if logo else None)
    return rendered


def _attach_package(result, env, settings, brand, package, brief, confidential=()):
    """Render, store and describe the package on a successful result. Returns a stop result on failure."""
    import brand_package
    import brand_render

    formats = list(package.get("formats") or DEFAULT_FORMATS)
    try:
        if problem := _lint_brief(brief, confidential):
            return {**result, "status": "refused", "failure_class": "marketing_copy_rejected", "detail": problem, "output": None}
        rendered = _render_files(env, brand, package, brief, formats)
        scope, doc, revision, status, gaps = brand
        brief = rendered["brief"]
        receipt = {"status": "held", "job_id": env.job, "brand": {"revision": revision, "status": status, "gaps": gaps},
                   "brief_sha256": sha256(brand_package.canon(brief)).hexdigest(), "formats": formats,
                   "evidence_refs": sorted({slide["evidence_ref"] for slide in brief["slides"]}),
                   "objective": brief["objective"], "audience": brief["audience"], "cta": brief["cta"],
                   "render": {**rendered["meta"], "model_calls": 0, "network": False},
                   "files": {name: sha256(data).hexdigest() for name, data in sorted(rendered["files"].items())},
                   "publication": None, "performance": None, "limitations": LIMITS}
        rendered["files"]["package_receipt.json"] = (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode("utf-8")
        rows = _write_files(env, rendered["files"])
    except (brand_render.RenderError, brand_package.BrandError) as exc:
        return {**result, "status": "failed", "failure_class": exc.failure_class, "detail": str(exc)[:400], "output": None}
    except (OSError, ValueError) as exc:
        return {**result, "status": "failed", "failure_class": "package_write_failed", "detail": str(exc)[:300], "output": None}
    result["artifacts"] = [*(result.get("artifacts") or []), *rows]
    output = result["output"] = result.get("output") or {}
    output["package"] = {
        "publication_state": "held", "brand": receipt["brand"], "formats": formats,
        "files": [{"name": row["path"].rsplit("/", 1)[-1], "sha256": row["sha256"], "ref": row["ref"],
                   "media_type": media_type(row["path"]), "href": f"/api/david/jobs/{env.job}/artifacts/{row['path'].rsplit('/', 1)[-1]}"}
                  for row in rows],
        "limitations": LIMITS}
    review = output.setdefault("review", {"publication_state": "held"})
    review["package"] = {"brand_revision": revision, "brand_status": status, "gaps": gaps}
    return None


def _supplied_package(payload, env, settings, records, brand, package, plan=PLAN):
    """Operator-authored copy: no drafting model call, evidence refs must be approved, available and cited per slide."""
    brief = {**package["brief"]}
    refs = payload.get("evidence_refs") or []
    if not refs or any(ref not in records for ref in refs):
        return _stop("needs_input", "marketing_evidence_not_approved", "Supplied copy needs approved, available evidence refs.")
    if any(slide["evidence_ref"] not in refs for slide in brief["slides"]):
        return _stop("refused", "marketing_evidence_not_bound", "Every slide must cite one of the request's approved evidence refs.")
    formats = list(package.get("formats") or DEFAULT_FORMATS)
    if "article" in formats and not brief.get("article"):
        return _stop("needs_input", "marketing_article_missing", "The article format needs article text in the brief.")
    if "captions" in formats and not brief.get("captions"):
        return _stop("needs_input", "marketing_captions_missing", "The captions format needs caption text in the brief.")
    from aos_agents.runtime import empty_usage

    result = {"status": "ok", "plan": plan, "failure_class": "", "detail": "", "output": {
        "review": {"publication_state": "held", "company": settings["company"], "audience": brief["audience"],
                   "objective": brief["objective"], "pillar": payload.get("pillar") or settings["pillar"], "cta": brief["cta"],
                   "proof": [{"ref": ref} for ref in refs], "operator_voice": None, "flags": [],
                   "claim_review": "Supplied copy. Claims were not machine-verified against the sources; review each one before use.",
                   "missing": ["No drafting model call was made; the copy is operator-authored."]}},
        "usage": empty_usage(), "steps": [{"id": "package", "agent": "brand_render", "status": "ok", "replayed": False}],
        "artifacts": [], "evidence_refs": [{"ref": ref} for ref in refs], "proposed_effects": []}
    failure = _attach_package(result, env, settings, brand, package, brief, payload.get("confidential_terms") or ())
    return failure or result
