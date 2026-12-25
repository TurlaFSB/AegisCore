#!/usr/bin/env bash
# One phone-path trial: start a clean core, attach one phone, prove its traffic
# crosses the UPF, cut that path, restore it, save the evidence and tear down.
#   bash lab/net/lab.sh            run one trial
#   KEEP=1 bash lab/net/lab.sh     leave the lab running afterwards
# Exit status: 0 PASS, 1 FAIL, 2 INCONCLUSIVE or the lab did not come up.
set -Eeuo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$(git -C "$here" rev-parse --show-toplevel)
export OPEN5GS_IMAGE=${OPEN5GS_IMAGE:-aegis-lab/open5gs:cold-60823d2c}
export UERANSIM_IMAGE=${UERANSIM_IMAGE:-aegis-lab/ueransim:cold-55264f3c}

run="$root/runs/net-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$run"
dc() { timeout --kill-after=10 180 docker compose -f "$here/compose.yaml" "$@" </dev/null; }
say() { echo "== $*"; }

# shellcheck disable=SC2329 # run by the EXIT trap
finish() {
    local status=$?
    set +e
    dc ps -a >"$run/ps.txt" 2>&1
    dc logs --no-color --timestamps >"$run/services.log" 2>&1
    if [[ ${KEEP:-0} != 1 ]]; then
        dc down --volumes --remove-orphans >"$run/down.log" 2>&1 || { echo "WARNING: teardown failed, see $run/down.log"; status=2; }
    fi
    echo "Evidence: $run (exit status $status)"
    exit "$status"
}

die() { echo "ERROR: $*" >&2; exit 2; }

# wait_log SERVICE PATTERN SECONDS
wait_log() {
    local end=$((SECONDS + $3))
    until grep -qE "$2" < <(dc logs --no-color "$1" 2>/dev/null); do
        ((SECONDS < end)) || die "$1 did not report '$2' within $3 s; see $run/services.log"
        sleep 2
    done
}

for image in "$OPEN5GS_IMAGE" "$UERANSIM_IMAGE" \
    mongo@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c \
    python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016; do
    id=$(docker image inspect --format '{{.Id}}' "$image") || die "image $image is not present locally"
    echo "$image $id" >>"$run/images.txt"
    # The two default tags must still be the images that passed the build checks.
    case $image in
        aegis-lab/open5gs:cold-60823d2c) [[ $id == sha256:d7b449170581331c930ce517f7206ed5f5038e93ee11c34ba47b20ef9eb67a4d ]] || die "$image is not the audited image" ;;
        aegis-lab/ueransim:cold-55264f3c) [[ $id == sha256:79f6a9c9598f3cd36a02a232b8eb671071c00d7e6b0536ab409f8d0967950cd4 ]] || die "$image is not the audited image" ;;
    esac
done
{ git -C "$root" rev-parse HEAD; git -C "$root" status --porcelain; } >"$run/revision.txt"
[[ -z $(docker ps -a --quiet --filter label=aegis.lab=net) ]] || die "a previous lab is still present: docker compose -f $here/compose.yaml down -v"

trap finish EXIT
say "core"
dc up -d --wait mongo
dc exec -T mongo mongosh --quiet /add-subscriber.js | tee "$run/subscriber.txt"
dc up -d nrf scp ausf udm udr pcf nssf bsf amf upf smf capture endpoint endpoint-route witness
wait_log smf 'PFCP associated' 60
grep -q 'via 10.100.5.7' < <(dc exec -T endpoint-route ip route show 10.45.0.0/16) || die "the endpoint has no route back to the phone"
say "radio"
dc up -d gnb
wait_log gnb 'NG Setup procedure is successful' 60
dc up -d ue phone
say "waiting for the phone's data session"
end=$((SECONDS + 90))
until ue_ip=$(dc exec -T ue ip -4 -o addr show dev uesimtun0 2>/dev/null | awk '{split($4, a, "/"); print a[1]}') && [[ -n $ue_ip ]]; do
    ((SECONDS < end)) || die "no data session within 90 s; see $run/services.log"
    sleep 2
done
echo "phone address: $ue_ip"

probe() { # tag count
    dc exec -T phone python /probe.py send 10.100.5.10 "$1" "$2" uesimtun0 >"$run/sent-$1.ndjson" || die "probe $1 could not run"
    echo "$1: $(jq -s 'map(select(.echoed)) | length' "$run/sent-$1.ndjson")/$2 echoed"
}

say "baseline"
probe base 10
say "path cut (UPF tunnel device down)"
dc exec -T upf ip link set ogstun down
probe cut 5
dc exec -T witness python /probe.py send 10.100.5.10 witness 3 eth0 >"$run/sent-witness.ndjson" || die "witness probe could not run"
say "path restored"
dc exec -T upf ip link set ogstun up
probe after 10
sleep 2

dc logs --no-color --no-log-prefix endpoint 2>/dev/null | grep '^{' >"$run/endpoint.ndjson" || true
dc logs --no-color --no-log-prefix capture 2>/dev/null | grep '^{' >"$run/capture.ndjson" || true

# count FILE JQ-FILTER
count() { jq -s "map(select($2)) | map(.token) | unique | length" "$run/$1"; }
received() { count endpoint.ndjson ".event == \"received\" and .src == \"$ue_ip\" and (.token | startswith(\"aegis $1 \"))"; }
on_n3() { count capture.ndjson ".event == \"gtpu\" and .inner_src == \"$ue_ip\" and .outer_dst == \"10.100.2.7\" and (.token | startswith(\"aegis $1 \"))"; }
echoed() { count "sent-$1.ndjson" '.echoed'; }

verdict=PASS
check() { # name expected actual class
    local ok=ok
    if [[ $2 != "$3" ]]; then
        ok=NO
        if [[ $4 == capture && $verdict == PASS ]]; then verdict=INCONCLUSIVE; fi
        if [[ $4 != capture ]]; then verdict=FAIL; fi
    fi
    printf '%-4s %-34s expected %s, got %s\n' "$ok" "$1" "$2" "$3" | tee -a "$run/verdict.txt"
}
check "baseline echoed by phone" 10 "$(echoed base)" path
check "baseline received at endpoint" 10 "$(received base)" path
check "baseline seen as GTP-U on N3" 10 "$(on_n3 base)" capture
check "cut: echoed by phone" 0 "$(echoed cut)" path
check "cut: received at endpoint" 0 "$(received cut)" path
check "cut: still reaching UPF on N3" 5 "$(on_n3 cut)" capture
check "cut: endpoint still healthy" 3 "$(echoed witness)" path
check "restored: echoed by phone" 10 "$(echoed after)" path
check "restored: received at endpoint" 10 "$(received after)" path
check "restored: seen as GTP-U on N3" 10 "$(on_n3 after)" capture
echo "VERDICT: $verdict" | tee -a "$run/verdict.txt"
case $verdict in PASS) exit 0 ;; FAIL) exit 1 ;; *) exit 2 ;; esac
