"""Damaged-record tests for lab/net/validate.py. No Docker, network or laptop data.

    python3 -m unittest discover -s tests -p test_rehearsal.py -v
    python3 tests/test_rehearsal.py --case sparse     run one case, exit as the validator does
"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

VALIDATOR = Path(__file__).resolve().parent.parent / "lab" / "net" / "validate.py"
RUN = "20261226T000000Z-1234"
UE, EP, GNB, UPF = "10.45.0.2", "10.100.5.10", "10.100.2.2", "10.100.2.7"
INPUTS = ("meta.json", "sent-phone.ndjson", "sent-witness.ndjson", "endpoint.ndjson", "capture.ndjson")


def event(kind, mono, **fields):
    return dict(event=kind, mono=mono, wall=1800000000 + mono, **fields)


def clean():
    """A complete synthetic run: tunnel down from about 110 s to 118 s."""
    meta = dict(run=RUN, ue_ip=UE, endpoint=EP, gnb_n3=GNB, upf_n3=UPF,
                transitions=dict(down_before=110.02, down_after=110.15, up_before=118.25, up_after=118.4))
    phone, witness = [], []
    endpoint = [event("ready", 98)]
    capture = [event("ready", 99, ifname="eth0")]
    capture += [event("health", i, drops=0, unparsed=0) for i in range(100, 164)]
    for rows, name, src, port, start, slots in ((phone, "phone", UE, 41000, 102, 450),
                                                (witness, "witness", "10.100.5.11", 42000, 100, 600)):
        rows.append(event("start", start - 0.2, src=src, sport=port, stream=name, ifindex=3, slots=slots))
        for i in range(slots):
            t = start + i * 0.1
            token = f"aegis {RUN} {name} {i}"
            rows.append(event("tx", t + 0.001, token=token, seq=i, planned=t, done=t + 0.0011, status="sent", error=None))
            through = name == "witness" or not 110.1 <= t < 118.3
            if through:
                endpoint.append(event("received", t + 0.004, token=token, src=src, sport=port))
                rows.append(event("rx", t + 0.008, token=token, peer=EP, peer_port=9000))
            if name == "phone":
                for out in ([True, False] if through else [True]):
                    a, b, x, y, j, k = (GNB, UPF, UE, EP, port, 9000) if out else (UPF, GNB, EP, UE, 9000, port)
                    capture.append(event("gtpu", t + (0.002 if out else 0.006), token=token, outgoing=out,
                                             pkttype=4 if out else 0, src_mac="02420a640202", ttl=64,
                                         outer_src=a, outer_dst=b, inner_src=x, inner_dst=y,
                                         inner_sport=j, inner_dport=k, teid="00000001"))
        rows.append(event("end", t + 1.6, stall=0.101, errors=0, echoes=sum(r["event"] == "rx" for r in rows)))
    endpoint.sort(key=lambda r: r["mono"])
    capture.sort(key=lambda r: r["mono"])
    return meta, {"sent-phone": phone, "sent-witness": witness, "endpoint": endpoint, "capture": capture}


def in_written_order(rows):
    """Put a sender's records in the order it would have written them."""
    rows[1:-1] = sorted(rows[1:-1], key=lambda r: r["done"] if r["event"] == "tx" else r["mono"])


def damage(case, meta, data):
    p, w, e, c = (data[k] for k in ("sent-phone", "sent-witness", "endpoint", "capture"))
    up = next(r for r in c if r.get("outgoing"))
    down = next(r for r in c if r.get("outgoing") is False)
    cut = next(r for r in p if r.get("seq") == 110)
    first_tx, first_rx = p[1], p[2]
    if case in ("receipt_moved", "witness_receipt_moved"):
        name = " phone 0" if case == "receipt_moved" else " witness 0"
        row = next(r for r in e if r.get("token", "").endswith(name))
        e.remove(row)
        e.append(row)
    elif case in ("early_downlink", "late_downlink"):
        down["mono"] += -0.004 if case == "early_downlink" else 0.02
        c.sort(key=lambda r: r["mono"])
    elif case == "direction":
        down["pkttype"] = 4
    elif case == "swap":
        up["token"] = up["token"][:-1] + "999999"
    elif case == "duplicate":
        c.insert(c.index(up), dict(up))
    elif case == "cut_error":
        cut.update(status="error", error="send")
    elif case == "no_cut_tx":
        p.remove(cut)
    elif case == "no_witness":
        w.clear()
    elif case == "real_drop":
        next(r for r in c if r["event"] == "health")["drops"] = 1
    elif case in ("late", "within_deadline", "past_deadline"):
        lag = {"late": 1.2, "within_deadline": 0.999, "past_deadline": 1.001}[case]
        first_rx.update(event("rx", first_tx["mono"] + lag))
        in_written_order(p)
    elif case.startswith("clock_"):
        step, since = {"clock_forward": (2.5, 120), "clock_back": (-1.04, 120),
                       "clock_small": (0.3, 120), "clock_before_probes": (-2.5, 0)}[case]
        for r in (c[:1] if case == "clock_before_probes" else p + w + e + c):
            if r["mono"] >= since:
                r["wall"] += step
    elif case == "hole":
        c[:] = [r for r in c if r["event"] != "health" or r["mono"] == 163]
    elif case == "no_counters":
        for r in c:
            if r["event"] == "health":
                del r["drops"], r["unparsed"]
    elif case == "two_end":
        p.append(p[-1])
    elif case == "wrong_meta":
        p[0].update(stream="witness", ifindex=-2)
    elif case == "wrong_seq":
        first_tx["seq"] = 77
    elif case == "bad_source":
        next(r for r in e if " witness " in r.get("token", "")).update(src=UE, sport=7)
    elif case == "negative_rtt":
        first_rx["mono"] = 101
    elif case in ("stalled_send", "slow_send"):
        last = next(r for r in p if r.get("seq") == 449)
        last["done"] = last["planned"] + (0.6 if case == "stalled_send" else 0.05)
        next(r for r in p if r.get("token") == last["token"] and r["event"] == "rx").update(
            event("rx", last["done"] + 0.001))
    elif case == "ambiguous_reply":
        first_tx["done"] = first_tx["mono"] + 0.015
        first_rx.update(event("rx", first_tx["mono"] + 1.01))
        in_written_order(p)
    elif case in ("lost_receipt", "lost_witness", "cut_edge_receipt", "bad_time"):
        end = {"lost_witness": " witness 0", "cut_edge_receipt": " phone 79"}.get(case, " phone 0")
        receipt = next(r for r in e if r.get("token", "").endswith(end))
        if case == "bad_time":
            receipt.update(event("received", 170))
            e.sort(key=lambda r: r["mono"])
        else:
            e.remove(receipt)
    elif case == "time_shift":
        cut["mono"] = 121
    elif case == "grid":
        first_tx["planned"] = 90
    elif case == "no_teid":
        del up["teid"]
    elif case == "no_endpoint":
        e.clear()
    elif case == "nan":
        first_rx["mono"] = float("nan")
    elif case == "no_capture":
        c.clear()
    elif case == "early_end":
        p[-1]["mono"] = 103
    elif case == "stale_ready":
        c.append(event("ready", 104, ifname="eth9"))
        c.sort(key=lambda r: r["mono"])
    elif case == "sparse":
        w[0]["slots"] = 2
        w[:] = w[:3] + [w[-1]]
    elif case == "bool_seq":
        first_tx["seq"] = False
    elif case == "endpoint_token":
        e[5]["token"] = "aegis"
    elif case == "wrong_peer":
        first_rx["peer"] = "1.2.3.4"
    elif case in ("missing_rx", "dropped_line"):
        p.remove(first_rx)
        if case == "missing_rx":  # never received, so the sender did not count it
            p[-1]["echoes"] -= 1
    elif case == "rx_first":
        p[1], p[2] = p[2], p[1]
    elif case == "socket_error":
        p[-1]["errors"] = 1
    elif case == "early_capture":
        next(r for r in data["capture"] if r["event"] == "gtpu")["mono"] -= 0.2
        c.sort(key=lambda r: r["mono"])
    elif case == "stalled_reader":
        p[-1]["stall"] = 1.1
    elif case in ("p99_limit", "slot_limit"):
        for r in [r for r in p if r["event"] == "tx"][445 if case == "p99_limit" else 449:]:
            r["done"] = r["planned"] + (0.02 if case == "p99_limit" else 0.1)
            next(x for x in p if x.get("token") == r["token"] and x["event"] == "rx").update(
                event("rx", r["done"] + 0.001))
        in_written_order(p)
    elif case == "short_capture":
        next(r for r in p if r.get("seq") == 449)["done"] += 0.05
        rx = next(r for r in p if r.get("token", "").endswith(" phone 449") and r["event"] == "rx")
        rx.update(event("rx", rx["mono"] + 0.05))
        c[:] = [r for r in c if not (r["event"] == "health" and r["mono"] > 147)]
        c.append(event("health", 147.91, drops=0, unparsed=0))
        c.sort(key=lambda r: r["mono"])
    elif case == "bad_meta":
        meta["transitions"]["up_after"] = "soon"
    elif case not in ("clean", "truncated", "duplicate_key"):
        raise SystemExit(f"unknown case {case}")


CASES = {
    "clean": (0, None), "within_deadline": (0, None), "clock_small": (0, None),
    "clock_forward": (2, "E_CLOCK"), "clock_back": (2, "E_CLOCK"), "clock_before_probes": (2, "E_CLOCK"),
    "late": (1, "E_ECHO"), "past_deadline": (1, "E_ECHO"), "duplicate": (1, "E_DUPLICATE_N3"),
    "wrong_peer": (1, "E_PEER"), "missing_rx": (1, "E_ECHO"),
    "swap": (2, "E_UNKNOWN_TOKEN"), "cut_error": (2, "E_PHONE_SEND"), "no_cut_tx": (2, "E_PHONE_SLOTS"),
    "no_witness": (2, "E_MISSING"), "real_drop": (2, "E_CAPTURE_DROP"), "hole": (2, "E_CAPTURE_GAP"),
    "no_counters": (2, "E_FIELDS"), "two_end": (2, "E_PHONE_BOUNDS"), "wrong_meta": (2, "E_FIELDS"),
    "wrong_seq": (2, "E_PHONE_SLOTS"), "bad_source": (2, "E_WITNESS_SOURCE"),
    "negative_rtt": (2, "E_CAUSAL"), "time_shift": (2, "E_PHONE_LATE"), "grid": (2, "E_PHONE_GRID"),
    "no_teid": (2, "E_FIELDS"), "no_endpoint": (2, "E_MISSING"), "nan": (2, "E_PARSE"),
    "no_capture": (2, "E_MISSING"), "early_end": (2, "E_PHONE_BOUNDS"),
    "stale_ready": (2, "E_CAPTURE_READY"), "sparse": (2, "E_WITNESS_SLOTS"), "bool_seq": (2, "E_FIELDS"),
    "endpoint_token": (2, "E_UNKNOWN_TOKEN"), "bad_meta": (2, "E_META"),
    "stalled_send": (2, "E_PHONE_LATE"), "slow_send": (0, None), "ambiguous_reply": (2, "E_SEND_TIMING"),
    "lost_receipt": (2, "E_RECEIPT"), "lost_witness": (2, "E_RECEIPT"), "cut_edge_receipt": (2, "E_RECEIPT"),
    "bad_time": (2, "E_RECEIPT"), "dropped_line": (2, "E_PHONE_COUNT"), "rx_first": (2, "E_PHONE_ORDER"),
    "early_downlink": (2, "E_DOWN_CAUSAL"), "late_downlink": (0, None),
    "direction": (2, "E_CAPTURE_DIRECTION"),
    "receipt_moved": (2, "E_FILE_ORDER"), "witness_receipt_moved": (2, "E_FILE_ORDER"),
    "socket_error": (2, "E_PHONE_SOCKET"), "early_capture": (2, "E_CAUSAL"),
    "stalled_reader": (2, "E_PHONE_STALL"), "p99_limit": (0, None), "slot_limit": (2, "E_PHONE_LATE"),
    "short_capture": (2, "E_CAPTURE_GAP"), "duplicate_key": (2, "E_PARSE"), "truncated": (2, "E_PARSE"),
}


def write(folder, meta, data):
    (folder / "meta.json").write_text(json.dumps(meta))
    for name, rows in data.items():
        if rows:
            (folder / f"{name}.ndjson").write_text("".join(json.dumps(r) + "\n" for r in rows))


def call(folder, *options):
    return subprocess.run([sys.executable, "-I", str(VALIDATOR), *options, str(folder)],
                          capture_output=True, text=True, timeout=60)


def hashes(folder):
    return {n: hashlib.sha256((folder / n).read_bytes()).hexdigest() for n in INPUTS if (folder / n).exists()}


def run_case(case):
    """Return the CLI result, the saved report and whether the inputs were left alone."""
    meta, data = clean()
    damage(case, meta, data)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        write(folder, meta, data)
        if case == "truncated":
            first = call(folder)
            assert first.returncode == 0, "fixture must pass before truncation"
            with (folder / "capture.ndjson").open("a") as handle:
                handle.write("{")
        if case == "duplicate_key":
            path = folder / "capture.ndjson"
            path.write_text(path.read_text().replace('"event": "ready"', '"event": "ready", "event": "ready"', 1))
        before = hashes(folder)
        result = call(folder)
        report = json.loads((folder / "report.json").read_text())
        return result, report, before == hashes(folder)


class Rehearsal(unittest.TestCase):
    def test_cases(self):
        for case, (status, reason) in CASES.items():
            with self.subTest(case):
                result, report, untouched = run_case(case)
                self.assertEqual(result.returncode, status, report["evidence"][:3] + report["path"][:3])
                self.assertEqual(report["verdict"], ["PASS", "FAIL", "INCONCLUSIVE"][status])
                if reason:
                    self.assertIn(reason, report["reasons"])
                self.assertNotIn("E_INTERNAL", report["reasons"])
                self.assertNotIn("Traceback", result.stderr)
                self.assertTrue(untouched)

    def test_corruption_check_rejects_a_swapped_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), *clean())
            self.assertEqual(call(Path(tmp), "--corruption-check").returncode, 0)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--case"] and len(sys.argv) == 3:
        outcome, saved, _ = run_case(sys.argv[2])
        print(f"{sys.argv[2]}: {saved['verdict']} {' '.join(saved['reasons'])}")
        sys.exit(outcome.returncode)
    unittest.main()
