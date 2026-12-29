"""Offline measurement of one restart run: when the phone lost service and got it back.

    python3 restart.py RUN_DIR      exit 0 MEASURED, 2 INCONCLUSIVE

There is no PASS or FAIL. MEASURED means the records can be trusted, whatever they
show. Nothing here says whether the data session survived.
"""
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate as v  # noqa: E402

PROFILE, SCHEMA = "restart-pilot-v1", 1
SLOTS = {"phone": 800, "witness": 950}
HORIZON = 60.0          # seconds scored after the action
WINDOW = 50             # consecutive good slots that show service is back
SMF_EVENTS = {"no_heartbeat": "No Heartbeat from UPF", "associated": "PFCP associated",
              "restoration": "PFCP restoration"}
RADIO_LOST = ("radio link failure", "signal lost")
SESSION_UP = "PDU Session establishment is successful"
# Each log must show its own setup line, or an empty read would look like a quiet service.
LOG_PROOF = {"smf": "PFCP associated", "ue": SESSION_UP, "gnb": "NG Setup procedure is successful"}


def read_meta(run, digests):
    try:
        meta = v.parse(v.read(run, "meta.json", digests))
        action = meta["restart"]
        ok = (set(meta) == {"run", "ue_ip", "endpoint", "gnb_n3", "upf_n3", "restart"}
              and set(action) == {"arm", "before", "after", "started_before", "started_after"}
              and action["arm"] in ("sham", "term")
              and v.is_kind(action["before"], v.NUMBER) and v.is_kind(action["after"], v.NUMBER)
              and action["before"] <= action["after"]
              and all(type(action[k]) is str and action[k] for k in ("started_before", "started_after"))
              and type(meta["run"]) is str and meta["run"].replace("-", "").isalnum()
              and type(meta["ue_ip"]) is str and meta["ue_ip"].startswith(v.UE_PREFIX)
              and (meta["endpoint"], meta["gnb_n3"], meta["upf_n3"]) == (v.ENDPOINT, v.GNB, v.UPF))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        ok = False
    if not ok:
        raise v.Bad("E_META: meta.json is invalid")
    return meta


def log_lines(run, name, digests):
    """(wall time, text) for each line of a `docker logs --timestamps` file."""
    lines = []
    for line in v.read(run, f"{name}.log", digests).decode("utf-8", "replace").splitlines():
        stamp, _, text = line.partition(" ")
        try:
            when = datetime.fromisoformat(stamp[:19] + "+00:00").timestamp() + float("0" + stamp[19:-1])
        except ValueError:
            raise v.Bad(f"E_LOG: {name}.log has a line without a timestamp") from None
        lines.append((when, text))
    return lines


def match_traffic(report, data, meta):
    """Check the records and return one row per phone slot, or None."""
    problem = report.evidence.append
    ue = meta["ue_ip"]
    offsets = [r["wall"] - r["mono"] for rows in data.values() for r in rows]
    if offsets and max(offsets) - min(offsets) > v.MAX_CLOCK_SHIFT:
        problem(f"E_CLOCK: wall minus monotonic time varied by {max(offsets) - min(offsets):.3f} s")
    ledgers = [v.ledger(report, data[f"sent-{name}"], name, meta["run"], source, SLOTS[name])
               for name, source in (("phone", ue), ("witness", v.WITNESS))]
    if None in ledgers:
        return None
    (phone_start, phone_end, phone), (witness_start, witness_end, witness) = ledgers
    phone_rx = v.echoes(report, data["sent-phone"], phone, phone_end)
    witness_rx = v.echoes(report, data["sent-witness"], witness, witness_end)
    first_any = min(r["mono"] for r in [*phone.values(), *witness.values()])
    last = max(r["mono"] for r in phone.values())

    ready = [r for r in data["endpoint"] if r["event"] == "ready"]
    if len(ready) != 1 or ready[0]["mono"] > first_any:
        problem("E_ENDPOINT_READY: need one endpoint ready record before traffic")
    received, arrived = defaultdict(list), defaultdict(list)
    for r in data["endpoint"]:
        if r["event"] != "received":
            continue
        row = phone.get(r["token"]) or witness.get(r["token"])
        if row is None or r["mono"] < row["mono"]:
            problem(f"E_CAUSAL: endpoint receipt without an earlier send {r['token']!r}")
        else:
            received[r["token"]].append((r["src"], r["sport"]))
            arrived[r["token"]].append(r["mono"])
    v.check_receipts(report, phone, phone_rx, arrived)
    v.check_receipts(report, witness, witness_rx, arrived)

    v.check_capture_health(report, data["capture"], first_any, last)
    up, down = defaultdict(int), defaultdict(int)
    for r in data["capture"]:
        if r["event"] != "gtpu":
            continue
        token = r["token"]
        if token not in phone:
            problem(f"E_UNKNOWN_TOKEN: capture saw unexpected token {token!r}")
            continue
        shape = (r["outgoing"], r["outer_src"], r["outer_dst"], r["inner_src"], r["inner_dst"])
        ports = (r["inner_sport"], r["inner_dport"])
        if shape == (True, v.GNB, v.UPF, ue, v.ENDPOINT) and ports == (phone_start["sport"], v.PORT):
            up[token] += 1
        elif shape == (False, v.UPF, v.GNB, v.ENDPOINT, ue) and ports == (v.PORT, phone_start["sport"]):
            down[token] += 1
        else:
            report.path.append(f"E_SHAPE: wrong direction or addresses for {token!r}")

    wsent = [r["mono"] for r in witness.values()]
    if min(wsent) > min(r["mono"] for r in phone.values()) or max(wsent) < last:
        problem("E_WITNESS_COVER: witness does not cover the whole phone interval")
    for token in witness:
        lags, got = witness_rx.get(token, []), received.get(token, [])
        if len(lags) != 1 or lags[0] > v.DEADLINE or got != [(v.WITNESS, witness_start["sport"])]:
            problem(f"E_WITNESS_PATH: the endpoint or its network was not healthy at {token!r}")

    rows = []
    for token, row in phone.items():
        lags, got = phone_rx.get(token, []), received.get(token, [])
        if lags and not (got and up[token] and down[token]):
            problem(f"E_CONTRADICT: echoed without a matching receipt and N3 record {token!r}")
        if len(lags) > 1 or len(got) > 1 or up[token] > 1 or down[token] > 1:
            report.path.append(f"E_DUPLICATE: {token!r} seen more than once")
        if got and got[0] != (ue, phone_start["sport"]):
            report.path.append(f"E_SOURCE: endpoint saw the wrong source for {token!r}")
        good = bool(lags) and lags[0] <= v.DEADLINE
        rows.append((row["planned"], row["mono"], good, row["mono"] + lags[0] if lags else None))
    return rows


def measure(rows, dispatch):
    """Loss and recovery seen by the phone, in seconds after the action."""
    scored = [r for r in rows if dispatch <= r[1] and r[0] < dispatch + HORIZON]
    lost = [i for i, r in enumerate(scored) if not r[2]]
    result = {"slots": len(scored), "lost": len(lost), "first_loss_s": None, "recovered_s": None,
              "confirmed_s": None, "longest_outage_s": 0.0, "lost_after_recovery": 0}
    if not lost:
        return result
    result["first_loss_s"] = round(scored[lost[0]][1] - dispatch, 3)
    run = longest = 0
    for r in scored:
        run = 0 if r[2] else run + 1
        longest = max(longest, run)
    result["longest_outage_s"] = round(longest * v.INTERVAL, 1)
    for i in range(lost[0] + 1, len(scored) - WINDOW + 1):
        window = scored[i:i + WINDOW]
        if all(r[2] for r in window):
            confirmed = max(window[0][1] + WINDOW * v.INTERVAL, max(r[3] for r in window))
            if confirmed <= dispatch + HORIZON:
                result.update(recovered_s=round(window[0][1] - dispatch, 3),
                              confirmed_s=round(confirmed - dispatch, 3),
                              lost_after_recovery=sum(not r[2] for r in scored[i + WINDOW:]))
                break
    return result


def judge(run, report, out):
    meta = read_meta(run, report.digests)
    report.run, action = meta["run"], meta["restart"]
    out["arm"] = action["arm"]
    out["action_took_s"] = round(action["after"] - action["before"], 3)
    changed = action["started_before"] != action["started_after"]
    if changed != (action["arm"] == "term"):
        report.evidence.append(f"E_ACTION: the {action['arm']} run {'did' if changed else 'did not'} restart the UPF")
    data = {name: v.records(run, name, report.digests) for name in v.KINDS}
    logs = {name: log_lines(run, name, report.digests) for name in ("smf", "ue", "gnb")}
    for name, mark in LOG_PROOF.items():
        if not any(mark in text for _, text in logs[name]):
            report.evidence.append(f"E_LOG: {name}.log lacks its setup line")
    rows = match_traffic(report, data, meta)
    if rows is None:
        return
    dispatch = action["before"]
    base = [r for r in rows if r[0] < dispatch - v.GUARD]
    bad = sum(not r[2] for r in base)
    if len(base) < v.MIN_SLOTS or bad:
        report.evidence.append(f"E_BASELINE: {bad} of {len(base)} probes before the action failed")
    if rows[-1][0] < dispatch + HORIZON:
        report.evidence.append("E_HORIZON: the phone stopped sending before the scored time ended")
    out["phone"] = measure(rows, dispatch)

    if any(mark in text.lower() for name in ("ue", "gnb") for _, text in logs[name] for mark in RADIO_LOST):
        report.evidence.append("E_RADIO: the simulated radio link was lost")
    out["sessions_established"] = sum(SESSION_UP in text for _, text in logs["ue"])
    # Docker stamps log lines with the wall clock; the records give its offset.
    wall = dispatch + data["sent-phone"][0]["wall"] - data["sent-phone"][0]["mono"]
    out["smf"] = [[round(when - wall, 3), name] for when, text in logs["smf"]
                  for name, mark in SMF_EVENTS.items() if mark in text and when >= wall]


def measure_run(run):
    report, out = v.Report(), {}
    try:
        judge(run, report, out)
    except v.Bad as exc:
        report.evidence.append(str(exc))
    except OSError:
        report.evidence.append("E_IO: an input could not be read")
    except Exception as exc:  # never let a bug here look like a measurement
        report.evidence.append(f"E_INTERNAL: {type(exc).__name__}")
    out.update(profile=PROFILE, schema=SCHEMA, run=report.run,
               verdict="INCONCLUSIVE" if report.evidence else "MEASURED",
               evidence=report.evidence, anomalies=report.path, inputs=report.digests)
    return out


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    run = Path(argv[0])
    out = measure_run(run)
    for key in ("arm", "action_took_s", "phone", "sessions_established", "smf"):
        if key in out:
            print(f"{key}: {json.dumps(out[key])}")
    for kind in ("evidence", "anomalies"):
        for line in out[kind][:10]:
            print(f"{kind}: {line}")
        if len(out[kind]) > 10:
            print(f"{kind}: ... and {len(out[kind]) - 10} more")
    try:
        v.save(run, type("Saved", (), {"as_dict": lambda self: out})())
    except OSError:
        print("E_REPORT_IO: report.json could not be written", file=sys.stderr)
        return 2
    print(f"VERDICT: {out['verdict']}")
    return 0 if out["verdict"] == "MEASURED" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
