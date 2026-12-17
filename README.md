# AegisCore

**Pre- and post-execution state assurance for AI-managed 5G cores**

Can the same authorized operation be safe in one network state and disruptive in another? We plan to measure the effect on synthetic subscribers in an isolated Open5GS and UERANSIM lab. The goal is to quantify when a pre-execution check prevents harm and when a post-execution check detects a missed disruption.

## Start here

The [first WSL 2 run](RESULTS.md) passed both container networking checks. To repeat them on Linux or Ubuntu on WSL 2, start Docker with Compose available and run this from the repository root.

```bash
bash scripts/preflight.sh
```

The script checks Compose, creates a temporary TUN interface and sends a message over SCTP between two containers on a private Docker network. The first run may download the pinned Python image. It prints the Git revision and cleans up its test resources on exit.

The next step is to start Open5GS and confirm that a UERANSIM base station completes NG Setup with the AMF. The first 5G milestone is a virtual phone registering, establishing a data session and reaching a local endpoint through its tunnel after a clean restart. The 5G deployment and assurance components are planned.

## Project references

- [Architecture and trust boundaries](ARCHITECTURE.md)
- [Evaluation protocol](EVALUATION_PROTOCOL.md)
- [Collaboration and handoff](AGENTS.md)
