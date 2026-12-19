#!/usr/bin/env bash
# AegisCore container-networking preflight.
#
# Checks that Docker can create a TUN device and move a packet through it,
# and that two containers on a private network can exchange an SCTP message.
# It does not start Open5GS or UERANSIM.
#
# Run from anywhere inside the repository: bash scripts/preflight.sh
# Evidence is written to runs/<run-id>/ (gitignored): preflight.log,
# checks.txt, summary.txt, SHA256SUMS, plus git-status.txt, dirty.diff and
# untracked.sha256 for a dirty working tree.
#
# Exit status: 0 all checks passed and cleanup succeeded
#              1 a check or evidence capture failed
#              2 a precondition failed (not a git work tree, dirty tree,
#                Docker unavailable)
#              3 checks passed but cleanup failed or could not be verified
#
# A dirty working tree is refused unless AEGIS_ALLOW_DIRTY=1, in which case the
# run is recorded as dirty.
set -Eeuo pipefail

image=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

die() {
    echo "ERROR: $*" >&2
    exit 2
}

unset CDPATH
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || die "cannot resolve the script directory"
repo_root=$(git -C "$script_dir" rev-parse --show-toplevel) || die "the script is not inside a git work tree"
[[ ${BASH_SOURCE[0]} -ef "$repo_root/scripts/preflight.sh" ]] || die "unexpected script path under $repo_root"
cd "$repo_root" || die "cannot open the repository root"
[[ ${AEGIS_ALLOW_DIRTY:-0} =~ ^[01]$ ]] || die "AEGIS_ALLOW_DIRTY must be 0 or 1"

for tool in docker sha256sum timeout; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
done

git_sha=$(git rev-parse HEAD) || die "git rev-parse HEAD failed"
git_branch=$(git rev-parse --abbrev-ref HEAD) || die "git rev-parse --abbrev-ref HEAD failed"
git_status=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none) || die "git status failed"
script_sha=$(sha256sum scripts/preflight.sh) || die "cannot hash the script"
script_sha=${script_sha%% *}

tree_state=clean
if [[ -n "$git_status" ]]; then
    tree_state=dirty
    if [[ "${AEGIS_ALLOW_DIRTY:-0}" != 1 ]]; then
        echo "ERROR: the working tree has uncommitted changes:" >&2
        printf '%s\n' "$git_status" >&2
        echo "Commit or stash them, or rerun with AEGIS_ALLOW_DIRTY=1 to record a dirty run." >&2
        exit 2
    fi
fi

docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"

started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ) || die "cannot read start time"
stamp=$(date -u +%Y%m%dT%H%M%SZ) || die "cannot timestamp the run"
# PIDs and timestamps can coincide across clients of the same Docker daemon.
nonce=$(cat /proc/sys/kernel/random/uuid) || die "cannot allocate a unique run label"
[[ $nonce =~ ^[0-9a-f-]{36}$ ]] || die "invalid run nonce"
run_id="preflight-$stamp-$nonce"
run_dir="runs/$run_id"
[[ ! -L runs ]] || die "runs must not redirect evidence through a symlink"
git check-ignore -q -- "$run_dir/" || die "run directory must be gitignored"
mkdir -p runs || die "cannot create runs"
mkdir -m 700 "$run_dir" || die "cannot create $run_dir"

# Hash link text rather than following a link outside the working tree.
record_untracked() {
    local path kind digest
    git ls-files --others --exclude-standard -z |
        while IFS= read -r -d '' path; do
            if [[ -L $path ]]; then
                kind="link"
                digest=$(readlink -n -- "$path" | sha256sum) || return 1
            elif [[ -f $path ]]; then
                kind="file"
                digest=$(sha256sum <"$path") || return 1
            else
                printf 'Cannot fingerprint %q\n' "$path" >&2
                return 1
            fi
            printf '%s %s %q\n' "${digest%% *}" "$kind" "$path" || return 1
        done
}

if [[ "$tree_state" == dirty ]]; then
    printf '%s\n' "$git_status" >"$run_dir/git-status.txt" || die "cannot save git status"
    git diff --binary --no-ext-diff --no-textconv HEAD >"$run_dir/dirty.diff" || die "cannot save diff"
    record_untracked >"$run_dir/untracked.sha256" || die "cannot fingerprint untracked files"
fi

# An errexit can unwind function locals before the pipeline's EXIT trap runs.
checks="$run_dir/checks.txt"
label="aegis.preflight=$run_id"

run_checks() {
    set -Eeuo pipefail
    : >"$checks"

    pass() {
        echo "PASS: $1"
        echo "PASS $1" >>"$checks"
    }
    info() {
        echo "INFO: $1"
        echo "INFO $1" >>"$checks"
    }

    # shellcheck disable=SC2329  # Called by the EXIT trap's cleanup function.
    remove_labeled() {
        local kind=$1 ids id remaining failed=0
        local -a list remove
        if [[ $kind == container ]]; then
            list=(docker ps -aq)
            remove=(docker rm -f)
        else
            list=(docker network ls -q)
            remove=(docker network rm)
        fi
        list+=(--no-trunc --filter "label=$label")
        if ! ids=$("${list[@]}"); then
            echo "Cannot list $kind resources for $label" >&2
            return 1
        fi
        while IFS= read -r id; do
            [[ -n $id ]] || continue
            if [[ ! $id =~ ^[0-9a-f]{64}$ ]]; then
                echo "Refusing unexpected $kind ID for $label" >&2
                failed=1
            elif ! "${remove[@]}" "$id" >/dev/null; then
                echo "Cleanup failed for $kind $id" >&2
                failed=1
            fi
        done <<<"$ids"
        if ! remaining=$("${list[@]}") || [[ -n $remaining ]]; then
            echo "Cannot confirm removal of $kind resources for $label" >&2
            failed=1
        fi
        return "$failed"
    }

    # shellcheck disable=SC2329  # invoked through the EXIT trap below
    cleanup() {
        local rc=$?
        local failed=0
        trap - ERR
        set +e
        remove_labeled container || failed=1
        remove_labeled network || failed=1
        if ((failed)); then
            echo "CLEANUP FAILED" >&2
            echo "FAIL cleanup" >>"$checks"
        else
            echo "CLEANUP OK"
            echo "PASS cleanup" >>"$checks"
        fi
        exit "$rc"
    }
    trap 'echo "FAIL: line $LINENO: $BASH_COMMAND" >&2' ERR
    trap cleanup EXIT

    echo "== Run =="
    echo "run_id=$run_id"
    echo "git_sha=$git_sha"
    echo "git_branch=$git_branch"
    echo "tree_state=$tree_state"
    echo "script_sha256=$script_sha"
    echo "started_at_utc=$started_at"

    echo "== Host fingerprint =="
    local os_pretty wsl mem_kb
    # shellcheck disable=SC1091  # Host-provided metadata, outside this repository.
    os_pretty=$(. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}") || os_pretty=unknown
    if grep -qi microsoft /proc/version 2>/dev/null; then wsl=yes; else wsl=no; fi
    mem_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null) || mem_kb=unknown
    echo "os=$os_pretty"
    echo "arch=$(uname -m)"
    echo "kernel=$(uname -r)"
    echo "wsl=$wsl"
    echo "cpus=$(nproc 2>/dev/null || echo unknown)"
    echo "mem_total_kb=${mem_kb:-unknown}"
    echo "docker_context=$(docker context show 2>/dev/null || echo unavailable)"
    echo "docker_version=$(docker version --format 'client={{.Client.Version}} server={{.Server.Version}}' 2>/dev/null || echo unavailable)"
    echo "docker_compose=$(docker compose version --short 2>/dev/null || echo unavailable)"
    echo "docker_info=$(docker info --format 'engine={{.ServerVersion}} kernel={{.KernelVersion}} os="{{.OperatingSystem}}" cgroup={{.CgroupVersion}} storage={{.Driver}} ncpu={{.NCPU}} mem={{.MemTotal}}' 2>/dev/null || echo unavailable)"
    echo "sctp_in_proc_net_protocols=$(grep -ci sctp /proc/net/protocols 2>/dev/null || true)"
    echo "ip_forward=$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null || echo unavailable)"
    echo "dev_net_tun=$([[ -c /dev/net/tun ]] && echo present || echo missing)"
    echo "(kernel fields above describe this shell's kernel; see docker_info for the engine's)"
    docker compose version >/dev/null 2>&1 || {
        echo "docker compose is required but not available" >&2
        exit 1
    }
    pass "Docker Compose available"

    # Include a possible cold-cache pull in the deadline for each invocation.
    local -a run=(timeout --kill-after=5s 300s docker run)
    echo "== Checking TUN creation and packet round trip =="
    "${run[@]}" --rm -i --label "$label" --network none --cap-add NET_ADMIN --device /dev/net/tun "$image" python - <<'PY'
import fcntl
import select
import socket
import struct
import time

# ioctl numbers use the asm-generic encoding (x86-64 and arm64).
TUNSETIFF = 0x400454CA
SIOCGIFFLAGS = 0x8913
SIOCSIFFLAGS = 0x8914
SIOCSIFADDR = 0x8916
SIOCSIFNETMASK = 0x891C
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000
IFF_UP = 0x0001
NAME = b"aegis0"
LOCAL = "10.250.0.1"
PEER = "10.250.0.2"


def flags_request(flags):
    return struct.pack("16sH22x", NAME, flags)


def address_request(address):
    return struct.pack("16sHH4s16x", NAME, socket.AF_INET, 0, socket.inet_aton(address))


def ip_checksum(header):
    total = sum(struct.unpack("!10H", header))
    total = (total & 0xFFFF) + (total >> 16)
    total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


with open("/dev/net/tun", "r+b", buffering=0) as tun:
    fcntl.ioctl(tun, TUNSETIFF, flags_request(IFF_TUN | IFF_NO_PI))
    print("PASS: TUN interface created")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        fcntl.ioctl(control, SIOCSIFADDR, address_request(LOCAL))
        fcntl.ioctl(control, SIOCSIFNETMASK, address_request("255.255.255.0"))
        current = fcntl.ioctl(control, SIOCGIFFLAGS, flags_request(0))
        flags = struct.unpack("16sH", current[:18])[1]
        fcntl.ioctl(control, SIOCSIFFLAGS, flags_request(flags | IFF_UP))

    # Kernel to TUN: a datagram sent to the peer address must appear on the device.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.bind((LOCAL, 0))
        sender.sendto(b"aegis-out", (PEER, 9))
    deadline = time.monotonic() + 5
    seen = False
    while time.monotonic() < deadline and not seen:
        ready, _, _ = select.select([tun], [], [], 0.5)
        if not ready:
            continue
        packet = tun.read(2048)
        # Other traffic such as IPv6 neighbour discovery can appear first; skip it.
        if (
            len(packet) >= 20
            and packet[0] >> 4 == 4
            and packet[9] == 17
            and packet[12:16] == socket.inet_aton(LOCAL)
            and packet[16:20] == socket.inet_aton(PEER)
            and packet.endswith(b"aegis-out")
        ):
            seen = True
    if not seen:
        raise RuntimeError("the datagram sent to the peer did not appear on the TUN device")

    # TUN to kernel: a packet written to the device must reach a local socket.
    payload = b"aegis-in"
    udp = struct.pack("!HHHH", 40000, 40001, 8 + len(payload), 0) + payload
    header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45, 0, 20 + len(udp), 0, 0x4000, 64, 17, 0,
        socket.inet_aton(PEER), socket.inet_aton(LOCAL),
    )
    header = header[:10] + struct.pack("!H", ip_checksum(header)) + header[12:]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind((LOCAL, 40001))
        receiver.settimeout(5)
        tun.write(header + udp)
        data, source = receiver.recvfrom(2048)
    if data != payload or source[0] != PEER:
        raise RuntimeError("unexpected datagram received from the TUN device")
    print("PASS: TUN packet round trip (kernel to device and device to kernel)")
PY
    pass "TUN interface created and packet round trip"

    echo "== Checking SCTP between containers =="
    local network="aegis-preflight-$nonce"
    local server logs attempt server_rc
    docker network create --internal --label "$label" "$network" >/dev/null
    server=$("${run[@]}" -d --label "$label" --network "$network" --network-alias receiver "$image" python -u -c '
import socket

with socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132) as listener:
    listener.bind(("0.0.0.0", 38412))
    listener.listen(1)
    listener.settimeout(30)
    print("READY")
    connection, _ = listener.accept()
    with connection:
        connection.settimeout(5)
        if connection.recv(1) != b"Q":
            raise RuntimeError("Unexpected request")
        connection.sendall(b"A")
')

    for attempt in {1..40}; do
        logs=$(docker logs "$server" 2>&1) || true
        if [[ $'\n'"$logs"$'\n' == *$'\nREADY\n'* ]]; then
            break
        fi
        if [[ $(docker inspect -f '{{.State.Running}}' "$server") != true || $attempt == 40 ]]; then
            printf '%s\n' "$logs"
            echo "SCTP listener failed to start" >&2
            exit 1
        fi
        sleep 0.25
    done

    "${run[@]}" --rm -i --label "$label" --network "$network" "$image" python - <<'PY'
import socket

with socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132) as client:
    client.settimeout(5)
    client.connect(("receiver", 38412))
    client.sendall(b"Q")
    if client.recv(1) != b"A":
        raise RuntimeError("Unexpected SCTP response")
    print("PASS: SCTP request and response between containers")
PY

    local wait_rc
    server_rc=$(timeout --kill-after=5s 20s docker wait "$server") || {
        wait_rc=$?
        if ((wait_rc == 124)); then
            echo "the SCTP server container did not exit within 20 seconds" >&2
        else
            echo "docker wait failed with status $wait_rc" >&2
        fi
        docker logs "$server" >&2 || true
        exit "$wait_rc"
    }
    if [[ "$server_rc" != 0 ]]; then
        echo "the SCTP server container exited with status $server_rc" >&2
        docker logs "$server" >&2 || true
        exit 1
    fi
    pass "SCTP request and response between containers, server exited 0"

    local image_id
    image_id=$(docker image inspect --format '{{.Id}}' "$image" 2>/dev/null) || image_id=unavailable
    info "image=$image image_id=$image_id"
}

set +e
run_checks 2>&1 | tee --output-error=warn "$run_dir/preflight.log"
pipeline_status=("${PIPESTATUS[@]}")
set -e
raw_status=${pipeline_status[0]}
tee_status=${pipeline_status[1]}

# A check may itself return 3. Reserve public status 3 for cleanup alone.
rc=0
if ((raw_status != 0 || tee_status != 0)); then
    rc=1
elif ! grep -Fxq 'PASS cleanup' "$checks"; then
    rc=3
fi

ended_at=$(date -u +%Y-%m-%dT%H:%M:%SZ) || exit 1
if ((rc == 0)); then overall=PASS; else overall=FAIL; fi
write_summary() {
    printf '%s\n' \
        "run_id=$run_id" "git_sha=$git_sha" "git_branch=$git_branch" \
        "tree_state=$tree_state" "allow_dirty=${AEGIS_ALLOW_DIRTY:-0}" \
        "script_sha256=$script_sha" "started_at_utc=$started_at" "ended_at_utc=$ended_at" \
        "raw_status=$raw_status" "tee_status=$tee_status" "exit_code=$rc" \
        "overall=$overall" "--- checks ---" || return 1
    cat "$checks"
}

if ! write_summary >"$run_dir/summary.txt" ||
   ! sums=$(cd "$run_dir" && find . -type f -print0 | sort -z | xargs -0 sha256sum) ||
   ! printf '%s\n' "$sums" >"$run_dir/SHA256SUMS"; then
    echo "ERROR: incomplete evidence in $run_dir" >&2
    rc=1
    overall=FAIL
    rm -f -- "$run_dir/SHA256SUMS"
    write_summary >"$run_dir/summary.txt" || echo "Could not save summary" >&2
    exit 1
fi

echo "Preflight $overall (exit $rc). Evidence: $run_dir"
exit "$rc"
