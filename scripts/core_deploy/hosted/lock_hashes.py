"""Add every published sha256 to an exact-pin requirements file, so pip can refuse anything else (`pip install --require-hashes`).

Standard library only. Run on a trusted build machine whenever a pin changes; review the diff of the output.
  python3 lock_hashes.py pins.txt > locked.txt     # pins.txt: name==version lines (e.g. `pip freeze` of a known-good environment)
All files of the pinned version are accepted (every platform), so the lock does not depend on the machine that made it. The package index
JSON is the only network access; a file that the index later swaps for different bytes then fails the hash, not the build.
"""
import json
import re
import sys
import urllib.request

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9._!+-]+)\s*(;.*)?$")


def hashes(name: str, version: str) -> list[str]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
        files = json.load(response)["urls"]
    found = sorted({item["digests"]["sha256"] for item in files if not item.get("yanked")})
    if not found:
        raise SystemExit(f"no published files for {name}=={version}")
    return found


def main(path: str):
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = PIN.match(line)
        if not match:
            raise SystemExit(f"not an exact pin: {line!r}")
        name, version, marker = match.group(1), match.group(2), (match.group(3) or "").strip()
        digests = " ".join(f"\\\n    --hash=sha256:{h}" for h in hashes(name, version))
        out.append(f"{name}=={version}{(' ' + marker) if marker else ''} {digests}\n")
    sys.stdout.write("".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
