"""Compile a supported, synthetic application brief through the existing Jobs runner."""

import argparse
import hashlib
import json
import re
from pathlib import Path

PROFILE = "equipment-review.v1"
FORMAT = "ttros.application-bundle.v1"
ACTION = "assemble_af01"
TEMPLATE = Path(__file__).with_name("template")
FILES = (
    ".dockerignore", "Dockerfile", "app.py", "compose.yaml", "editor.js", "requirements.lock", "store.py", "style.css",
)
TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 &'()-]{2,59}")
REQUEST = re.compile(
    r'(?:please )?(?:build|create|assemble) (?:the |an? )?synthetic AF01 equipment[- ]review (?:app|application)'
    r'(?: (?:named|called) "(?P<title>[^"\n]{1,100})")?'
    r'(?: with (?P<requirements>[^.!?\n]{1,650}))?[.!]?',
    re.I,
)

REQUIREMENTS = {
    "public website": "public_website",
    "customer intake": "consented_intake",
    "edited image upload": "edited_image",
    "structured case storage": "case_record",
    "deterministic processing": "deterministic_report",
    "protected administration dashboard": "protected_review",
    "revision approval": "revision_approval",
    "pdf generation": "pdf",
    "test notification receipts": "test_sink",
    "duplicate protection": "duplicate_protection",
    "interruption recovery": "recovery",
    "customer isolation": "installation_isolation",
    "docker compose": "compose",
    "restoration": "restore",
    "public seo acceptance": "public_seo_snapshot",
}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def interpret(text):
    match = REQUEST.fullmatch(text)
    if match is None:
        return None
    title = match["title"] or "Equipment Review"
    if TITLE.fullmatch(title) is None:
        raise ValueError("Use 3 to 60 letters, numbers or ordinary title punctuation.")
    requested = []
    if requirement_text := match["requirements"]:
        for clause in re.split(r",\s*(?:and\s+)?|\s+and\s+", requirement_text.lower()):
            label = re.sub(r"^(?:a|an|the) ", "", clause.strip())
            if label not in REQUIREMENTS:
                raise ValueError("The request includes a requirement outside the AF01 equipment-review profile.")
            requested.append(REQUIREMENTS[label])
    return {"profile": PROFILE, "title": title, "requested": sorted(set(requested))}


def bundle(spec):
    if (set(spec) != {"profile", "title", "requested"} or spec["profile"] != PROFILE
            or not TITLE.fullmatch(spec["title"]) or not set(spec["requested"]) <= set(REQUIREMENTS.values())):
        raise ValueError("Unsupported synthetic application brief.")
    site = {"title": spec["title"],
            "description": "Submit a synthetic equipment image and notes for a structured review and approval.",
            "canonical": "https://equipment-review.example/"}
    sources = {name: (TEMPLATE / name).read_text(encoding="utf-8") for name in FILES}
    sources["site.json"] = json.dumps(site, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return {"format": FORMAT, "spec": spec, "capabilities": list(REQUIREMENTS.values()),
            "files": {name: {"sha256": sha(content), "text": content} for name, content in sources.items()}}


def materialize(document, destination):
    if document["format"] != FORMAT or set(document["files"]) != {*FILES, "site.json"}:
        raise ValueError("Unexpected application bundle manifest.")
    for name, entry in document["files"].items():
        if sha(entry["text"]) != entry["sha256"]:
            raise ValueError(f"File digest mismatch: {name}")
    destination.mkdir(mode=0o700)
    for name, entry in document["files"].items():
        (destination / name).write_text(entry["text"], encoding="utf-8")


def submit(root, *, conversation_id, owner, delivery, request, spec):
    import aos_jobs

    if not delivery:
        raise aos_jobs.JobError("The original David delivery identifier is required.")
    namespace = sha(json.dumps([owner, conversation_id, delivery]))
    job, _ = aos_jobs.create(
        root, conversation_id=conversation_id, topic="Synthetic equipment review application", request=request,
        executor={"kind": "application_factory", "action": ACTION, "input": spec,
                  "capability_owner": owner, "request_sha256": sha(request)},
        dedupe_key=f"application-factory:{namespace}",
        restrictions=["no_connector_reads", "no_connector_writes", "no_brain_writes"],
    )
    return job


def run_job(root, job):
    import aos_jobs

    job_spec = job["executor"]["input"]
    if interpret(job["request"]) != job_spec or sha(job["request"]) != job["executor"]["request_sha256"]:
        raise ValueError("The Job does not match its original synthetic brief.")
    package = bundle(job_spec)
    artifact = aos_jobs.write_job_artifact(root, job["id"], "application-bundle.json",
                                           json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    summary = f"Assembled {job_spec['title']} with profile {PROFILE}."
    return {"status": "ok", "agent": "application_factory.assemble_af01", "summary": summary,
            "output": {"summary": summary, "profile": PROFILE, "bundle_sha256": artifact["sha256"],
                       "bundle": artifact["ref"], "capabilities": list(REQUIREMENTS.values())},
            "usage": {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "exact": True},
            "artifacts": [artifact], "proposed_effects": []}


def main():
    cli = argparse.ArgumentParser(description="Materialize a verified AF01 application bundle into a fresh directory.")
    cli.add_argument("bundle", type=Path)
    cli.add_argument("destination", type=Path)
    cli.add_argument("--sha256", required=True, help="bundle digest from the Job receipt")
    args = cli.parse_args()
    raw = args.bundle.read_text(encoding="utf-8")
    if sha(raw) != args.sha256:
        cli.error("bundle digest does not match the Job receipt")
    materialize(json.loads(raw), args.destination)


if __name__ == "__main__":
    main()
