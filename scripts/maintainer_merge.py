#!/usr/bin/env python3
"""Owner-maintainer merge of one pull request through the repository's admin pull-request bypass.

Usage: scripts/maintainer_merge.py PR_NUMBER --authorization "who, date, scope" [--method squash|merge] [--dry-run]

External contributions never use this: it refuses unless the authenticated gh user is a repository admin AND the PR was
opened by that same user, the head SHA is pinned, and the required checks (smoke, gate) are green on that exact head.
It does not edit rulesets or settings, never force-pushes, and leaves an audit comment on the PR naming the authorization.
It claims no review: the bypass only waives the one-approving-review rule for the owner's own, check-verified change.
"""
import argparse
import json
import subprocess
import sys

REQUIRED = ("smoke", "gate")


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pr", type=int)
    ap.add_argument("--authorization", required=True, help="who authorized, when, and for what scope")
    ap.add_argument("--method", choices=("squash", "merge"), default="squash")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    login = gh("api", "user", "--jq", ".login").stdout.strip()
    repo_info = json.loads(gh("repo", "view", "--json", "nameWithOwner,viewerPermission").stdout or "{}")
    if repo_info.get("viewerPermission") != "ADMIN":
        sys.exit("refused: the authenticated user is not a repository admin")
    pr = json.loads(gh("pr", "view", str(a.pr), "--json",
                       "author,headRefOid,state,isDraft,baseRefName,statusCheckRollup,mergeable").stdout)
    if pr["state"] != "OPEN" or pr["baseRefName"] != "main":
        sys.exit("refused: PR is not open against main")
    if pr["author"]["login"] != login:
        sys.exit("refused: PR was not opened by the authenticated maintainer (external contribution path applies)")
    checks = {c.get("name"): c.get("conclusion") for c in pr["statusCheckRollup"]}
    bad = [name for name in REQUIRED if checks.get(name) != "SUCCESS"]
    if bad:
        sys.exit(f"refused: required checks not green on {pr['headRefOid'][:8]}: {bad}")
    print(f"PR #{a.pr} head {pr['headRefOid'][:8]} by {login}: smoke+gate green")
    if a.dry_run:
        return
    if pr["isDraft"]:
        gh("pr", "ready", str(a.pr))
    gh("pr", "comment", str(a.pr), "--body",
       f"Maintainer integration, authorized by: {a.authorization}. Required checks smoke+gate green on "
       f"{pr['headRefOid']}. Merged through the repository's admin pull-request bypass for the review requirement; "
       "no independent review is claimed.")
    done = gh("pr", "merge", str(a.pr), f"--{a.method}", "--admin", "--match-head-commit", pr["headRefOid"])
    sys.stdout.write(done.stdout + done.stderr)
    sys.exit(done.returncode)


if __name__ == "__main__":
    main()
