# Results ledger

## Container networking · 2026-12-17

**Pass on one WSL 2 host.** The operator ran [the preflight script at 757d828](https://github.com/TurlaFSB/AegisCore/blob/757d8284d364e4eb99c7c73be4cfaddeca2a9457/scripts/preflight.sh) from Ubuntu 24.04.4 LTS on x86-64. The script created a temporary TUN interface in one container. In a separate test two containers exchanged a one-byte request and one-byte response over SCTP on port 38412.

Run from the repository root with `bash scripts/preflight.sh`. The operator supplied the following terminal output. Working-tree status was unrecorded.

```text
Git revision: 757d828
Docker Compose version v5.8.1
Engine: 29.10.2 Kernel: 6.6.114.1-microsoft-standard-WSL2
Checking TUN creation
PASS: TUN interface created
Checking SCTP between containers
PASS: SCTP request and response between containers
```

This run covers container networking prerequisites. NGAP setup, subscriber registration, PDU session establishment and end-to-end traffic through the UPF still require a 5G testbed run.
