"""When would a rule that reads only the detector stream have called the path back?
A diagnostic: it changes no verdict. Standard library only.

    python3 detector.py RUN_DIR     reads meta.json, sent-detector.ndjson, sent-phone.ndjson
"""
import json
import math
import sys
from pathlib import Path

PEER = ("10.100.5.10", 9000)
DEADLINE = 1.0  # seconds, as for the phone


def read(path):
    rows, broken = [], 0
    for line in path.read_text(errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            broken += 1
    return rows, broken


def summarize(rows, phone, action_before, action_after):
    """Times are seconds after the restart command began (or the sham's start)."""
    tx = [r for r in rows if r["event"] == "tx"]
    end = next((r for r in rows if r["event"] == "end"), None)
    sent = {r["token"]: r for r in tx}
    echo = {}  # token -> receipt time of the first reply from the endpoint
    for r in rows:
        if r["event"] == "rx" and r["token"] in sent and (r["peer"], r["peer_port"]) == PEER:
            echo.setdefault(r["token"], r["mono"])
    good = {r["seq"]: echo[r["token"]] for r in tx
            if r["mono"] >= action_after and r["token"] in echo and echo[r["token"]] - r["mono"] <= DEADLINE}
    one = min(good.values(), default=None)
    # Three in a row are known only once the last of the three replies is in.
    three = min((max(good[i], good[i + 1], good[i + 2]) for i in good if i + 1 in good and i + 2 in good),
                default=None)
    late = sorted(r["done"] - r["planned"] for r in tx)
    first = next((r["planned"] for r in phone if r["event"] == "tx"), None)
    offset = None if first is None or not tx else round((tx[0]["planned"] - first) % 0.1 * 1000, 1)

    def after(when):
        return None if when is None else round(when - action_before, 3)

    return {"slots": len(tx), "complete": end is not None, "offset_ms": offset,
            "not_sent": sum(r["status"] != "sent" for r in tx),
            "socket_errors": None if end is None else end["errors"],
            "stall_ms": None if end is None else round(end["stall"] * 1000, 1),
            "p99_late_ms": round(late[math.ceil(0.99 * len(late)) - 1] * 1000, 1) if late else None,
            "one_echo_s": after(one), "three_echo_s": after(three)}


def report(run):
    run = Path(run)
    action = json.loads((run / "meta.json").read_bytes())["restart"]
    rows, broken = read(run / "sent-detector.ndjson")
    found = summarize(rows, read(run / "sent-phone.ndjson")[0], action["before"], action["after"])
    found["broken_lines"] = broken
    for key, value in found.items():
        print(f"detector {key}: {value}")


if __name__ == "__main__":
    report(sys.argv[1])
