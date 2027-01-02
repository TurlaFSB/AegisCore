"""Offline check of one rehearsal run directory: every probe is matched by its exact text.

    python3 validate.py RUN_DIR                      exit 0 PASS, 1 FAIL, 2 INCONCLUSIVE
    python3 validate.py --corruption-check RUN_DIR   exit 0 if a damaged copy is rejected

The records are checked before the path is judged. Anything missing, malformed or
inconsistent gives INCONCLUSIVE, whatever the path appears to show. The expected
schedule and addresses are fixed here and never taken from the files being checked.
"""
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

PROFILE, SCHEMA = "rehearsal-v1", 3
SLOTS = {"phone": 450, "witness": 600}
INTERVAL, START_LEAD, DRAIN = 0.1, 0.2, 1.5
ENDPOINT, GNB, UPF, WITNESS = "10.100.5.10", "10.100.2.2", "10.100.2.7", "10.100.5.11"
UE_PREFIX = "10.45."
PORT = 9000
GUARD = 0.5            # seconds excluded on each side of a tunnel command
DEADLINE = 1.0         # an echo later than this does not count
MIN_SLOTS = 50         # required in each judged phase
MAX_P99_LATE = 0.020
MAX_STALL = 0.25       # 100 ms socket wait plus room for scheduling
MAX_HEALTH_GAP = 1.5
MAX_CLOCK_SHIFT = 0.5   # seconds the wall clock may move against the monotonic clock
MAX_FILE, MAX_RECORD = 16 * 1024 * 1024, 32 * 1024
EPSILON = 1e-6

NUMBER, TEXT, COUNT, FLAG, MAYBE_TEXT = "number", "text", "count", "flag", "maybe text"
PROBE = {
    "start": {"stream": TEXT, "src": TEXT, "sport": COUNT, "slots": COUNT, "ifindex": COUNT},
    "tx": {"token": TEXT, "seq": COUNT, "planned": NUMBER, "done": NUMBER, "status": TEXT, "error": MAYBE_TEXT},
    "rx": {"token": TEXT, "peer": TEXT, "peer_port": COUNT},
    "end": {"stall": NUMBER, "echoes": COUNT, "errors": COUNT},
}
KINDS = {
    "sent-phone": PROBE,
    "sent-witness": PROBE,
    "endpoint": {"ready": {}, "received": {"token": TEXT, "src": TEXT, "sport": COUNT}},
    "capture": {
        "ready": {"ifname": TEXT},
        "health": {"drops": COUNT, "unparsed": COUNT},
        "gtpu": {"token": TEXT, "outgoing": FLAG, "teid": TEXT, "outer_src": TEXT, "outer_dst": TEXT,
                 "inner_src": TEXT, "inner_sport": COUNT, "inner_dst": TEXT, "inner_dport": COUNT,
                 "pkttype": COUNT, "src_mac": TEXT, "ttl": COUNT},
    },
}


class Bad(Exception):
    """An input cannot be admitted. The message never quotes the offending text."""


def reject(*_):
    raise ValueError("forbidden value")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def parse(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject, parse_float=finite)
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def is_kind(value, kind):
    if kind == NUMBER:
        return type(value) in (int, float)
    if kind == TEXT:
        return type(value) is str
    if kind == COUNT:
        return type(value) is int and value >= 0
    if kind == FLAG:
        return type(value) is bool
    return value is None or type(value) is str


def read(run, filename, digests):
    path = run / filename
    if path.is_symlink() or not path.is_file():
        raise Bad(f"E_MISSING: {filename} is missing or not a regular file")
    if path.stat().st_size > MAX_FILE:
        raise Bad(f"E_SIZE: {filename} is too large")
    data = path.read_bytes()
    digests[filename] = hashlib.sha256(data).hexdigest()
    return data


def records(run, name, digests=None):
    data = read(run, f"{name}.ndjson", {} if digests is None else digests)
    if not data.endswith(b"\n"):
        raise Bad(f"E_PARSE: {name}.ndjson is empty or ends inside a record")
    rows = []
    for number, line in enumerate(data[:-1].split(b"\n"), 1):
        where = f"{name}.ndjson line {number}"
        if len(line) > MAX_RECORD:
            raise Bad(f"E_SIZE: {where} is too long")
        try:
            row = parse(line)
        except (ValueError, RecursionError):
            raise Bad(f"E_PARSE: {where} is not a strict JSON object") from None
        fields = KINDS[name].get(row.get("event")) if type(row.get("event")) is str else None
        if fields is None:
            raise Bad(f"E_EVENT: {where} has an unknown event")
        fields = dict(fields, event=TEXT, mono=NUMBER, wall=NUMBER)
        if set(row) != set(fields) or not all(is_kind(row[k], kind) for k, kind in fields.items()):
            raise Bad(f"E_FIELDS: {where} has missing, extra or mistyped fields")
        # Linux packet type 4 is a frame this host sent.
        if row["event"] == "gtpu" and row["outgoing"] != (row["pkttype"] == 4):
            raise Bad(f"E_CAPTURE_DIRECTION: {where} contradicts its own packet type")
        rows.append(row)
    # One process writes each of these files, stamping every record as it writes it.
    if name in ("endpoint", "capture") and any(b["mono"] < a["mono"] for a, b in zip(rows, rows[1:])):
        raise Bad(f"E_FILE_ORDER: {name}.ndjson records are out of time order")
    return rows


def read_meta(run, digests):
    try:
        meta = parse(read(run, "meta.json", digests))
        times = meta["transitions"]
        names = ("down_before", "down_after", "up_before", "up_after")
        ok = (set(meta) == {"run", "ue_ip", "endpoint", "gnb_n3", "upf_n3", "transitions"}
              and set(times) == set(names) and all(is_kind(times[n], NUMBER) for n in names)
              and type(meta["run"]) is str and meta["run"].replace("-", "").isalnum()
              and type(meta["ue_ip"]) is str and meta["ue_ip"].startswith(UE_PREFIX)
              and (meta["endpoint"], meta["gnb_n3"], meta["upf_n3"]) == (ENDPOINT, GNB, UPF)
              and times["down_before"] <= times["down_after"] < times["up_before"] <= times["up_after"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        ok = False
    if not ok:
        raise Bad("E_META: meta.json is invalid")
    return meta


class Report:
    def __init__(self):
        self.path, self.evidence, self.phases, self.digests, self.run = [], [], {}, {}, None

    def verdict(self):
        return "INCONCLUSIVE" if self.evidence else "FAIL" if self.path else "PASS"

    def as_dict(self):
        reasons = sorted({line.split(":", 1)[0] for line in self.evidence + self.path if line.startswith("E_")})
        return {"profile": PROFILE, "schema": SCHEMA, "run": self.run, "verdict": self.verdict(),
                "reasons": reasons, "phases": self.phases, "path": self.path, "evidence": self.evidence,
                "inputs": self.digests}


def ledger(report, rows, stream, run_id, source, slots=None):
    """Check one sender's slot ledger. Returns (start, end, tx by token) or None."""
    code, slots = stream.upper(), slots or SLOTS[stream]
    problem = report.evidence.append
    kinds = [r["event"] for r in rows]
    if kinds.count("start") != 1 or kinds.count("end") != 1 or kinds[0] != "start" or kinds[-1] != "end":
        problem(f"E_{code}_BOUNDS: need one first start and one last end")
        return None
    start, end = rows[0], rows[-1]
    if (start["stream"], start["slots"]) != (stream, slots) or start["ifindex"] < 1 or not 0 < start["sport"] < 65536:
        problem(f"E_{code}_SLOTS: start record does not match the {slots} slot profile")
    if start["src"] != source:
        problem(f"E_{code}_SOURCE: sender address is not the expected one")
    tx = [r for r in rows if r["event"] == "tx"]
    expected = [f"aegis {run_id} {stream} {seq}" for seq in range(slots)]
    if [r["token"] for r in tx] != expected or [r["seq"] for r in tx] != list(range(slots)):
        problem(f"E_{code}_SLOTS: slot ledger is incomplete or out of order")
        return None
    bad = Counter(r["status"] for r in tx if r["status"] != "sent" or r["error"] is not None)
    if bad:
        problem(f"E_{code}_SEND: local send problems {dict(bad)}")
    first = tx[0]["planned"]
    if not -EPSILON <= first - start["mono"] <= START_LEAD + EPSILON:
        problem(f"E_{code}_GRID: first slot does not follow the start record")
    if any(abs(r["planned"] - first - r["seq"] * INTERVAL) > EPSILON for r in tx):
        problem(f"E_{code}_GRID: slots are not on the 100 ms grid")
    late = [round(r["done"] - r["planned"], 6) for r in tx]  # limits are exact, not float noise
    if any(r["mono"] < r["planned"] - EPSILON or r["done"] < r["mono"] for r in tx) or max(late) >= INTERVAL:
        problem(f"E_{code}_LATE: a send started before its slot or ended a whole slot late")
    if sorted(late)[math.ceil(0.99 * len(late)) - 1] > MAX_P99_LATE:
        problem(f"E_{code}_LATE: p99 send lateness above {MAX_P99_LATE * 1000:.0f} ms")
    # One process wrote this file in order: its times cannot go back, and it
    # cannot read a reply before the send of that probe has returned.
    floor, sent = start["mono"], set()
    for r in rows[1:]:
        if r["mono"] < floor - EPSILON or (r["event"] == "rx" and r["token"] not in sent):
            problem(f"E_{code}_ORDER: records are not in the order one sender could write them")
            break
        if r["event"] == "tx":
            sent.add(r["token"])
            floor = r["done"]
        else:
            floor = r["mono"]
    if end["echoes"] != kinds.count("rx"):
        problem(f"E_{code}_COUNT: {kinds.count('rx')} reply lines saved, the sender wrote {end['echoes']}")
    if end["errors"]:
        problem(f"E_{code}_SOCKET: {end['errors']} receive errors, replies may be missing")
    if not 0 <= end["stall"] <= MAX_STALL:
        problem(f"E_{code}_STALL: the sender did not look at its socket for {end['stall']:.3f} s")
    if end["mono"] < tx[-1]["planned"] + INTERVAL + DRAIN - EPSILON or end["mono"] < max(r["mono"] for r in rows):
        problem(f"E_{code}_BOUNDS: the sender ended before its drain finished")
    return start, end, {r["token"]: r for r in tx}


def echoes(report, rows, sent, end):
    found = defaultdict(list)
    for r in rows:
        if r["event"] != "rx":
            continue
        row = sent.get(r["token"])
        if row is None:
            report.evidence.append(f"E_UNKNOWN_TOKEN: unexpected reply {r['token']!r}")
        elif not row["mono"] <= r["mono"] <= end["mono"]:
            report.evidence.append(f"E_CAUSAL: reply outside its send-to-end interval for {r['token']!r}")
        elif (r["peer"], r["peer_port"]) != (ENDPOINT, PORT):
            report.path.append(f"E_PEER: reply from wrong peer for {r['token']!r}")
        else:
            if r["mono"] - row["mono"] > DEADLINE >= r["mono"] - row["done"]:
                report.evidence.append(f"E_SEND_TIMING: cannot tell if the reply was on time for {r['token']!r}")
            found[r["token"]].append(r["mono"] - row["mono"])
    return found


def check_receipts(report, sent, replies, received, source):
    """An echo needs one endpoint receipt from its sender, between its send and its reply."""
    for token, lags in replies.items():
        sent_at = sent[token]["mono"]
        if not any(sent_at <= when <= sent_at + min(lags) and (src, sport) == source
                   for when, src, sport in received.get(token, [])):
            report.evidence.append(f"E_RECEIPT: echo without a matching endpoint receipt for {token!r}")


def check_downlink(report, token, sent_at, lag, receipts, source, seen):
    """A downlink supports an echo only if it was not seen before the endpoint had the probe."""
    got = [when for when, src, sport in receipts if sent_at <= when <= sent_at + lag and (src, sport) == source]
    if got and seen and max(seen) < min(got):
        report.evidence.append(f"E_DOWN_CAUSAL: downlink seen only before the endpoint receipt of {token!r}")


def check_capture_health(report, cap, first_send, last_send):
    problem = report.evidence.append
    ready = [r for r in cap if r["event"] == "ready"]
    health = [r for r in cap if r["event"] in ("ready", "health")]
    if len(ready) != 1 or health[0] is not ready[0] or not ready[0]["ifname"] or ready[0]["mono"] > first_send:
        problem("E_CAPTURE_READY: need exactly one ready record before the first send")
        return
    times = [r["mono"] for r in health]
    gaps = [b - a for a, b in zip(times, times[1:])]
    needed = last_send + DEADLINE
    if times[-1] < needed:
        problem("E_CAPTURE_GAP: health records stop before the last deadline")
    if any(gap <= 0 for gap in gaps) or any(gap > MAX_HEALTH_GAP and a < needed for a, gap in zip(times, gaps)):
        problem("E_CAPTURE_GAP: health records are out of order or have a gap")
    if any(r["drops"] or r["unparsed"] for r in health[1:]):
        problem("E_CAPTURE_DROP: dropped or unparsed packets")


def judge(run, report):
    meta = read_meta(run, report.digests)
    report.run = meta["run"]
    data = {name: records(run, name, report.digests) for name in KINDS}
    ue = meta["ue_ip"]
    # All containers share one kernel clock. UERANSIM times its radio link by the wall
    # clock, so a jump can drop the link for reasons unrelated to the path under test.
    offsets = [r["wall"] - r["mono"] for rows in data.values() for r in rows]
    if offsets and max(offsets) - min(offsets) > MAX_CLOCK_SHIFT:
        report.evidence.append(f"E_CLOCK: wall minus monotonic time varied by {max(offsets) - min(offsets):.3f} s")
    phone_ledger = ledger(report, data["sent-phone"], "phone", meta["run"], ue)
    witness_ledger = ledger(report, data["sent-witness"], "witness", meta["run"], WITNESS)
    if phone_ledger is None or witness_ledger is None:
        return
    phone_start, phone_end, phone = phone_ledger
    witness_start, witness_end, witness = witness_ledger
    phone_rx = echoes(report, data["sent-phone"], phone, phone_end)
    witness_rx = echoes(report, data["sent-witness"], witness, witness_end)
    first = min(r["mono"] for r in phone.values())
    last = max(r["done"] for r in phone.values())  # the latest the last probe can have left
    first_any = min(first, min(r["mono"] for r in witness.values()))

    ready = [r for r in data["endpoint"] if r["event"] == "ready"]
    if len(ready) != 1 or ready[0]["mono"] > first_any:
        report.evidence.append("E_ENDPOINT_READY: need one endpoint ready record before traffic")
    received = defaultdict(list)  # token -> (mono, src, sport)
    for r in data["endpoint"]:
        if r["event"] != "received":
            continue
        row = phone.get(r["token"]) or witness.get(r["token"])
        if row is None:
            report.evidence.append(f"E_UNKNOWN_TOKEN: endpoint saw unexpected token {r['token']!r}")
        elif r["mono"] < row["mono"]:
            report.evidence.append(f"E_CAUSAL: endpoint receipt before the send of {r['token']!r}")
        else:
            received[r["token"]].append((r["mono"], r["src"], r["sport"]))
    check_receipts(report, phone, phone_rx, received, (ue, phone_start["sport"]))
    check_receipts(report, witness, witness_rx, received, (WITNESS, witness_start["sport"]))

    check_capture_health(report, data["capture"], first_any, last)

    up, down = defaultdict(int), defaultdict(int)
    down_at = defaultdict(list)
    for r in data["capture"]:
        if r["event"] != "gtpu":
            continue
        token = r["token"]
        if token not in phone:
            report.evidence.append(f"E_UNKNOWN_TOKEN: capture saw unexpected token {token!r}")
            continue
        if len(r["teid"]) != 8 or any(c not in "0123456789abcdef" for c in r["teid"]):
            report.evidence.append(f"E_TEID: no valid tunnel identifier for {token!r}")
        if r["mono"] < phone[token]["mono"]:
            report.evidence.append(f"E_CAUSAL: captured before the send of {token!r}")
        shape = (r["outgoing"], r["outer_src"], r["outer_dst"], r["inner_src"], r["inner_dst"])
        ports = (r["inner_sport"], r["inner_dport"])
        if shape == (True, GNB, UPF, ue, ENDPOINT) and ports == (phone_start["sport"], PORT):
            up[token] += 1
        elif r["pkttype"] == 0 and shape == (False, UPF, GNB, ENDPOINT, ue) and ports == (PORT, phone_start["sport"]):
            down[token] += 1
            down_at[token].append(r["mono"])
        else:
            report.path.append(f"E_SHAPE: wrong direction or addresses for {token!r}")

    t = meta["transitions"]
    if not first < t["down_before"] or not t["up_after"] < last:
        report.evidence.append("E_TRANSITION: tunnel commands are not inside the send interval")

    def phase(when):
        if when < t["down_before"] - GUARD:
            return "base"
        if t["down_after"] + GUARD < when < t["up_before"] - GUARD:
            return "cut"
        if when > t["up_after"] + GUARD:
            return "restored"
        return "transition"

    totals = {name: Counter() for name in ("base", "cut", "restored", "transition")}
    for token, row in phone.items():
        # Planned, send start and send end must all agree, or the slot is not judged.
        name = phase(row["planned"])
        if phase(row["mono"]) != name or phase(row["done"]) != name:
            name = "transition"
        lags = phone_rx.get(token, [])
        got = received.get(token, [])
        totals[name].update(slots=1, echoed=bool(lags), ontime=bool(lags) and lags[0] <= DEADLINE,
                            endpoint=bool(got), uplink=up[token] > 0, downlink=down[token] > 0)
        if len(lags) > 1 or len(got) > 1:
            report.path.append(f"E_DUPLICATE: {name}: {token!r} delivered more than once")
        if up[token] > 1 or down[token] > 1:
            report.path.append(f"E_DUPLICATE_N3: {name}: {token!r} seen more than once on N3")
        if any(entry[1:] != (ue, phone_start["sport"]) for entry in got):
            report.path.append(f"E_SOURCE: {name}: endpoint saw the wrong source for {token!r}")
        if name in ("base", "restored"):
            if lags:
                check_downlink(report, token, row["mono"], min(lags), got,
                               (ue, phone_start["sport"]), down_at[token])
            if not lags or lags[0] > DEADLINE:
                report.path.append(f"E_ECHO: {name}: no timely echo for {token!r}")
            if not got:
                report.path.append(f"E_ENDPOINT: {name}: endpoint did not receive {token!r}")
            if not up[token] or not down[token]:
                report.evidence.append(f"E_N3_MISSING: {name}: N3 observation missing for {token!r}")
        elif name == "cut":
            if lags or got or down[token]:
                report.path.append(f"E_LEAK: cut: traffic got through for {token!r}")
            if not up[token]:
                report.evidence.append(f"E_N3_MISSING: cut: no N3 uplink observed for {token!r}")
    report.phases = {name: dict(count) for name, count in totals.items()}
    for name in ("base", "cut", "restored"):
        if totals[name]["slots"] < MIN_SLOTS:
            report.evidence.append(f"E_PHASE_SIZE: {name}: only {totals[name]['slots']} slots, need {MIN_SLOTS}")

    wsent = [r["mono"] for r in witness.values()]
    if min(wsent) > first or max(wsent) < last:
        report.evidence.append("E_WITNESS_COVER: witness does not cover the whole phone interval")
    for token in witness:
        lags = witness_rx.get(token, [])
        got = received.get(token, [])
        if any(entry[1:] != (WITNESS, witness_start["sport"]) for entry in got):
            report.evidence.append(f"E_WITNESS_SOURCE: receipt is not from the witness at {token!r}")
        if len(got) > 1:
            report.path.append(f"E_WITNESS_PATH: repeated delivery at {token!r}")
        if len(lags) != 1 or lags[0] > DEADLINE or not got:
            report.path.append(f"E_WITNESS_PATH: endpoint path not healthy at {token!r}")


def validate(run):
    report = Report()
    try:
        judge(run, report)
    except Bad as exc:
        report.evidence.append(str(exc))
    except OSError:
        report.evidence.append("E_IO: an input could not be read")
    except Exception as exc:  # never let a validator bug look like a path failure
        report.evidence.append(f"E_INTERNAL: {type(exc).__name__}")
    return report


def save(run, report):
    """Replace report.json atomically so an earlier PASS cannot survive.

    A sealed run is left as it was: scoring it again only prints.
    """
    if (run / "SHA256SUMS").exists():
        print("sealed run: report.json not rewritten")
        return
    fd, name = tempfile.mkstemp(dir=run, prefix=".report-")
    with os.fdopen(fd, "w") as handle:
        json.dump(report.as_dict(), handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(name, run / "report.json")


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
    if len(argv) == 2 and argv[0] == "--corruption-check":
        return corruption_check(Path(argv[1]))
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    run = Path(argv[0])
    report = validate(run)
    for name, count in report.phases.items():
        print(f"{name:<10} " + " ".join(
            f"{k}={count.get(k, 0)}" for k in ("slots", "echoed", "ontime", "endpoint", "uplink", "downlink")))
    for kind in ("evidence", "path"):
        problems = getattr(report, kind)
        for line in problems[:10]:
            print(f"{kind} problem: {line}")
        if len(problems) > 10:
            print(f"{kind} problem: ... and {len(problems) - 10} more")
    try:
        save(run, report)
    except OSError:
        print("E_REPORT_IO: report.json could not be written", file=sys.stderr)
        return 2
    print(f"VERDICT: {report.verdict()}")
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[report.verdict()]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
