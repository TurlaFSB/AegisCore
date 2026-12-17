# AegisCore

**Pre- and post-execution state assurance for AI-managed 5G cores**

Can the same authorized operation be safe in one network state and disruptive in another? We plan to measure the effect on synthetic subscribers in an isolated Open5GS and UERANSIM lab. The goal is to quantify when a pre-execution check prevents harm and when a post-execution check detects a missed disruption.

## Start here

The current milestone is container networking. From the repository root in Linux or Ubuntu on WSL 2, with Docker Engine and Compose available, run

```bash
bash scripts/preflight.sh
```

The script checks Compose, creates a temporary TUN interface and sends a message over SCTP between two containers on a private Docker network. The first run may download the pinned Python image. It prints the Git revision and cleans up its test resources on exit.

A pass establishes these prerequisites only. The first 5G milestone is a virtual phone registering, establishing a data session and reaching a local endpoint through its tunnel after a clean restart. The 5G deployment and assurance components are planned.

## Project references

- [Architecture and trust boundaries](ARCHITECTURE.md)
- [Evaluation protocol](EVALUATION_PROTOCOL.md)
- [Collaboration and handoff](AGENTS.md)
