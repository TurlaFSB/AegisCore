# Results ledger

## Container networking, current preflight · 2026-12-19

**Pass on one WSL 2 host, six runs.** The operator ran [the preflight script at b07d5e1](https://github.com/TurlaFSB/AegisCore/blob/b07d5e1e8b0df3acc720072986066906b26a1697/scripts/preflight.sh) with `bash scripts/preflight.sh` from the root of a clean checkout of `dev`. The operator reported that all six runs exited 0 and that label-filtered container and network listings were empty afterwards. As of `cc4f01a`, `scripts/preflight.sh` is byte-identical to the validated revision (SHA-256 `77a7a48891e54fd8446c77fe2dca27dd7c1fa742b8fa1437a5018f0d656abcdd`), and the later commits change documentation only.

The operator's prompt shows the checkout under `/mnt/d`, a Windows drive mount. Git reported no local changes before the first run. File-mode handling on that mount was not isolated.

| Run | Run ID | Result | Evidence reviewed |
|---:|---|---|---|
| 1 | `preflight-20261219T123728Z-86b4af72-4a90-43b6-acfc-43373404c9dc` | PASS, exit 0, 6 s | Operator's terminal output including `summary.txt`; checksums reported OK |
| 2 | `preflight-20261219T123914Z-7534c71c-cc15-47d9-8006-876b2ecebbe2` | One of five loop exits, all 0; mapping not recorded | Checksum reported OK; summary not supplied |
| 3 | `preflight-20261219T123920Z-9a36fda3-05bf-4540-9258-d346cf60b61e` | One of five loop exits, all 0; mapping not recorded | Checksum reported OK; summary not supplied |
| 4 | `preflight-20261219T123925Z-ed3df5cd-416e-4144-a561-5ca6b7e1b293` | One of five loop exits, all 0; mapping not recorded | Checksum reported OK; summary not supplied |
| 5 | `preflight-20261219T123931Z-a6c9a3e4-3d1c-4a7f-8984-65477f7de8ad` | One of five loop exits, all 0; mapping not recorded | Checksum reported OK; summary not supplied |
| 6 | `preflight-20261219T123939Z-38a34835-db5b-42de-b1d4-8261c7b4214a` | One of five loop exits, all 0; mapping not recorded | Checksum reported OK; summary not supplied |

The run ID contains a UTC timestamp sampled separately from the start time. Runs 2 to 6 came from a loop that suppressed output. The loop printed five exit statuses, all 0, and a separate checksum loop then reported success for all six folders above. No invocation-to-folder mapping was recorded, so the five exits are reported as a group, and the summaries of runs 2 to 6 were not supplied.

After run 1, listings of containers and networks filtered by the label `aegis.preflight` printed headers only. After the loop, `docker ps -a -q` and `docker network ls -q` with the same filter, each piped to `wc -l`, printed 0. The exit statuses of those listing commands were not captured separately, so the counts are what the operator saw, not independently verified listing results. The script's own cleanup check is a separate, internal record.

### Run 1 record

The following lines are selected from the operator's terminal output, which printed `summary.txt` after the run. The host fingerprint omits the `docker_context=default` line, the section headers and the note that the kernel fields describe the shell's kernel. The per-run output was not archived with this entry, so the original run folders are unavailable to reviewers.

```text
run_id=preflight-20261219T123728Z-86b4af72-4a90-43b6-acfc-43373404c9dc
git_sha=b07d5e1e8b0df3acc720072986066906b26a1697
git_branch=dev
tree_state=clean
allow_dirty=0
script_sha256=77a7a48891e54fd8446c77fe2dca27dd7c1fa742b8fa1437a5018f0d656abcdd
started_at_utc=2026-12-19T12:37:28Z
ended_at_utc=2026-12-19T12:37:34Z
raw_status=0
tee_status=0
exit_code=0
overall=PASS
--- checks ---
PASS Docker Compose available
PASS TUN interface created and packet round trip
PASS SCTP request and response between containers, server exited 0
INFO image=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 image_id=sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
PASS cleanup
```

```text
os=Ubuntu 24.04.4 LTS
arch=x86_64
kernel=6.6.114.1-microsoft-standard-WSL2
wsl=yes
cpus=16
mem_total_kb=7770184
docker_version=client=29.10.2 server=29.10.2
docker_compose=5.8.1
docker_info=engine=29.10.2 kernel=6.6.114.1-microsoft-standard-WSL2 os="Docker Desktop" cgroup=2 storage=overlayfs ncpu=16 mem=7956668416
sctp_in_proc_net_protocols=0
ip_forward=1
dev_net_tun=present
```

### Negative control

With one untracked file in the repository root, the script printed `ERROR: the working tree has uncommitted changes:`, listed `?? DIRTY_TEST.txt` and exited 2. The operator removed the file afterwards. The operator did not list the `runs/` directory after this attempt, so the absence of a new run folder is not recorded.

### Observations

- The pinned `name@sha256` image reference resolved, and the recorded image ID equals the pinned digest. The digest type (multi-architecture index or per-platform manifest), the platform and the image store behaviour were not recorded; a containerd image store is one possible explanation and is unverified. Pin and record the per-platform digest when the lab images are built.
- `sctp_in_proc_net_protocols=0` was read before the SCTP test, and the SCTP test then passed. The field does not indicate whether SCTP works.
- Run 1 took 6 seconds. No image listing was taken before the run, so the cache state is unrecorded. A cold image download was not measured, so the five-minute limit on each `docker run` is not calibrated.
- Docker Desktop and WSL each report 7.41 GiB of memory. Physical RAM was not recorded.

### What this establishes and what it does not

This evidence covers host prerequisites on one machine. In an isolated container a datagram sent by the kernel appeared on a TUN device, and a packet written to the device reached a local UDP socket. Two containers on a private network exchanged an SCTP request and reply on port 38412, and the server exited with status 0. Each run cleaned up its labelled resources and recorded checksummed evidence for the revision.

It does not establish any 5G behaviour: no Open5GS or UERANSIM component, NGAP setup, registration, PDU session, UPF forwarding, GTP-U transfer or NAT path was run. It does not establish results on another host, after a Docker restart or from a cold image download, and it measures no timing resolution.

The laptop evidence covers exit 0 and the dirty-tree refusal (exit 2) only. The failure paths (exit 1 for a failed check, exit 3 for a cleanup failure) were exercised by reviewers against a stub `docker`, but those fixtures and their outputs are not in the repository, so the claim cannot be reproduced from here and no real-Docker exit 1 or 3 has been observed. Further limits: one operator, one host, unknown checkout filesystem details, unknown physical RAM and unknown Docker Desktop application version.

The run folders are local and gitignored. The terminal output above was supplied by the operator, and the script's own `summary.txt` records the revision, tree state and script hash for each run.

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
