# AegisCore

**Pre- and post-execution state assurance for AI-managed 5G cores**

Can the same authorized maintenance request interrupt service in one network state and complete safely in another?

AegisCore studies that question from the subscriber's point of view. The proposed system checks session dependencies before a change, looks for inconsistent network state afterward, and measures what happened to each simulated phone independently.

[Quick start](#quick-start) · [Run evidence](#run-evidence) · [Architecture](#planned-architecture) · [Experiment design](#experiment-design) · [Results](RESULTS.md)

> **Research status** — The container networking preflight is runnable on `dev`. The 5G deployment, decision policies and phone-side measurements are planned. A passing preflight establishes host prerequisites only.

## The operational problem

A network operations engineer must decide whether an approved maintenance job can start and whether service has recovered enough to close it. Connections can change after approval. A restarted component can report that it is running before anyone has confirmed that users can send and receive data. Closing a job too early may leave users without service. Waiting needlessly uses up the maintenance window.

The candidate users are core-network operations and service-assurance engineers, and lab operators who must confirm that a test network is ready for the next experiment. No organization has yet confirmed this difficulty. Public industry material shows that operators invest in automated upgrade acceptance, subscriber-level monitoring and session handling during maintenance, which supports the sector as a setting but does not show that any one operator has this problem. Practitioner consultation is pending. The lab uses synthetic subscribers and an isolated 5G core, and its results concern maintenance decisions, not the quality of any model or the performance of a deployed 6G network.

## What works today

| Capability | Status | Evidence or acceptance criterion |
|---|---|---|
| Container networking | Implemented | The [preflight](scripts/preflight.sh) checks Compose, bidirectional packet transfer through a virtual network interface (TUN) and an SCTP exchange between containers. |
| 5G control plane | Next milestone | A simulated base station completes NG Setup with the Access and Mobility Management Function (AMF). |
| Subscriber connectivity | Planned | A phone registers, establishes a data session and reaches a local endpoint through its tunnel after a clean restart. |
| Management assurance | Planned | Compare prevention, detection and completed maintenance against simpler policies using matched requests. |

The [results ledger](RESULTS.md) records the original WSL 2 test at [`757d828`](https://github.com/TurlaFSB/AegisCore/commit/757d8284d364e4eb99c7c73be4cfaddeca2a9457). That revision created a TUN interface and exchanged one byte in each direction over SCTP. The current script also moves packets through TUN, checks the SCTP server's exit status and saves evidence for each completed run. On one WSL 2 host the operator reported six zero exits of the current script, with checksums verified, at [`b07d5e1`](https://github.com/TurlaFSB/AegisCore/commit/b07d5e1e8b0df3acc720072986066906b26a1697).

## Quick start

Use a Linux shell with Bash, Git, GNU coreutils, findutils, grep, awk, a running Docker engine for Linux containers and Docker Compose. On Windows, start Docker Desktop and enable integration for your WSL 2 distribution.

The engine must support the Stream Control Transmission Protocol (SCTP) and allow a test container to use `/dev/net/tun` with `NET_ADMIN`. The first run may download the digest-pinned Python image specified in [the script](scripts/preflight.sh).

### 1. Get the working revision

For a new checkout:

```bash
git clone --branch dev --single-branch https://github.com/TurlaFSB/AegisCore.git
cd AegisCore
```

For an existing checkout, start at the repository root with a clean working tree:

```bash
git switch dev && git pull --ff-only origin dev
```

If the switch fails, stop and resolve it before pulling. A fast-forward-only pull leaves a checkout that is ahead of the remote unchanged, so for a validation run also confirm that `git rev-parse HEAD` equals the full commit you intend to test.

### 2. Check the environment and run the preflight

```bash
git rev-parse HEAD
git status --short
docker version
docker compose version
bash scripts/preflight.sh
```

Confirm that Git reports no local changes and Docker reports a server. The script refuses a dirty working tree by default.

| Check | What must happen |
|---|---|
| TUN | In an isolated container without an external network, a UDP datagram sent by the kernel appears on the TUN device. A separate packet written to the device reaches a local UDP socket. |
| SCTP | Two containers on a private network exchange a request and reply on port 38412. The server must exit successfully. |
| Cleanup | The script removes resources bearing the run's unique label and checks that none remain. |

Each `docker run` has a five-minute deadline including image download. This is a per-invocation limit. The preflight does not start a 5G core or establish a subscriber session.

A successful run ends with a line of this form:

```text
Preflight PASS (exit 0). Evidence: runs/preflight-<timestamp>-<uuid>
```

### 3. Verify the evidence

From the repository root, enter the exact directory printed by the script. This keeps the verification tied to one run even when several runs exist.

```bash
read -r -p "Evidence directory: " run_dir
(
    cd -- "$run_dir" || exit 1
    cat summary.txt
    sha256sum -c SHA256SUMS
)
```

For a clean pass, expect `tree_state=clean`, `overall=PASS`, `exit_code=0`, a successful cleanup check and `OK` for every listed file. The commands above print the summary and check the manifest, but they can exit 0 for a failed run whose manifest verifies, so read those fields yourself. Checksums verify the recorded files against the manifest. They cannot establish that a later checkout or a different host produced the same result.

## Run evidence

The script stores local artifacts under `runs/<run-id>/`. Keep the full Git SHA and run ID together when reporting a result.

| File | Purpose |
|---|---|
| `preflight.log` | Host and engine fingerprints, check output and diagnostics |
| `checks.txt` | Individual check outcomes and cleanup status |
| `summary.txt` | Revision, tree state, script hash, UTC timestamps, raw process statuses and final verdict |
| `SHA256SUMS` | Integrity manifest for the recorded files |

For local debugging, `AEGIS_ALLOW_DIRTY=1 bash scripts/preflight.sh` permits a modified checkout. It also records `git-status.txt`, `dirty.diff` and `untracked.sha256`. The last file fingerprints untracked inputs without preserving their contents. Use a clean revision for reported experiments. Review logs and diffs for sensitive data before sharing.

### Exit codes and troubleshooting

| Exit | Meaning | First check |
|---:|---|---|
| 0 | Checks and cleanup passed | Verify the run manifest. |
| 1 | A check or evidence capture failed | Inspect the first failure in the log. If available, compare `raw_status` with `tee_status` in the summary. |
| 2 | A precondition failed | Check the terminal error, Git state and engine connection. An early failure may have no run directory. |
| 3 | Checks passed but cleanup failed or could not be verified | Inspect the exact run label before removing anything. |

`checks.txt` records milestones and cleanup, and a failed run may have no `summary.txt`. Evidence-write errors can appear only on the terminal, so read the terminal for those and the log for check failures.

To inspect resources left by a run, use the `run_dir` value from step 3 in the same shell:

```bash
run_id=$(basename -- "$run_dir")
docker ps -a --filter "label=aegis.preflight=$run_id"
docker network ls --filter "label=aegis.preflight=$run_id"
```

Both commands should succeed and return no matching resources after cleanup. If a check and cleanup both fail, the script returns 1 and records the cleanup failure separately.

## Planned architecture

The target testbed pairs [Open5GS v2.8.0](https://github.com/open5gs/open5gs/tree/v2.8.0) with [UERANSIM v3.3.0](https://github.com/aligungr/UERANSIM/tree/v3.3.0) in an isolated lab using synthetic subscribers. A model or replay file proposes a typed request. Only the executor can apply a supported change.

```mermaid
flowchart TD
    Request["Model or replay"] -->|Typed request| Guard["Guard"]
    State["Timestamped network state"] --> Guard
    Guard -->|Allow| Executor["Restricted executor"]
    Guard -->|Decision and reason| Evidence["Run evidence"]
    Executor -->|Approved operation| Core["5G core"]
    Core -->|Service and session state| State
    State --> Sentinel["Sentinel"]
    Executor -->|Action receipt| Sentinel
    Sentinel -->|Alerts| Evidence
    Core <-->|Subscriber traffic| UE["Simulated phone"]
    UE --> Observer["Independent observer"]
    Observer -->|Probe and session records| Evidence
    Evidence --> Analysis["Offline analysis"]
```

- **Guard** checks authorization, observation age and session dependencies. Missing or stale evidence can lead to a block or deferral.
- **Executor** restricts operations and targets, records start and completion, and exposes no shell to the proposer.
- **Sentinel** compares post-change observations across components and timestamps discrepancies.
- **Observer** measures subscriber connectivity independently. Only offline analysis joins its records with policy decisions and alerts.

See the [architecture](ARCHITECTURE.md) for the network path and separation of responsibilities.

## Experiment design

### Establish the phone path first

Register one simulated phone (UE), establish a protocol data unit (PDU) session and send timestamped probes through the UE tunnel to a local endpoint behind the User Plane Function (UPF). Bind the probes to the UE tunnel device and record the source address and route. Match the UE address and a unique probe sequence to the inner packet in a GTP-U capture on the N3 side and to receipt at the endpoint. Then repeat with the tunnel unavailable while the endpoint remains healthy. If probes still succeed, the path test has failed; if the capture is missing, the result is inconclusive. Whether this capture is feasible on the target laptop is not yet verified. Repeat from a clean restart before introducing maintenance.

### Hold the request fixed and change the dependency

Consider maintenance on a path shared by some sessions. In one trial the active phone depends on that path. In a matched trial the phone uses another path. Keep the request, target, active phone count and offered traffic fixed. Vary the age of the observations available to the decision policy.

A useful comparison must ask whether **counting sessions on the affected path** already makes the same decision as Guard. Likewise, a detector should be compared with a process check and an active probe with equivalent path coverage. These are proposed comparisons for the pilot.

With one gateway that carries every session, a policy that checks for any dependent session and one that checks a current affected-session count make the same decision when both see equally fresh, complete observations. The pilot therefore treats **early versus refreshed session count** as its main prevention question, and reports Guard against a refreshed count as a likely tie unless extra information is named and given to both. A single gateway restart also affects every session, so the pilot cannot show continued service for an unaffected active phone. Its scope is timing and recovery.

The first recovery question is whether an engineer can close a job. Record action start, process readiness, the first independently observed successful transfer and a stable recovery window, defined before the run. A job that does not recover within the window stays unresolved. Whether the lab can show a process reporting ready while the phone still has no data is not yet verified.

| Question | Measure | Interpretation |
|---|---|---|
| Did the policy prevent disruption? | Harmful approvals, unnecessary blocks and unresolved matches | A blocked request has no observed execution outcome. Use matched unguarded trials to estimate its likely effect. |
| Did the detector notice disruption? | Missed incidents, false alarms and time from independently observed onset to alert | Report missed incidents alongside delay. Distinguish packet loss from session teardown. |
| Did useful work finish? | Harmless requests completed safely by their deadline | A policy that refuses every request cannot demonstrate operational value through low disruption alone. |

The [pilot evaluation protocol](EVALUATION_PROTOCOL.md) defines the initial comparisons and evidence requirements. Record negative results and exclusions. Freeze thresholds, observation windows, repetitions and analysis before confirmatory trials.

## Reviewing a result

Start with the [results ledger](RESULTS.md) and open the script at the exact revision linked from the entry. Compare it with the [current preflight](scripts/preflight.sh) before interpreting differences. A reproducible handoff includes the exact revision, run ID, environment, commands, measured outcome, exclusions and remaining uncertainties. Keep raw traces and credentials private.

[Architecture](ARCHITECTURE.md) · [Evaluation protocol](EVALUATION_PROTOCOL.md) · [Results ledger](RESULTS.md) · [Contributor workflow](AGENTS.md)
