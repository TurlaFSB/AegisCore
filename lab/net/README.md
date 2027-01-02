# Phone-path measurement rehearsal

One Open5GS core, one UERANSIM gNB and UE with one synthetic subscriber, and one UDP endpoint. The rehearsal checks the measuring equipment before any restart experiment: fixed-rate probes, a capture that does not live in the function to be restarted, and an offline check that matches every probe by its exact text. The rehearsal restarts nothing and makes no recovery claim; the restart pilot below is a separate mode.

```bash
bash lab/net/lab.sh            # one rehearsal, about two minutes of probing and setup; tears the lab down
KEEP=1 bash lab/net/lab.sh     # leave it running for inspection
```

To remove a kept or stuck lab:

```bash
OPEN5GS_IMAGE=x UERANSIM_IMAGE=x docker compose -p aegis-net -f lab/net/compose.yaml down -v
```

Run it from a clean checkout with both lab images present (see [`../README.md`](../README.md)). It needs `jq`, `python3`, `flock`, and `/dev/net/tun` and SCTP in the Docker VM. Set `AEGIS_ALLOW_DIRTY=1` to run uncommitted changes; the changes are listed in `revision.txt`. `OPEN5GS_IMAGE` and `UERANSIM_IMAGE` select other tags; only the two default tags are compared with a recorded image ID.

## Path

```
phone (uesimtun0) -> UE -> gNB ==N3 GTP-U==> UPF (ogstun) -> endpoint
```

| Network | Subnet | Members |
|---|---|---|
| sbi | 10.100.0.0/24 | core functions, MongoDB |
| n2 | 10.100.1.0/24 | gNB, AMF |
| n3 | 10.100.2.0/24 | gNB, UPF |
| n4 | 10.100.3.0/24 | SMF, UPF |
| radio | 10.100.4.0/24 | gNB, UE (simulated radio) |
| n6 | 10.100.5.0/24 | UPF, endpoint, witness |

The phone pool is 10.45.0.0/16. There is no NAT: the endpoint routes that pool through the UPF, so it logs the phone's own address.

All networks except n6 are `internal`. n6 cannot be: Docker then drops packets carrying phone addresses. Instead the UPF, endpoint and witness have their default route removed, and each refuses to start if removal fails. Before any probe the script checks all three: no IPv4 or IPv6 default route, a documentation address unreachable, and the phone's address routed through ogstun at the UPF and back through the UPF at the endpoint. Any check that fails or cannot run stops the lab (`tests/test_isolation.py`). These are spot checks of the default routes, one address and the phone's two routes; they do not prove that no other route out exists. Removing the default route leaves the bridge: the host's address on n6 stays reachable, and a process with `NET_ADMIN` could add a route again.

## What one run does

The witness (on n6) and the phone each send one numbered probe every 100 ms, without waiting for replies. After about 8 s the UPF tunnel device is taken down for about 8 s, then restored. Capture runs at the gNB and records GTP-U in both directions, with each frame's packet type, source MAC address and TTL.

`validate.py` then reads only the saved records. It first checks the records themselves: strict JSON with exactly the expected fields, the full 450 and 600 slot lists on a 100 ms grid, times in a possible order, unbroken capture health, and wall minus monotonic time that varies by at most 0.5 s across all records. Every send call must return within its 100 ms slot (this bounds when the probe left; it is not the time it left), each sender's records must be in an order one process could write them, it must have looked at its socket at least every 250 ms, it must have had no receive errors, and it must have saved as many reply lines as it counted. A captured packet may not predate the send of its probe. Also, a reply that is on time only if counted from the end of its send is ambiguous, and every echo needs one endpoint receipt that is both from its sender's address and port and between its send and its reply. Only a downlink captured as addressed to the gNB (packet type 0) counts as a reply, and a downlink seen only before that receipt does not count, and a capture record whose direction contradicts its packet type is rejected, as are endpoint or capture records out of time order. Any fault there gives INCONCLUSIVE, whatever the path appears to show. Probes within 0.5 s of a tunnel command, or whose planned time, send start and send end do not fall in the same phase, are not judged for success, though duplicates and wrong sources still count. Each other phase needs at least 50. `python3 -m unittest discover -s tests` runs the damaged-record cases without Docker.

| Phase | Required for every probe |
|---|---|
| base, restored | one echo within 1 s, one endpoint receipt from the phone's address, one uplink and one downlink G-PDU |
| cut | one uplink G-PDU; no echo, no endpoint receipt, no downlink |
| witness, whole run | one echo within 1 s and one endpoint receipt |

It also requires no local send errors or skipped slots, 99th percentile send lateness of 20 ms or less, and a capture that reports at least every 1.5 s with no dropped or unreadable packets. After a PASS the script changes one captured probe number in a copy of the records; the check must reject that copy.

Exit status 0 is PASS, 1 is FAIL (trustworthy records show the path did not behave), 2 is INCONCLUSIVE (the records cannot be trusted), a lab that did not come up, or a failed teardown. `summary.txt` records the verdict, whether the container list and service logs were saved, and the teardown separately. `report.json` is written before the logs are saved and the lab is torn down, so it does not say on its own whether a run counts. Use a run only if `summary.txt` is complete, its exit status matches its verdict, `evidence=ok` and `cleanup=ok`, and the report names the same run. `evidence=ok` means the log commands succeeded, not that every service's log is complete; check `services.log` before relying on a service having logged nothing. `routes.txt` is for diagnosis; isolation rests on the lookups. A run with unsaved logs, an interrupted run, a validator result without its matching report, or a failed self-check is INCONCLUSIVE, never PASS or FAIL.

The last step writes `SHA256SUMS` over every file in the run folder. Before using a run:

```bash
python3 lab/net/evidence.py verify runs/net-<id>
```

It prints ADMISSIBLE only if the files match the seal, the records that mode needs are there, the run came from a clean commit, `summary.txt` has its four lines with a usable verdict, and scoring the records again gives exactly the saved report. Scoring a sealed run again prints the result and leaves `report.json` alone. The seal is not signed: it catches mistakes, not deliberate tampering. It also cannot show how the script itself ended or that no other attempt was made, so keep a list of every attempt. Runs made before the seal existed cannot be verified.

## Restart pilot

```bash
bash lab/net/lab.sh restart sham   # same run, no action
bash lab/net/lab.sh restart term   # restart the UPF container once: SIGTERM, 10 s grace
```

The phone sends for 80 s and the witness for 95 s. About 15 s after the phone starts, `term` restarts the UPF and `sham` does nothing. The isolation checks run again after the probes. `restart.py` then measures what the phone saw. Times are relative to `T`, the moment before the restart command was issued.

- Scored probes are those sent from `T` up to 60 s after it. A probe is lost if no echo arrived within 1 s.
- Baseline probes are those whose 1 s deadline passed before `T`. Probes still in flight at `T` are counted apart as `in_flight_lost`.
- Recovery is the first run of 50 consecutive good probes after a loss, sent after the restart command returned, held for 5 s and confirmed within the 60 s. Echoes from the old UPF cannot count. It is therefore the first qualifying service seen after the command returned, not the moment the UPF became ready: service that began earlier is not credited. UPF start times and SMF log times come from the wall clock and are checks and diagnostics only.
- `longest_miss_run` is a count of consecutive lost probes, not an exact outage length.
- It also lists when the SMF logged a missed heartbeat, an association and a restoration attempt, and counts PDU session establishments logged by the UE. A logged attempt does not show that restoration succeeded.

The result is MEASURED or INCONCLUSIVE, never PASS or FAIL. A failed probe before the action, an unhealthy witness, a lost radio link anywhere in the run, a reply from the wrong peer, an echo without its endpoint receipt and N3 records, UPF start times that do not fit the command (or change again afterwards), or any record fault of the rehearsal gives INCONCLUSIVE. A sham with losses is still MEASURED. Nothing here shows that a data session survived.

## Detector probe

In restart runs (`sham` and `term`) the phone also sends a second stream, 50 ms off the first. A closure rule is to read this stream, while the first stream stays the record of what happened. The endpoint echoes detector probes without logging them and the N3 capture ignores them, so the scored records and the scorer are unchanged. `sent-detector.ndjson` holds the stream and `detector.txt` reports when one echo, and three in a row, were first seen for probes sent after the command returned. It changes no verdict and no admission rule. A run with the detector carries more probe traffic than one without, so do not pool the two.

## N4 diagnostic

A recorder in the SMF's network namespace saves the PFCP messages to `n4.ndjson`, and `n4.txt` says whether a session setup, a restore request and its accepting reply were seen for the phone's address. The restore must carry the same SMF session identifier as the setup. It changes no verdict and no admission rule, a failure only prints a warning, and a missing reply is not evidence that none was sent. A restore is expected only after a restart (`term`). The records contain session identifiers; keep them private. `python3 -I lab/net/n4.py report <run folder>` repeats the report.

## Evidence

`runs/net-<id>/` (gitignored) holds `summary.txt`, `links.txt` (N3 interface and neighbour addresses before and after), `verdict.txt`, `report.json`, `meta.json` (run ID and tunnel command times), `revision.txt`, `images.txt`, `containers.txt`, `routes.txt`, the `sent-*`, `capture` and `endpoint` records, and the service logs.

## Limits

- Taking the tunnel device down is a test of the measurement path. It is not a UPF failure or restart.
- The capture shows what left and reached the gNB. It does not show what happened inside the UPF.
- Nothing here tracks registration or PDU session events, so it cannot say whether a session survived anything.
- The capture, phone and endpoint share one host and one clock.
- The subscriber keys are the public UERANSIM example values. Never use real subscriber data.
