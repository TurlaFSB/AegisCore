"""Seal one run folder, and check later that it can still be used.

    python3 evidence.py seal RUN_DIR      write SHA256SUMS; refuses to replace one
    python3 evidence.py verify RUN_DIR    exit 0 ADMISSIBLE, 2 with the reasons

The seal catches accidental changes. It is not signed, so it does not stop a
deliberate one, and it cannot show how the run script ended or that no other
attempt was made.
"""
import contextlib
import hashlib
import io
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import restart  # noqa: E402
import validate  # noqa: E402

SEAL = "SHA256SUMS"
PARTIAL = ".SHA256SUMS.partial"
NAME = re.compile(r"[A-Za-z0-9._-]+")
LINE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)")
SUMMARY = re.compile(r"verdict=(\w+)\nevidence=(\w+)\ncleanup=(\w+)\nexit=(\d+)\n")
# Records every run keeps beside the ones the scorer reads.
COMMON = ("summary.txt", "report.json", "verdict.txt", "revision.txt", "images.txt",
          "containers.txt", "ps.txt", "services.log", "down.log")
SCORED = ("meta.json", "sent-phone.ndjson", "sent-witness.ndjson", "endpoint.ndjson", "capture.ndjson")
LOGS = ("smf.log", "ue.log", "gnb.log")
REQUIRED = {"rehearsal": COMMON + SCORED + ("ogstun-cut.txt",),
            "sham": COMMON + SCORED + LOGS,
            "term": COMMON + SCORED + LOGS + ("restart.txt",)}
STATUS = {"rehearsal": {"PASS": "0", "FAIL": "1"}, "sham": {"MEASURED": "0"}, "term": {"MEASURED": "0"}}


def digests(run):
    found = {}
    for path in sorted(run.iterdir()):
        if path.name == SEAL:
            continue
        if not NAME.fullmatch(path.name) or path.name == PARTIAL:
            raise ValueError(f"unexpected file name {path.name!r}")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{path.name} is not a plain file")
        with open(path, "rb") as handle:
            found[path.name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return found


def seal(run):
    """Publish the seal only after it is completely on disk."""
    lines = "".join(f"{digest}  {name}\n" for name, digest in digests(run).items())
    partial = run / PARTIAL
    handle = open(partial, "x")
    try:
        with handle:
            handle.write(lines)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(partial, run / SEAL)  # unlike a rename, never replaces a seal
    finally:
        partial.unlink()


def mode_of(run):
    meta = validate.parse((run / "meta.json").read_bytes())
    if "restart" not in meta:
        return "rehearsal"
    arm = meta["restart"]["arm"]
    if arm not in ("sham", "term"):
        raise ValueError("meta.json names no known arm")
    return arm


def rescore(run, mode):
    """Score the sealed records again, writing nothing."""
    with contextlib.redirect_stdout(io.StringIO()):
        if mode == "rehearsal":
            return validate.validate(run).as_dict()
        return restart.measure_run(run)


def verify(run):
    """Return the reasons this run cannot be used; an empty list means it can."""
    if run.is_symlink() or (run / SEAL).is_symlink():
        return ["the folder or its seal is a link"]
    run = run.resolve()
    text = (run / SEAL).read_text()
    entries = [LINE.fullmatch(line) for line in text.split("\n")[:-1]]
    if not text.endswith("\n") or not all(entries) or len({e[2] for e in entries}) != len(entries):
        return ["the seal is damaged"]
    sealed = {e[2]: e[1] for e in entries}
    found = digests(run)
    problems = [f"missing since sealing: {n}" for n in sorted(sealed.keys() - found.keys())]
    problems += [f"added since sealing: {n}" for n in sorted(found.keys() - sealed.keys())]
    problems += [f"changed since sealing: {n}" for n in sorted(sealed.keys() & found.keys())
                 if sealed[n] != found[n]]
    if problems:
        return problems
    if "meta.json" not in sealed:
        return ["never recorded: meta.json"]
    mode = mode_of(run)
    problems = [f"never recorded: {n}" for n in REQUIRED[mode] if n not in sealed]
    if mode == "sham" and "restart.txt" in sealed:
        problems.append("a sham run holds a restart record")
    if problems:
        return problems

    summary = SUMMARY.fullmatch((run / "summary.txt").read_bytes().decode())
    if not summary:
        return ["summary.txt is not the four expected lines"]
    verdict, evidence, cleanup, status = summary.groups()
    if evidence != "ok" or cleanup != "ok":
        problems.append("the logs were not all saved or the lab was not torn down")
    if STATUS[mode].get(verdict) != status:
        problems.append(f"verdict {verdict} with exit {status} is not a usable {mode} result")
    if not re.fullmatch(r"[0-9a-f]{40}\n\n", (run / "revision.txt").read_text()):
        problems.append("the run was not made from a clean commit")
    if mode == "rehearsal" and verdict == "PASS" and \
            "damaged copy rejected" not in (run / "verdict.txt").read_text():
        problems.append("no record that the damaged copy was rejected")

    report = validate.parse((run / "report.json").read_bytes())
    if report.get("verdict") != verdict:
        problems.append(f"report.json says {report.get('verdict')}, summary.txt says {verdict}")
    if run.name != f"net-{report.get('run')}":
        problems.append(f"report.json belongs to run {report.get('run')}, not this folder")
    canonical = [json.dumps(r, sort_keys=True, allow_nan=False) for r in (report, rescore(run, mode))]
    if canonical[0] != canonical[1]:
        problems.append("report.json does not match what the records give when scored again")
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
    except Exception as exc:  # anything unexpected means the run is not admitted
        problems = [f"cannot {argv[0]}: {type(exc).__name__}: {exc}"]
    for line in problems:
        print(line)
    print("NOT ADMISSIBLE" if problems else "ADMISSIBLE")
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
