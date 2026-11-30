"""Scratch-root helper: make a shipped package look freshly built (no cases, no evidence, no registry entry).

Several registry, release and eval tests need an agent that was never evaluated. They used to borrow shared.cite_verify, which
now ships evaluated because the marketing plan cannot be admitted without it. A scratch root is a copy, so nothing real changes.
"""
import json
import shutil
from pathlib import Path


def withdraw_evaluation(root, name):
    package = Path(root) / "agents" / "packages" / name
    for part in ("evals", "evidence"):
        shutil.rmtree(package / part, ignore_errors=True)
    lock = Path(root) / "agents" / "registry.lock.json"
    if lock.is_file():
        data = json.loads(lock.read_text(encoding="utf-8"))
        if data.get("agents", {}).pop(name, None) is not None:
            lock.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
