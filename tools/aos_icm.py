"""Bounded reads of approved operator context from its existing sources."""
import hashlib
import json
import os
from pathlib import Path

import yaml

PROFILE_REF = "icm:human-language-profile"
# The operator's profile lives in the synced Drive; another installation points this at its own copy.
PROFILE_PATH = Path(os.environ.get("TTROS_HUMAN_LANGUAGE_PROFILE") or
                    "/var/lib/ttros/contexts/human-language/"
                    "casey-linden_8f5be3f8/HUMAN_LANGUAGE_PROFILE_CURRENT.md")
PROFILE_ID = "HLP_casey-linden_8f5be3f8"
# An installation that onboarded its own business keeps an owner-approved profile revision here (see customer_onboarding).
ROOT = Path(os.environ.get("AOS_ROOT") or Path(__file__).resolve().parents[1])
INSTALLATION_STATE = "company/hlp/state.json"


def _installation_profile(root):
    """The approved revision of this installation's own profile, or None when it never onboarded one.

    A state file without an approved revision is a refusal, not a fallback to another operator's profile."""
    try:
        state = json.loads((Path(root) / INSTALLATION_STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError("The installation's human language profile state could not be read.") from None
    approved = state.get("approved") if isinstance(state, dict) else None
    if not isinstance(approved, str) or len(approved) != 64 or not isinstance(state.get("profile_id"), str):
        raise ValueError("This installation has no approved human language profile yet.")
    path = Path(root) / "company/hlp/revisions" / f"{approved}.md"
    if path.is_symlink():
        raise ValueError("The human language profile must not be a symbolic link.")
    with path.open("rb") as handle:
        data = handle.read(65537)
    if len(data) > 65536 or hashlib.sha256(data).hexdigest() != approved:
        raise ValueError("The approved human language profile changed or exceeds its read limit.")
    return data, state["profile_id"]


def read(reference, root=None):
    """Expose current writing preferences and their provenance, without sample material."""
    if reference != PROFILE_REF:
        raise ValueError("Unknown ICM reference.")
    own = _installation_profile(root or ROOT)
    if own is not None:
        data, profile_id = own
    else:
        profile_id = PROFILE_ID
        with PROFILE_PATH.open("rb") as handle:
            data = handle.read(65537)
        if len(data) > 65536:
            raise ValueError("The indexed human language profile exceeds its read limit.")
    try:
        _, header, _ = data.decode("utf-8").split("---\n", 2)
        profile = yaml.safe_load(header)
        if (profile["artifact_kind"] != "HUMAN_LANGUAGE_PROFILE" or profile["profile_id"] != profile_id
                or profile["status"] != "current" or profile["schema_version"] != 2):
            raise ValueError("Profile identity, version or status changed.")
        preferences = profile["explicit_current_preferences"]
        content = "\n".join(f"- {row['context_channel_scope']}: {row['desired_behaviour']}" for row in preferences)
        if not content:
            raise ValueError("The profile has no explicit preferences.")
        return {"reference": reference, "content": content, "source": profile["canonical_current_reference"],
                "profile_id": profile_id, "revision": profile["profile_revision"], "updated": profile["updated_at"],
                "sha256": hashlib.sha256(data).hexdigest(), "authority": "operator_writing_preferences"}
    except (ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise ValueError("The indexed human language profile could not be verified.") from exc
