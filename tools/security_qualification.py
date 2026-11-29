"""App Forge security acceptance using only generated local Git fixtures."""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import resource
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import app_forge_release
import security_baseline
from app_forge import ForgeError
from security_observations import Asset, Finding, digest, observation, project

ROOT = Path(__file__).resolve().parents[1]
USAGE = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
WORKFLOW = ".github/workflows/check.yml"
SECRET = "settings.txt"
FIXTURE_PATHS = {"gitleaks": SECRET, "zizmor": WORKFLOW, **security_baseline.PATHS}
SCAN_LIMIT = 60
REFERENCE_CHECK = r"""
import json, pathlib, re
path = pathlib.Path(".github/workflows/check.yml")
rows = [{"line": i} for i, line in enumerate(path.read_text().splitlines(), 1)
        if re.fullmatch(r"\s*- uses: actions/checkout@(?![0-9a-f]{40}$)[^\s]+", line)]
print(json.dumps(rows))
raise SystemExit(10 if rows else 0)
"""
MEASURE_SCAN = """
import json, resource, subprocess, sys
result = subprocess.run(sys.argv[1:], stderr=subprocess.DEVNULL)
usage = resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps([usage.ru_utime, usage.ru_stime, usage.ru_maxrss]), file=sys.stderr)
raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)
"""


def _utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _git(repo, *args):
    git = shutil.which("git")
    return subprocess.check_output([git, "-C", str(repo), *args],
                                   env={"PATH": "/usr/bin:/bin", "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1",
                                        "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                                        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                                        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
                                        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
                                        "GIT_CONFIG_GLOBAL": "/dev/null"}, stderr=subprocess.PIPE, timeout=10)


def _commit(repo, title):
    _git(repo, "add", "--all")
    _git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-qm", title)
    return _git(repo, "rev-parse", "HEAD").decode().strip()


def _content(name, vulnerable):
    if name in security_baseline.PATHS:
        return security_baseline.content(name, vulnerable)
    if name == "gitleaks":
        # Manufactured sentinel for the default GitHub PAT rule. No issued credential.
        return "fixture_token = " + ("ghp_" + "W7ty1LVZMQKOo91rpp6Y9CZGBheD3FCjL2n7" if vulnerable else "placeholder") + "\n"
    ref = "v6" if vulnerable else "de0fac2e4500dabe0009e67214ff5f5447ce83dd"
    return ("name: offline-fixture\non: push\npermissions:\n  contents: read\njobs:\n  check:\n"
            "    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@" + ref +
            "\n        with:\n          persist-credentials: false\n")


def _memory_scope():
    if not (tool := shutil.which("systemd-run")):
        raise ForgeError("sandbox_unavailable", "Acceptance requires a systemd user memory scope.")
    return [tool, "--user", "--scope", "--quiet", "--property=MemoryMax=2G", "--property=MemorySwapMax=0"]


def _scope_env():
    return {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}


def _sandbox():
    tools = {name: shutil.which(name) for name in ("bwrap", "prlimit", "taskset", "timeout")}
    if not all(tools.values()) or not Path("/usr/bin/python3").exists():
        raise ForgeError("sandbox_unavailable", "Acceptance requires bubblewrap, util-linux and system Python.")
    cpus = ",".join(map(str, sorted(os.sched_getaffinity(0))[:2]))
    return [*_memory_scope(), tools["timeout"], "--kill-after=2s", "55s",
            tools["taskset"], "-c", cpus, tools["prlimit"], "--cpu=45",
            "--fsize=4194304", "--", tools["bwrap"], "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent",
            "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "GOMAXPROCS", "2", "--setenv", "RAYON_NUM_THREADS", "2",
            "--size", "16777216", "--tmpfs", "/tmp",
            "--size", "16777216", "--tmpfs", "/scratch", "--setenv", "TMPDIR", "/scratch",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev", "--chdir", "/src"]


def _prove_isolation(repo):
    cap_probe = (
        "from pathlib import Path; p = Path('/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().strip().split('::')[1]); "
        "assert (p/'memory.max').read_text().strip() == '2147483648'; "
        "assert (p/'memory.swap.max').read_text().strip() == '0'"
    )
    cap = subprocess.run(_memory_scope() + ["/usr/bin/python3", "-I", "-c", cap_probe],
                         env=_scope_env(), capture_output=True, timeout=10)
    if cap.returncode:
        raise ForgeError("sandbox_unavailable", f"Memory scope boundary check exited {cap.returncode}.")
    # An unshared network namespace has only loopback. The fixture mount has no write access.
    probe = ("import os,socket; assert socket.if_nameindex() == [(1,'lo')]; "
             "assert not os.path.exists('/home'); "
             "assert os.statvfs('/src').f_flag & os.ST_RDONLY")
    result = subprocess.run(_sandbox() + ["--ro-bind", str(repo), "/src", "--", "/usr/bin/python3", "-c", probe],
                            env=_scope_env(), capture_output=True, timeout=10)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip().splitlines()[-1:]
        raise ForgeError("sandbox_unavailable", f"Sandbox boundary check exited {result.returncode}. {' '.join(reason)[:200]}")
    return {"network": "loopback-only", "source": "read-only", "host_home": "absent", "exit_code": 0,
            "memory_max_bytes": 2 * 1024**3, "swap_max_bytes": 0}


def _findings(name, report, path):
    if name == "gitleaks":
        if any(item.get("Secret") != "REDACTED" for item in report or ()):
            raise ValueError("Scanner output did not redact the fixture credential.")
        rows = [(item["RuleID"], item["File"], item["StartLine"]) for item in report or ()]
        expected = ("github-pat", "secret.credentials.committed", "fixture_token")
    elif name == "fixture-reference":
        rows = [("mutable-checkout", WORKFLOW, item["line"]) for item in report]
        expected = ("mutable-checkout", "ci.dependency.mutable-ref", "jobs/check/checkout")
    else:
        runs = report["runs"]
        if report["version"] != "2.1.0" or not runs or any(
            not run.get("invocations") or not all(i.get("executionSuccessful") is True for i in run["invocations"])
            for run in runs
        ):
            raise ValueError("unsupported or incomplete SARIF")
        rows = [(item["ruleId"], location["artifactLocation"]["uri"], location["region"]["startLine"])
                for run in runs for item in run["results"]
                for location in (item["locations"][0]["physicalLocation"],)]
        expected = ("zizmor/unpinned-uses", "ci.dependency.mutable-ref", "jobs/check/checkout")
    results = []
    for rule, file, line in rows:
        normalized = file.removeprefix("file://").removeprefix("/src/").removeprefix("./")
        if rule != expected[0] or normalized != path or results:
            raise ValueError("Unexpected rule or ambiguous semantic root in fixture output.")
        results.append(Finding(rule, normalized, expected[2], expected[1], line))
    return results


def _scan(root, repo, asset, spec, path, revision, job_id, label, *, reference=False, omit_database=False):
    name = "fixture-reference" if reference else spec["recipe"]
    if reference:
        python = Path("/usr/bin/python3")
        engine = hashlib.sha256(python.read_bytes()).hexdigest()
        version = subprocess.check_output([python, "--version"], text=True).strip()
        rules = hashlib.sha256(REFERENCE_CHECK.encode()).hexdigest()
        mounts, args = [], [str(python), "-I", "-c", REFERENCE_CHECK]
    else:
        binary = app_forge_release.binary(root, spec)
        engine = rules = spec["files"][name]
        version = spec["package"]["version"]
        args = (["/bin/sh", "-c", '/scanner "$@"; code=$?; cat /scratch/report.json && exit "$code"; exit 125',
                 "gitleaks", "dir", "/src", "--redact=100", "--no-banner", "--report-format=json",
                 "--report-path=/scratch/report.json", "--exit-code=10"] if name == "gitleaks"
                else ["/scanner", "--offline", "--no-config", "--format=sarif", "/src"])
        mounts = ["--ro-bind", str(binary), "/scanner"]
    report = advisory_data = None
    started_at, start = _utc(), time.monotonic()
    with tempfile.TemporaryDirectory(dir=root, prefix="scan-") as temporary:
        work = Path(temporary)
        snapshot = work / "source"
        snapshot.mkdir()
        archive = _git(repo, "archive", revision)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(snapshot, filter="data")
        if name in security_baseline.PATHS:
            args, extra_mounts, advisory_data = security_baseline.prepare(
                work, name, path, omit_database=omit_database)
            mounts += extra_mounts
        metrics = work / "usage"
        output = work / "report"
        failure, code, findings = None, None, []
        with output.open("wb") as stream, metrics.open("wb") as counters:
            try:
                result = subprocess.run(
                    [*_sandbox(), "--ro-bind", str(snapshot), "/src", *mounts, "--", "/usr/bin/python3",
                     "-I", "-c", MEASURE_SCAN, *args], env=_scope_env(), stdout=stream,
                    stderr=counters, timeout=SCAN_LIMIT)
                code = result.returncode
            except subprocess.TimeoutExpired:
                failure = "scanner_timeout"
        if failure is None:
            finding_status = {"ruff": 1, "osv-scanner": 1, "gitleaks": 10, "fixture-reference": 10}
            acceptable = {0, finding_status.get(name, 0)}
            if code == 124:
                failure = "scanner_timeout"
            elif code not in acceptable:
                failure = f"scanner_exit_{code}"
            else:
                report = output.read_bytes()
                try:
                    parsed = json.loads(report)
                    if name in security_baseline.PATHS:
                        if name == "osv-scanner" and not advisory_data:
                            raise ValueError("Offline advisory coverage requires the pinned database.")
                        findings = security_baseline.findings(name, parsed, path, snapshot)
                    else:
                        findings = _findings(name, parsed, path)
                    if name != "zizmor" and bool(findings) != (code != 0):
                        raise ValueError("Exit status differs from report.")
                except (ValueError, TypeError, KeyError, IndexError):
                    findings, failure = [], "invalid_or_unmapped_report"
        try:
            user, system, rss = json.loads(metrics.read_text())
        except (ValueError, TypeError):
            user = system = rss = None
        resources = {"wall_seconds": round(time.monotonic() - start, 6), "exit_code": code,
                     "user_cpu_seconds": user, "system_cpu_seconds": system, "max_rss_kib": rss,
                     "scratch_allocated_bytes": sum(p.stat().st_blocks * 512 for p in work.rglob("*") if p.is_file()),
                     "output_bytes": output.stat().st_size, "token_usage": USAGE}
    return observation(asset=asset, job_id=job_id, run_id=f"{job_id}/{label}", revision=revision, engine=name,
                       version=version, engine_sha256=engine, config_sha256=digest(args),
                       rules_sha256=rules, covered=[path] if not failure else [], excluded=["Git history"],
                       status="failed" if failure else "complete", failure=failure, started_at=started_at,
                       finished_at=_utc(), resources=resources, findings=findings,
                       raw_report_sha256=hashlib.sha256(report).hexdigest() if report else None,
                       advisory_db_sha256=hashlib.sha256(advisory_data).hexdigest() if advisory_data else None)


@contextmanager
def _writer(repo, base):
    """The existing acceptance Job owns one checkout for the duration of a fenced edit."""
    with (repo / ".git" / "security-writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield _git(repo, "rev-parse", "HEAD").decode().strip() == base and not _git(repo, "status", "--porcelain")


@contextmanager
def _writers(revisions):
    """Hold all fixture checkout fences before allowing a cross-repository edit."""
    if not revisions:
        raise ValueError("At least one fixture checkout is required.")
    roots = {repo.resolve(strict=True): revision for repo, revision in revisions.items()}
    if len(roots) != len(revisions):
        raise ValueError("A fixture checkout was specified more than once.")
    with ExitStack() as stack:
        acquired = all(stack.enter_context(_writer(repo, roots[repo])) for repo in sorted(roots))
        yield acquired


def acceptance(root, spec, job_id):
    name = spec["recipe"]
    if name not in FIXTURE_PATHS:
        raise ForgeError("input_invalid", "The scanner has no registered fixture adapter.")
    app_forge_release.binary(root, spec)
    path = FIXTURE_PATHS[name]
    asset = Asset("synthetic-installation", "synthetic-tenant", f"fixture:{name}")
    checks, observations = {}, []
    with tempfile.TemporaryDirectory(dir=root, prefix=f"{name}-repo-") as folder:
        repo = Path(folder)
        _git(repo, "init", "-q")
        fixture = repo / path
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_text(_content(name, True))
        base = _commit(repo, "Seeded finding")
        isolation = _prove_isolation(repo)

        def scan(revision, label, **options):
            row = _scan(root, repo, asset, spec, path, revision, job_id, label, **options)
            observations.append(row)
            return row

        first, repeat = scan(base, "seeded"), scan(base, "repeat")
        if name == "zizmor":
            reference = _scan(root, repo, asset, spec, path, base, job_id, "reference", reference=True)
            observations.append(reference)
            merged = project(asset, [first, reference, first])
            checks["two_tools_one_issue"] = (
                len(merged["issues"]) == 1
                and {item["engine"] for item in next(iter(merged["issues"].values()))} == {"zizmor", "fixture-reference"}
                and len(next(iter(merged["issues"].values()))) == 2)
        fixture.write_text("\n" + _content(name, True))
        moved_sha = _commit(repo, "Shift source location")
        moved = scan(moved_sha, "moved")
        with _writers({repo: moved_sha}) as held:
            with _writer(repo, moved_sha) as contender:
                checks["one_writer"] = held and not contender
            if not checks["one_writer"]:
                raise ForgeError("writer_conflict", "Fixture repair could not establish single-writer ownership.")
            fixture.write_text(_content(name, False))
            repaired_sha = _commit(repo, "Correct seeded finding")
        with _writer(repo, moved_sha) as stale:
            checks["stale_writer_refused"] = not stale
        repaired = scan(repaired_sha, "repaired")
        if name == "zizmor":
            fixture.write_text("jobs: [")
            failed = scan(_commit(repo, "Malformed workflow control"), "malformed")
            checks["failed_run_visible"] = failed["status"] == "failed"
        if name == "osv-scanner":
            missing = scan(base, "no-advisory-db", omit_database=True)
            checks["missing_advisory_db_is_incomplete"] = missing["status"] == "failed"
            checks["advisory_db_bound_to_evidence"] = bool(first["tool"]["advisory_db_sha256"])

    observed_ids = [tuple(f["issue_id"] for f in row["findings"]) for row in (first, repeat, moved)]
    checks.update(seeded_detection=len(observed_ids[0]) == 1,
                  stable_identity=observed_ids[0] == observed_ids[1] == observed_ids[2],
                  repeated_report=bool(first["raw_report_sha256"]) and first["raw_report_sha256"] == repeat["raw_report_sha256"],
                  changed_location=bool(first["findings"] and moved["findings"])
                  and first["findings"][0]["line"] != moved["findings"][0]["line"],
                  repaired_control=repaired["status"] == "complete" and not repaired["findings"])
    projection = project(asset, [*observations, first])
    checks["absence_does_not_close"] = len(projection["issues"]) == 1
    corpus = _static_corpus(root, spec, job_id)
    checks["static_corpus"] = corpus["false_positives"] == corpus["false_negatives"] == corpus["incomplete"] == 0
    problems = [name for name, ok in checks.items() if not ok]
    return {"pass": not problems, "problems": problems, "engine": name,
            "runs": len(observations) + len(corpus["observations"]), "static_corpus": corpus,
            "remediation": {"owner_job_id": job_id, "base_revision": moved_sha, "repaired_revision": repaired_sha,
                            "issue_ids": list(projection["issues"])},
            "checks": checks, "isolation": isolation, "observations": observations, "projection": projection}


def _static_corpus(root, spec, job_id):
    from security_corpus import STATIC, freeze

    name = spec["recipe"]
    with tempfile.TemporaryDirectory(dir=root, prefix="evaluation-") as folder:
        targets = Path(folder) / "corpus"
        manifest = freeze(targets)
        results = {"manifest_sha256": digest(manifest), "true_positives": 0, "true_negatives": 0,
                   "false_positives": 0, "false_negatives": 0, "incomplete": 0, "observations": []}
        for repo, path, tool, rule, anchor in STATIC:
            if tool != name:
                continue
            asset = Asset("fixture-installation", "fixture-a", f"fixture:{repo}")
            for variant, revisions in manifest["revisions"].items():
                row = _scan(root, targets / variant / repo, asset, spec, path, revisions[repo],
                            job_id, f"corpus/{variant}/{repo}")
                results["observations"].append(row)
                if row["status"] != "complete":
                    results["incomplete"] += 1
                    continue
                found = {(item["rule"], item["path"], item["anchor"]) for item in row["findings"]}
                expected = {(rule, path, anchor)} if variant == "seeded" else set()
                results["true_positives"] += len(found & expected)
                results["false_positives"] += len(found - expected)
                results["false_negatives"] += len(expected - found)
                results["true_negatives"] += int(not found and not expected)
    return results


def _cpu():
    usage = [resource.getrusage(who) for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    return [sum(getattr(row, key) for row in usage) for key in ("ru_utime", "ru_stime")]


def qualify(destination, names=tuple(FIXTURE_PATHS), *, verify_pinned=False):
    """Run selected recipes through the normal Jobs executor."""
    import aos_jobs
    import app_forge

    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    started_at, start = _utc(), time.monotonic()
    summary = {"started_at": started_at, "token_usage": USAGE, "workbench_token_usage": "unavailable", "recipes": {}}
    stages_to_run = ("install", "verify") if verify_pinned else ("assess", "install", "verify")
    summary["assessment"] = "pinned_replay_only" if verify_pinned else "public_metadata"
    with aos_jobs.isolated_root() as root:
        folder = root / app_forge.RECIPES
        folder.mkdir(parents=True)
        for name in dict.fromkeys(names):
            recipe = f"{name}.recipe.json"
            shutil.copyfile(ROOT / app_forge.RECIPES / recipe, folder / recipe)
            stages = summary["recipes"][name] = []
            for stage in stages_to_run:
                stamp, clock, cpu = _utc(), time.monotonic(), _cpu()
                job, created = app_forge.submit(root, stage, {"recipe": name}, f"security-qualification/{name}/{stage}")
                end_cpu = _cpu()
                entry = {"stage": stage, "job_id": job["id"], "created": created, "status": job["status"],
                         "failure_class": job.get("failure_class"), "detail": job.get("detail"),
                         "started_at": stamp, "finished_at": _utc(), "wall_seconds": round(time.monotonic() - clock, 6),
                         "user_cpu_seconds": round(end_cpu[0] - cpu[0], 6),
                         "system_cpu_seconds": round(end_cpu[1] - cpu[1], 6), "token_usage": job.get("usage")}
                stages.append(entry)
                for artifact in job.get("artifacts") or []:
                    source = root / artifact["path"]
                    shutil.copyfile(source, destination / f"{name}-{source.name}")
                receipt = root / "queue" / "receipts" / f"{job['id']}.md"
                if receipt.exists():
                    shutil.copyfile(receipt, destination / f"{name}-{stage}-job.md")
                if job["status"] != "done":
                    break
                if stage == "assess" and json.loads(
                    (destination / f"{name}-app-forge-assess.json").read_text()
                )["decision"] != "reuse":
                    break
                if stage == "verify":
                    replay, created = app_forge.submit(root, stage, {"recipe": name}, f"security-qualification/{name}/{stage}")
                    entry["same_job_on_replay"] = not created and replay["id"] == job["id"]
        summary["pass"] = bool(summary["recipes"]) and all(len(stages) == len(stages_to_run) and stages[-1]["status"] == "done"
                              and stages[-1]["same_job_on_replay"]
                              for stages in summary["recipes"].values())
        summary["finished_at"] = _utc()
        summary["wall_seconds"] = round(time.monotonic() - start, 6)
        summary["max_child_rss_kib"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        summary["remaining_job_store_bytes"] = sum(p.stat().st_blocks * 512 for p in root.rglob("*") if p.is_file())
    (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory for private acceptance receipts")
    parser.add_argument("--recipe", choices=FIXTURE_PATHS, action="append", help="Qualify a selected scanner")
    parser.add_argument("--verify-pinned", action="store_true",
                        help="Replay pinned install and verification during a public-metadata outage")
    args = parser.parse_args()
    result = qualify(args.destination, args.recipe or tuple(FIXTURE_PATHS), verify_pinned=args.verify_pinned)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["pass"] else 1)
