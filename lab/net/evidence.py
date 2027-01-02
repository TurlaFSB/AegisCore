"""Seal one run folder, and check later that it is whole and unchanged.

    python3 evidence.py seal RUN_DIR      write SHA256SUMS; refuses to replace one
    python3 evidence.py verify RUN_DIR    exit 0 ADMISSIBLE, 2 with the reasons

The seal catches accidental changes: a rerun, an edit, a lost or added file, a
folder under another name. It is not signed, so it does not stop a deliberate one.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

SEAL = "SHA256SUMS"
# The run is complete only with these; summary.txt says whether it counts.
REQUIRED = ("summary.txt", "report.json", "revision.txt", "images.txt", "meta.json",
            "endpoint.ndjson", "capture.ndjson", "sent-phone.ndjson", "sent-witness.ndjson")
STATUS = {"PASS": "0", "MEASURED": "0", "FAIL": "1"}


def digests(run):
    found = {}
    for path in sorted(run.iterdir()):
        if path.name == SEAL:
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{path.name} is not a plain file")
        found[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def seal(run):
    lines = "".join(f"{digest}  {name}\n" for name, digest in digests(run).items())
    with open(run / SEAL, "x") as handle:
        handle.write(lines)
        handle.flush()
        os.fsync(handle.fileno())


def verify(run):
    """Return the reasons this run cannot be used; an empty list means it can."""
    run = run.resolve()
    sealed = dict(line.split("  ", 1)[::-1] for line in (run / SEAL).read_text().splitlines())
    found = digests(run)
    problems = [f"missing since sealing: {n}" for n in sorted(sealed.keys() - found.keys())]
    problems += [f"added since sealing: {n}" for n in sorted(found.keys() - sealed.keys())]
    problems += [f"changed since sealing: {n}" for n in sorted(sealed.keys() & found.keys())
                 if sealed[n] != found[n]]
    problems += [f"never recorded: {n}" for n in REQUIRED if n not in sealed]
    if problems:
        return problems
    summary = dict(line.split("=", 1) for line in (run / "summary.txt").read_text().splitlines())
    report = json.loads((run / "report.json").read_text())
    verdict = summary.get("verdict")
    if summary.get("evidence") != "ok" or summary.get("cleanup") != "ok":
        problems.append("the logs were not all saved or the lab was not torn down")
    if verdict not in STATUS or summary.get("exit") != STATUS[verdict]:
        problems.append(f"verdict {verdict} with exit {summary.get('exit')} is not a usable result")
    if report.get("verdict") != verdict:
        problems.append(f"report.json says {report.get('verdict')}, summary.txt says {verdict}")
    if run.name != f"net-{report.get('run')}":
        problems.append(f"report.json belongs to run {report.get('run')}, not this folder")
    return problems


def main(argv):
    if len(argv) != 2 or argv[0] not in ("seal", "verify"):
        print(__doc__, file=sys.stderr)
        return 2
    run = Path(argv[1])
    try:
        if argv[0] == "seal":
            seal(run)
            return 0
        problems = verify(run)
    except (OSError, ValueError, AttributeError) as exc:
        problems = [f"cannot {argv[0]}: {exc}"]
    for line in problems:
        print(line)
    print("NOT ADMISSIBLE" if problems else "ADMISSIBLE")
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
