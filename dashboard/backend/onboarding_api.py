"""Owner-only HTTP surface for customer onboarding. Thin: every rule lives in ``tools/customer_onboarding.py``.

The caller (main.py) supplies the existing gates, so this file adds no second authentication scheme:

* ``authorize(request)`` returns the verified owner principal or raises 401/403 (the Dashboard's operator gate);
* ``csrf(request)`` is the existing same-origin mutation check;
* ``owner_scope(request)`` is the owner string the Jobs artifact route already compares with a Job's capability owner.

Approval, asset rights and every confirmation are owner acts through these routes only. David and Jobs never receive
``approve`` (see ``tools/aos_david_general.py``). Revisit: when onboarding gets a second surface. Last touched: 2026-11-28.
"""
from __future__ import annotations

import base64
import binascii
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import customer_onboarding as onboarding
from dashboard_identity import private_response

_INTAKE_LOCK = threading.Lock()
MAX_UPLOAD_B64 = 11 * 1024 * 1024


class Profile(BaseModel):
    company_name: str = Field(max_length=120)
    website: str = Field(default="", max_length=400)
    no_website: bool = False
    country: str = Field(max_length=4)
    timezone: str = Field(max_length=60)
    industry: str = Field(max_length=120)


class Answer(BaseModel):
    key: str = Field(max_length=40)
    value: str = Field(max_length=1300)


class Choice(BaseModel):
    key: str = Field(max_length=40)
    candidate_id: str = Field(max_length=24)


class Keys(BaseModel):
    keys: list[str] | None = Field(default=None, max_length=40)


class Item(BaseModel):
    item: str = Field(max_length=40)


class Website(BaseModel):
    url: str = Field(default="", max_length=400)


class Upload(BaseModel):
    filename: str = Field(max_length=160)
    content_base64: str = Field(max_length=MAX_UPLOAD_B64)


class Asset(BaseModel):
    role: str = Field(max_length=20)
    filename: str = Field(default="", max_length=160)
    content_base64: str = Field(default="", max_length=MAX_UPLOAD_B64)
    candidate_url: str = Field(default="", max_length=600)
    rights: str = Field(max_length=20)
    provenance: str = Field(max_length=300)


class Approval(BaseModel):
    brand_revision: str = Field(max_length=64)
    hlp_revision: str = Field(max_length=64)


def router(base_dir, authorize, csrf, owner_scope, model_probe=None, on_job=None, refresh_brain=True):
    api = APIRouter(prefix="/api/onboarding", dependencies=[Depends(private_response)])

    def root() -> Path:
        return Path(base_dir() if callable(base_dir) else base_dir)

    def owner(request: Request, mutate=False) -> dict:
        if mutate:
            csrf(request)
        return authorize(request)

    def decode(blob: str) -> bytes:
        try:
            data = base64.b64decode(blob, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "The file could not be read.") from None
        if not data or len(data) > onboarding.sources.MAX_UPLOAD_BYTES:
            raise HTTPException(422, "The file is empty or too large (limit 8 MB).")
        return data

    def guard(action):
        try:
            return action()
        except onboarding.OnboardingError as exc:
            code = 409 if exc.failure_class in ("revision_stale", "review_blocked", "review_required", "brain_not_empty") else 422
            raise HTTPException(code, {"failure_class": exc.failure_class, "message": str(exc)}) from None

    def actor(who):
        return who.get("email") or who.get("user") or "owner"

    def start_intake():
        """Background, single-flight, never blocks the request. A restart resumes from the persisted pending list."""
        if not onboarding.pending_intake(root()) or not _INTAKE_LOCK.acquire(blocking=False):
            return False

        def work():
            try:
                onboarding.process_intake(root())
            finally:
                _INTAKE_LOCK.release()

        threading.Thread(target=work, name="onboarding-intake", daemon=True).start()
        return True

    @api.get("/status")
    def status(request: Request, check_model: bool = False):
        who = owner(request)
        probe = None
        if check_model and model_probe is not None:
            try:
                probe = model_probe()
            except Exception:  # an unreadable probe is "unavailable", never a crash
                probe = {"available": False, "authenticated": False, "state": "probe_failed"}
        out = onboarding.status(root(), owner=who, model=probe)
        out["intake_running"] = _INTAKE_LOCK.locked()
        if not out["intake_running"]:
            out["intake_resumed"] = start_intake()  # picks up work left pending by a restart
        return out

    @api.post("/profile")
    def profile(body: Profile, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.save_profile(root(), body.model_dump(), actor=actor(who)))

    @api.post("/website")
    def website(body: Website, request: Request):
        who = owner(request, True)
        result = guard(lambda: onboarding.add_website(root(), body.url or None, actor=actor(who)))
        return {**result, "intake_started": start_intake()}

    @api.post("/upload")
    def upload(body: Upload, request: Request):
        who = owner(request, True)
        result = guard(lambda: onboarding.add_upload(root(), body.filename, decode(body.content_base64), actor=actor(who)))
        return {**result, "intake_started": start_intake()}

    @api.post("/answer")
    def answer(body: Answer, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.record_answer(root(), body.key, body.value, actor=actor(who)))

    @api.post("/choose")
    def choose(body: Choice, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.choose(root(), body.key, body.candidate_id, actor=actor(who)))

    @api.post("/confirm")
    def confirm(body: Keys, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.confirm_observed(root(), body.keys, actor=actor(who)))

    @api.post("/defer")
    def defer(body: Item, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.defer(root(), body.item, actor=actor(who)))

    @api.post("/asset")
    def asset(body: Asset, request: Request):
        who = owner(request, True)
        if body.candidate_url:
            return guard(lambda: onboarding.import_logo_candidate(root(), body.candidate_url, rights=body.rights,
                                                                  provenance=body.provenance, actor=actor(who)))
        return guard(lambda: onboarding.attach_asset(root(), body.role, body.filename, decode(body.content_base64),
                                                     rights=body.rights, provenance=body.provenance, actor=actor(who)))

    @api.post("/candidates")
    def candidates(request: Request):
        who = owner(request, True)
        return guard(lambda: {"brand": onboarding.build_brand_candidate(root(), actor=actor(who)),
                              "voice": onboarding.build_hlp_candidate(root(), actor=actor(who))})

    @api.post("/approve")
    def approve(body: Approval, request: Request):
        who = owner(request, True)
        return guard(lambda: onboarding.approve_review(root(), brand_revision=body.brand_revision, hlp_revision=body.hlp_revision,
                                                       approver=actor(who), refresh_brain=refresh_brain))

    @api.post("/deliverable")
    def deliverable(request: Request):
        owner(request, True)
        scope = owner_scope(request)
        if not scope:
            raise HTTPException(403, "Dashboard owner access is required.")
        return guard(lambda: onboarding.queue_first_deliverable(root(), owner_scope=scope, on_job=on_job))

    @api.post("/intake")
    def intake(request: Request):
        owner(request, True)
        return {"started": start_intake(), "pending": len(onboarding.pending_intake(root()))}

    return api
