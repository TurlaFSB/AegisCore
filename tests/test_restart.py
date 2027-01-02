"""Synthetic records for lab/net/restart.py. No Docker, network or laptop data.

    python3 -m unittest discover -s tests -p test_restart.py -v
"""
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from test_rehearsal import EP, GNB, RUN, UE, UPF, event, write

SCRIPT = Path(__file__).resolve().parent.parent / "lab" / "net" / "restart.py"
ACTION = 117.0          # phone starts at 102, so 15 s of baseline
OUTAGE = (117.3, 135.0)


def stamp(mono):
    when = datetime.fromtimestamp(1800000000 + mono, timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f000Z")


def records(arm, outage):
    meta = dict(run=RUN, ue_ip=UE, endpoint=EP, gnb_n3=GNB, upf_n3=UPF,
                restart=dict(arm=arm, before=ACTION, after=ACTION + 0.5, started_before=stamp(90),
                             started_after=stamp(ACTION + 0.4 if arm == "term" else 90),
                             started_end=stamp(ACTION + 0.4 if arm == "term" else 90)))
    data = {"sent-phone": [], "sent-witness": [], "endpoint": [event("ready", 98)],
            "capture": [event("ready", 99, ifname="eth0")]}
    data["capture"] += [event("health", i, drops=0, unparsed=0) for i in range(100, 200)]
    for name, src, port, start, slots in (("phone", UE, 41000, 102, 800),
                                          ("witness", "10.100.5.11", 42000, 100, 950)):
        rows = data[f"sent-{name}"]
        rows.append(event("start", start - 0.2, src=src, sport=port, stream=name, ifindex=3, slots=slots))
        for i in range(slots):
            t = start + i * 0.1
            token = f"aegis {RUN} {name} {i}"
            rows.append(event("tx", t + 0.001, token=token, seq=i, planned=t, done=t + 0.0011, status="sent", error=None))
            through = name == "witness" or not (outage and outage[0] <= t < outage[1])
            if through:
                data["endpoint"].append(event("received", t + 0.004, token=token, src=src, sport=port))
                rows.append(event("rx", t + 0.008, token=token, peer=EP, peer_port=9000))
            if name == "phone":
                for out in ([True, False] if through else [True]):
                    a, b, x, y, j, k = (GNB, UPF, UE, EP, port, 9000) if out else (UPF, GNB, EP, UE, 9000, port)
                    data["capture"].append(event("gtpu", t + (0.002 if out else 0.006), token=token, outgoing=out,
                                             pkttype=4 if out else 0, src_mac="02420a640202", ttl=64,
                                                 outer_src=a, outer_dst=b, inner_src=x, inner_dst=y,
                                                 inner_sport=j, inner_dport=k, teid="00000001"))
        rows.append(event("end", t + 1.6, stall=0.101, errors=0, echoes=sum(r["event"] == "rx" for r in rows)))
    data["endpoint"].sort(key=lambda r: r["mono"])
    data["capture"].sort(key=lambda r: r["mono"])
    logs = {"ue": [(101, "[nas] [info] PDU Session establishment is successful PSI[1]")],
            "gnb": [(100, "[ngap] [info] NG Setup procedure is successful")],
            "smf": [(90, "PFCP associated"), (ACTION + 17, "No Heartbeat from UPF")]}
    return meta, data, logs


class Restart(unittest.TestCase):
    def run_script(self, arm="term", outage=OUTAGE, change=None):
        meta, data, logs = records(arm, outage)
        if change:
            change(meta, data, logs)
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), meta, data)
            for name, lines in logs.items():
                (Path(tmp) / f"{name}.log").write_text("".join(f"{stamp(t)} {s}\n" for t, s in lines))
            result = subprocess.run([sys.executable, "-I", str(SCRIPT), tmp],
                                    capture_output=True, text=True, timeout=60)
            report = json.loads((Path(tmp) / "report.json").read_text())
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.returncode, 0 if report["verdict"] == "MEASURED" else 2, result.stdout)
        return report

    def test_restart_with_a_known_outage(self):
        report = self.run_script()
        self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
        phone = report["phone"]
        self.assertEqual(phone["lost"], 177)
        self.assertAlmostEqual(phone["first_loss_s"], 0.301, places=2)
        self.assertAlmostEqual(phone["recovered_s"], 18.001, places=2)
        self.assertAlmostEqual(phone["confirmed_s"], 23.001, places=2)
        self.assertEqual(phone["lost_after_recovery"], 0)
        self.assertEqual(report["smf"], [[17.0, "no_heartbeat"]])

    def test_quiet_sham(self):
        report = self.run_script("sham", None)
        self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
        self.assertEqual((report["phone"]["lost"], report["phone"]["first_loss_s"]), (0, None))

    def test_service_that_never_returns_is_measured(self):
        report = self.run_script(outage=(117.3, 900))
        self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
        self.assertIsNone(report["phone"]["recovered_s"])

    def test_old_replies_do_not_count_as_recovery(self):
        def late_start(meta, data, logs):
            # One loss at once, the old UPF answers for 6 s, then the real outage.
            meta["restart"].update(after=ACTION + 8, started_after=stamp(ACTION + 7), started_end=stamp(ACTION + 7))

        report = self.run_script(outage=(123.0, 135.0), change=lambda m, d, g: (
            late_start(m, d, g), self.drop_reply(d, 150)))
        self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
        self.assertAlmostEqual(report["phone"]["recovered_s"], 18.001, places=2)

    def test_a_wall_clock_step_does_not_move_recovery(self):
        # 50 good probes right after the action, then a long outage. Stepping the
        # wall clock by 360 ms must not change which run of replies is chosen.
        def lose(data):
            self.drop_reply(data, 150)
            for slot in range(201, 330):
                self.drop_reply(data, slot)

        def step(meta, data, logs):
            lose(data)
            for rows in data.values():
                for row in rows:
                    if row["mono"] >= 111:
                        row["wall"] += 0.36
            for key in ("started_after", "started_end"):
                meta["restart"][key] = stamp(ACTION + 0.445)

        def early_start(meta, data, logs):
            lose(data)
            for key in ("started_after", "started_end"):
                meta["restart"][key] = stamp(ACTION + 0.085)

        seen = []
        for change in (early_start, step):
            report = self.run_script("term", None, change)
            self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
            seen.append((report["phone"]["recovered_s"], report["phone"]["lost"]))
        self.assertEqual(seen[0], seen[1])
        self.assertAlmostEqual(seen[0][0], 18.001, places=2)

    @staticmethod
    def drop_reply(data, slot):
        token = f"aegis {RUN} phone {slot}"
        data["sent-phone"][:] = [r for r in data["sent-phone"] if not (r["event"] == "rx" and r["token"] == token)]
        data["sent-phone"][-1]["echoes"] -= 1

    def test_a_wrong_source_on_any_receipt_is_reported(self):
        def second(meta, data, logs):
            row = next(r for r in data["endpoint"] if " phone " in r.get("token", ""))
            data["endpoint"].append(dict(row, sport=12345, mono=row["mono"] + 0.001, wall=row["wall"] + 0.001))
            data["endpoint"].sort(key=lambda r: r["mono"])

        report = self.run_script("sham", None, second)
        self.assertTrue(any(line.startswith("E_SOURCE") for line in report["anomalies"]), report["anomalies"][:3])

    def test_one_receipt_must_show_both_time_and_source(self):
        # A wrong-source receipt before the echo and a right-source one after it
        # must not be combined to justify that echo.
        def split(meta, data, logs):
            row = next(r for r in data["endpoint"] if " phone " in r.get("token", ""))
            data["endpoint"].append(dict(row, mono=row["mono"] + 0.05, wall=row["wall"] + 0.05))
            row["sport"] += 1
            data["endpoint"].sort(key=lambda r: r["mono"])

        report = self.run_script("sham", None, split)
        self.assertEqual(report["verdict"], "INCONCLUSIVE")
        self.assertTrue(any(line.startswith("E_RECEIPT") for line in report["evidence"]), report["evidence"][:3])

    def test_a_downlink_must_not_precede_the_receipt_it_answers(self):
        def down(**change):
            def apply(meta, data, logs):
                row = next(r for r in data["capture"] if r["event"] == "gtpu" and not r["outgoing"])
                row["mono"] += change.get("shift", 0)
                row["pkttype"] = change.get("pkttype", row["pkttype"])
                data["capture"].sort(key=lambda r: r["mono"])
            return apply

        for change, code in ((down(shift=-0.004), "E_DOWN_CAUSAL"), (down(pkttype=4), "E_CAPTURE_DIRECTION")):
            report = self.run_script("sham", None, change)
            self.assertTrue(any(line.startswith(code) for line in report["evidence"]), report["evidence"][:3])
        report = self.run_script("sham", None, down(pkttype=3))
        self.assertEqual(report["verdict"], "INCONCLUSIVE")
        self.assertTrue(any(line.startswith("E_CONTRADICT") for line in report["evidence"]))
        self.assertEqual(self.run_script("sham", None, down(shift=0.02))["verdict"], "MEASURED")

    def test_losses_in_flight_at_the_action_are_counted(self):
        report = self.run_script("sham", (116.7, 116.9))
        self.assertEqual(report["verdict"], "MEASURED", report["evidence"][:3])
        self.assertEqual((report["phone"]["lost"], report["phone"]["in_flight_lost"]), (0, 2))

    def test_start_times_must_fit_the_action(self):
        def at(after, end=None):
            return lambda m, d, g: m["restart"].update(started_after=after, started_end=end or after)

        for change in (at("later?"), at(stamp(80)), at(stamp(182)), at(stamp(ACTION + 0.4), stamp(150)),
                       lambda m, d, g: m["restart"].update(after=250)):
            report = self.run_script(change=change)
            self.assertTrue(any(line.startswith("E_ACTION") for line in report["evidence"]), report["evidence"][:3])

    def test_untrustworthy_records(self):
        cases = {
            "E_ACTION": lambda m, d, g: m["restart"].update(started_after=stamp(90), started_end=stamp(90)),
            "E_RADIO": lambda m, d, g: g["ue"].append((120, "Radio link failure detected")),
            "E_BASELINE": lambda m, d, g: m["restart"].update(before=130, after=131),
            "E_WITNESS_PATH": lambda m, d, g: d["sent-witness"].remove(
                next(r for r in d["sent-witness"] if r["event"] == "rx")),
            "E_CONTRADICT": lambda m, d, g: d["endpoint"].remove(
                next(r for r in d["endpoint"] if " phone " in r.get("token", ""))),
            "E_LOG": lambda m, d, g: g["gnb"].clear(),
            "E_RECEIPT": lambda m, d, g: next(
                r for r in d["endpoint"] if " phone " in r.get("token", "")).update(mono=190, wall=1800000190),
            "E_PEER": lambda m, d, g: next(r for r in d["sent-phone"] if r["event"] == "rx").update(peer="10.100.5.99"),
            "E_TEID": lambda m, d, g: next(r for r in d["capture"] if r["event"] == "gtpu").update(teid="invalid"),
            "E_PHONE_SOCKET": lambda m, d, g: d["sent-phone"][-1].update(errors=1),
            "E_CAUSAL": lambda m, d, g: next(r for r in d["capture"] if r["event"] == "gtpu").update(mono=100),
            "E_CAPTURE_DROP": lambda m, d, g: next(r for r in d["capture"] if r["event"] == "health").update(drops=1),
        }
        def in_order(change):
            def apply(meta, data, logs):
                change(meta, data, logs)
                for name in ("endpoint", "capture"):
                    data[name].sort(key=lambda r: r["mono"])
            return apply

        for reason, change in cases.items():
            with self.subTest(reason):
                report = self.run_script(change=in_order(change))
                self.assertEqual(report["verdict"], "INCONCLUSIVE")
                self.assertTrue(any(line.startswith(reason) for line in report["evidence"]), report["evidence"][:3])


if __name__ == "__main__":
    unittest.main()
