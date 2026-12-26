"""Offline check of one rehearsal run directory: every probe is matched by its exact text.

    python3 validate.py RUN_DIR                      exit 0 PASS, 1 FAIL, 2 INCONCLUSIVE
    python3 validate.py --corruption-check RUN_DIR   exit 0 if a damaged copy is rejected
"""
import json
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

GUARD = 0.5          # seconds excluded on each side of a tunnel command
DEADLINE = 1.0       # an echo later than this does not count
MIN_SLOTS = 50       # required in each of the three phases
MAX_P99_LATE = 0.020
EVENTS = ("sent-phone", "sent-witness", "endpoint", "capture")


def records(run, name):
    path = run / f"{name}.ndjson"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class Report:
    def __init__(self):
        self.path, self.evidence, self.phases = [], [], {}

    def verdict(self):
        return "FAIL" if self.path else "INCONCLUSIVE" if self.evidence else "PASS"


def ledger(report, rows, label, run_id):
    """Check one sender's slot ledger and return its tx rows by token."""
    start = [r for r in rows if r["event"] == "start"]
    tx = [r for r in rows if r["event"] == "tx"]
    if len(start) != 1 or not any(r["event"] == "end" for r in rows):
        report.evidence.append(f"{label}: sender did not start and finish exactly once")
        return {}, {}
    start = start[0]
    expected = [f"aegis {run_id} {label} {seq}" for seq in range(start["slots"])]
    if [r["token"] for r in tx] != expected:
        report.evidence.append(f"{label}: slot ledger is incomplete or out of order")
    bad = Counter(r["status"] for r in tx if r["status"] != "sent")
    if bad:
        report.evidence.append(f"{label}: local send problems {dict(bad)}")
    late = sorted(r["mono"] - r["planned"] for r in tx)
    if late and late[min(len(late) - 1, int(len(late) * 0.99))] > MAX_P99_LATE:
        report.evidence.append(f"{label}: p99 send lateness above {MAX_P99_LATE * 1000:.0f} ms")
    return {r["token"]: r for r in tx}, start


def validate(run):
    report = Report()
    meta = json.loads((run / "meta.json").read_text())
    data = {name: records(run, name) for name in EVENTS}
    phone, phone_start = ledger(report, data["sent-phone"], "phone", meta["run"])
    witness, witness_start = ledger(report, data["sent-witness"], "witness", meta["run"])
    if not phone or not witness:
        return report
    if phone_start["src"] != meta["ue_ip"]:
        report.evidence.append("phone: sender address is not the recorded phone address")

    def echoes(rows, sent, label):
        found = defaultdict(list)
        for r in rows:
            if r["event"] != "rx":
                continue
            if r["token"] not in sent:
                report.evidence.append(f"{label}: unexpected reply {r['token']!r}")
            elif (r["peer"], r["peer_port"]) != (meta["endpoint"], 9000):
                report.path.append(f"{label}: reply from wrong peer for {r['token']!r}")
            else:
                found[r["token"]].append(r["mono"] - sent[r["token"]]["mono"])
        return found

    phone_rx = echoes(data["sent-phone"], phone, "phone")
    witness_rx = echoes(data["sent-witness"], witness, "witness")

    if not any(r["event"] == "ready" for r in data["endpoint"]):
        report.evidence.append("endpoint: no ready record")
    received = defaultdict(list)
    for r in data["endpoint"]:
        if r["event"] == "received" and r["token"].split()[1] == meta["run"]:
            received[r["token"]].append((r["src"], r["sport"]))
    for token in received:
        if token not in phone and token not in witness:
            report.evidence.append(f"endpoint: unexpected token {token!r}")

    cap = data["capture"]
    health = [r for r in cap if r["event"] in ("ready", "health")]
    first = min(r["mono"] for r in phone.values())
    last = max(r["mono"] for r in phone.values())
    if not health or health[0]["event"] != "ready" or health[0]["mono"] > first or health[-1]["mono"] < last + DEADLINE:
        report.evidence.append("capture: health records do not cover the whole send interval")
    if any(r.get("drops") or r.get("unparsed") for r in health):
        report.evidence.append("capture: dropped or unparsed packets")

    up, down = defaultdict(int), defaultdict(int)
    ue, endpoint, gnb, upf = meta["ue_ip"], meta["endpoint"], meta["gnb_n3"], meta["upf_n3"]
    for r in cap:
        if r["event"] != "gtpu":
            continue
        token = r["token"]
        if token not in phone:
            report.evidence.append(f"capture: unexpected token {token!r}")
            continue
        shape = (r["outgoing"], r["outer_src"], r["outer_dst"], r["inner_src"], r["inner_dst"])
        if shape == (True, gnb, upf, ue, endpoint) and r["inner_dport"] == 9000 and r["inner_sport"] == phone_start["sport"]:
            up[token] += 1
        elif shape == (False, upf, gnb, endpoint, ue) and r["inner_sport"] == 9000 and r["inner_dport"] == phone_start["sport"]:
            down[token] += 1
        else:
            report.path.append(f"capture: wrong direction or addresses for {token!r}")

    t = meta["transitions"]
    if not first < t["down_before"] <= t["down_after"] < t["up_before"] <= t["up_after"] < last:
        report.evidence.append("tunnel transitions are not inside the send interval")

    def phase(planned):
        if planned < t["down_before"] - GUARD:
            return "base"
        if t["down_after"] + GUARD < planned < t["up_before"] - GUARD:
            return "cut"
        if planned > t["up_after"] + GUARD:
            return "restored"
        return "transition"

    totals = {name: Counter() for name in ("base", "cut", "restored", "transition")}
    for token, row in phone.items():
        name = phase(row["planned"])
        lags = phone_rx.get(token, [])
        got = received.get(token, [])
        totals[name].update(slots=1, echoed=bool(lags), endpoint=bool(got), uplink=up[token] > 0, downlink=down[token] > 0)
        if len(lags) > 1 or len(got) > 1 or up[token] > 1 or down[token] > 1:
            report.path.append(f"{name}: duplicate observation of {token!r}")
        if got and got[0] != (ue, phone_start["sport"]):
            report.path.append(f"{name}: endpoint saw the wrong source for {token!r}")
        if name in ("base", "restored"):
            if not lags or lags[0] > DEADLINE:
                report.path.append(f"{name}: no timely echo for {token!r}")
            if not got:
                report.path.append(f"{name}: endpoint did not receive {token!r}")
            if not up[token] or not down[token]:
                report.evidence.append(f"{name}: N3 observation missing for {token!r}")
        elif name == "cut":
            if lags or got or down[token]:
                report.path.append(f"cut: traffic got through for {token!r}")
            if not up[token]:
                report.evidence.append(f"cut: no N3 uplink observed for {token!r}")
    report.phases = {name: dict(count) for name, count in totals.items()}
    for name in ("base", "cut", "restored"):
        if totals[name]["slots"] < MIN_SLOTS:
            report.evidence.append(f"{name}: only {totals[name]['slots']} slots, need {MIN_SLOTS}")

    wrows = list(witness.values())
    if min(r["planned"] for r in wrows) > first or max(r["planned"] for r in wrows) < last:
        report.evidence.append("witness: does not cover the whole phone interval")
    for token in witness:
        lags = witness_rx.get(token, [])
        if len(lags) != 1 or lags[0] > DEADLINE or len(received.get(token, [])) != 1:
            report.path.append(f"witness: endpoint path not healthy at {token!r}")
    return report


def corruption_check(run):
    """Swap one baseline N3 token for an unsent one; the validator must name both."""
    if validate(run).verdict() != "PASS":
        print("corruption check: skipped, the original does not pass")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "run"
        shutil.copytree(run, copy)
        rows = records(copy, "capture")
        victim = next(r for r in rows if r["event"] == "gtpu" and r["outgoing"])
        old = victim["token"]
        stem, _ = old.rsplit(" ", 1)
        victim["token"] = new = f"{stem} 999999"
        (copy / "capture.ndjson").write_text("".join(json.dumps(r) + "\n" for r in rows))
        report = validate(copy)
    named = any(repr(new) in p for p in report.evidence) and any(
        "missing" in p and repr(old) in p for p in report.evidence)
    ok = report.verdict() != "PASS" and named
    print(f"corruption check: damaged copy {'rejected' if ok else 'NOT rejected'} ({report.verdict()})")
    return 0 if ok else 1


def main(argv):
    if argv[:1] == ["--corruption-check"]:
        return corruption_check(Path(argv[1]))
    run = Path(argv[0])
    report = validate(run)
    for name, count in report.phases.items():
        print(f"{name:<10} " + " ".join(f"{k}={count.get(k, 0)}" for k in ("slots", "echoed", "endpoint", "uplink", "downlink")))
    for kind in ("path", "evidence"):
        problems = getattr(report, kind)
        for line in problems[:10]:
            print(f"{kind} problem: {line}")
        if len(problems) > 10:
            print(f"{kind} problem: ... and {len(problems) - 10} more")
    (run / "report.json").write_text(json.dumps(
        {"verdict": report.verdict(), "phases": report.phases, "path": report.path, "evidence": report.evidence}, indent=1))
    print(f"VERDICT: {report.verdict()}")
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[report.verdict()]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
