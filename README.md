# AegisCore

**Pre- and post-execution state assurance for AI-managed 5G cores**

Can the same authorized operation be safe in one network state and disruptive in another? We plan to measure the effect on synthetic subscribers in an isolated Open5GS and UERANSIM lab. The goal is to quantify when a pre-execution check prevents harm and when a post-execution check detects a missed disruption.

## Start here

The [first WSL 2 run](RESULTS.md) passed both container networking checks. To repeat them on Linux or Ubuntu on WSL 2, start Docker with Compose available and run this from the repository root.

```bash
bash scripts/preflight.sh
```

The script checks Compose, tests UDP packet transfer in both directions through TUN, and verifies an SCTP request, reply and server exit on a private Docker network. Each `docker run` has a five-minute limit including any image pull.

Use a clean tree or set `AEGIS_ALLOW_DIRTY=1` to record local changes. Logs, checks, a summary and checksums go under `runs/<run-id>/`. Exit codes are `0` for success, `1` for check or evidence failure, `2` for a failed precondition and `3` for cleanup failure after successful checks.

The next step is to start Open5GS and confirm that a UERANSIM base station completes NG Setup with the AMF. The first 5G milestone is a virtual phone registering, establishing a data session and reaching a local endpoint through its tunnel after a clean restart. The 5G deployment and assurance components are planned.

## Project references

- [Architecture and trust boundaries](ARCHITECTURE.md)
- [Evaluation protocol](EVALUATION_PROTOCOL.md)
- [Collaboration and handoff](AGENTS.md)
