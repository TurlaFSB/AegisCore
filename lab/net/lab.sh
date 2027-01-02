#!/usr/bin/env bash
# One measurement rehearsal: start a clean core, attach one phone, send probes at
# a fixed rate while the UPF tunnel is taken down and restored, then check the
# saved records offline. No restart and no recovery claim.
#   bash lab/net/lab.sh            run one rehearsal
#   KEEP=1 bash lab/net/lab.sh     leave the lab running afterwards
#   bash lab/net/lab.sh restart sham|term
#                                  measure one UPF restart (term) or the same run
#                                  with no action (sham); see restart.py
# Exit status: 0 PASS or MEASURED, 1 FAIL, 2 INCONCLUSIVE, setup failure or cleanup failure.
set -Eeuo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$(git -C "$here" rev-parse --show-toplevel)
export OPEN5GS_IMAGE=${OPEN5GS_IMAGE:-aegis-lab/open5gs:cold-60823d2c}
export UERANSIM_IMAGE=${UERANSIM_IMAGE:-aegis-lab/ueransim:cold-55264f3c}
project=aegis-net

die() { echo "ERROR: $*" >&2; exit 2; }
say() { echo "== $*"; }
dc() { timeout --kill-after=10 180 docker compose -p "$project" -f "$here/compose.yaml" "$@" </dev/null; }

mode=rehearsal arm=""
case $#:${1:-}:${2:-} in
    0::) ;;
    2:restart:sham | 2:restart:term) mode=restart arm=$2 ;;
    *) die "usage: lab.sh [restart sham|term]" ;;
esac

mkdir -p "$root/runs"
exec 9>"$root/runs/.net.lock"
flock -n 9 || die "another lab run is active"

revision=$(git -C "$root" rev-parse HEAD)
changes=$(git -C "$root" status --porcelain)
[[ -z $changes || ${AEGIS_ALLOW_DIRTY:-0} == 1 ]] || die "uncommitted changes; commit them or set AEGIS_ALLOW_DIRTY=1"

# leftovers prints containers and networks of this project; a failed listing is an error.
leftovers() {
    timeout 60 docker ps --all --quiet --filter "label=com.docker.compose.project=$project" &&
        timeout 60 docker network ls --quiet --filter "label=com.docker.compose.project=$project"
}
found=$(leftovers) || die "cannot list Docker containers and networks"
[[ -z $found ]] || die "a previous lab is still present: docker ps -a --filter label=com.docker.compose.project=$project"

id=$(date -u +%Y%m%dT%H%M%SZ)-$$
run="$root/runs/net-$id"
mkdir "$run" || die "cannot create a new run folder $run"
{ echo "$revision"; echo "$changes"; } >"$run/revision.txt"

for image in "$OPEN5GS_IMAGE" "$UERANSIM_IMAGE" \
    mongo@sha256:409c6c0c62512e19f2b24460e17d5114ed147d555ef4b782d72c902cb816c81c \
    python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016; do
    image_id=$(timeout 60 docker image inspect --format '{{.Id}}' "$image") || die "image $image is not present locally"
    echo "$image $image_id" >>"$run/images.txt"
    # The two default tags must still be the images that passed the build checks.
    case $image in
        aegis-lab/open5gs:cold-60823d2c) [[ $image_id == sha256:d7b449170581331c930ce517f7206ed5f5038e93ee11c34ba47b20ef9eb67a4d ]] || die "$image is not the audited image" ;;
        aegis-lab/ueransim:cold-55264f3c) [[ $image_id == sha256:79f6a9c9598f3cd36a02a232b8eb671071c00d7e6b0536ab409f8d0967950cd4 ]] || die "$image is not the audited image" ;;
    esac
done

verdict="" complete=0
# shellcheck disable=SC2329 # run by the EXIT trap
finish() {
    local status=$? cleanup=kept evidence=ok left
    set +e
    # Note a signal while evidence is saved; ignore it during the teardown.
    local interrupted=0
    trap 'interrupted=1' INT TERM HUP
    [[ -n $verdict ]] || status=2
    dc ps -a >"$run/ps.txt" 2>&1 || evidence=incomplete
    dc logs --no-color --timestamps >"$run/services.log" 2>&1 || evidence=incomplete
    [[ $evidence == ok ]] || echo "WARNING: container list or service logs not saved"
    trap '' INT TERM HUP
    if ((interrupted)); then
        echo "WARNING: interrupted while saving evidence"
        evidence=incomplete
    fi
    # A run that was stopped or interrupted keeps no PASS or FAIL.
    ((complete)) || evidence=incomplete
    if [[ $evidence != ok ]]; then
        [[ -z $verdict ]] || verdict=INCONCLUSIVE
        status=2
    fi
    if [[ ${KEEP:-0} != 1 ]]; then
        cleanup=failed
        dc down --volumes --remove-orphans >"$run/down.log" 2>&1 && left=$(leftovers) && [[ -z $left ]] && cleanup=ok
        [[ $cleanup == ok ]] || status=2
    fi
    # The seal is the last write to the folder. An unsealed run is not admissible.
    if printf 'verdict=%s\nevidence=%s\ncleanup=%s\nexit=%s\n' "${verdict:-none}" "$evidence" "$cleanup" "$status" | tee "$run/summary.txt"; then
        python3 -I "$here/evidence.py" seal "$run" || { echo "WARNING: run folder not sealed"; status=2; }
    else
        echo "WARNING: summary not written; run folder not sealed"
        status=2
    fi
    echo "Evidence: $run"
    exit "$status"
}
trap finish EXIT
trap 'exit 2' INT TERM HUP

# wait_for SECONDS DESCRIPTION COMMAND...
wait_for() {
    local end=$((SECONDS + $1)) what=$2
    shift 2
    until "$@"; do
        ((SECONDS < end)) || die "timed out waiting for $what; see $run/services.log"
        sleep 1
    done
}
# shellcheck disable=SC2329 # called through wait_for
logged() { grep -qE "$2" < <(dc logs --no-color "$1" 2>/dev/null); }
# Monotonic seconds from the Docker VM kernel, shared by every container.
clock() { dc exec -T witness python -c 'import time; print(time.monotonic())'; }
# events SERVICE FILE: save the records a service wrote to its log.
events() {
    # Every line goes to the validator, which rejects what it cannot read.
    dc logs --no-color --no-log-prefix "$1" >"$run/$2" || die "cannot read the $1 log"
    [[ -s $run/$2 ]] || die "$1 produced no records"
}

say "core"
dc up -d --wait mongo
dc exec -T mongo mongosh --quiet /add-subscriber.js | tee "$run/subscriber.txt"
dc up -d nrf scp ausf udm udr pcf nssf bsf amf upf smf endpoint endpoint-route witness witness-route
wait_for 60 "the SMF and UPF association" logged smf 'PFCP associated'
# Started before the phone attaches, so the session setup is recorded. Diagnostic: never stops a run.
if dc up -d n4; then
    for _ in {1..20}; do logged n4 '"event": "ready"' && break; sleep 1; done
else
    echo "WARNING: N4 recorder not started"
fi
say "radio"
dc up -d gnb
wait_for 60 "the gNB setup" logged gnb 'NG Setup procedure is successful'
dc up -d capture
wait_for 30 "the N3 capture" logged capture '"event": "ready"'
dc up -d ue phone
say "waiting for the phone's data session"
# shellcheck disable=SC2329 # called through wait_for
address() {
    ue_ip=$(dc exec -T ue ip -4 -o addr show dev uesimtun0 2>/dev/null | awk '{split($4, a, "/"); print a[1]}') && [[ -n $ue_ip ]]
}
wait_for 90 "the phone's data session" address
echo "phone address: $ue_ip"

say "isolation and routes"
# inside SERVICE COMMAND...: run ip in that namespace, keeping status (rc), answer
# (out) and diagnostics (err) apart. A failed command is never "no route".
inside() {
    rc=0
    out=$(dc exec -T "$@" 2>"$run/inside.err") || rc=$?
    err=$(<"$run/inside.err")
    # ip can return success with a partial list; it only says so on stderr.
    [[ $err != *"may be inconsistent"* ]] || die "cannot trust the routes read for $1: $err"
}
check_isolation() {
    for service in upf endpoint-route witness-route; do
        for family in -4 -6; do
            inside "$service" ip "$family" route show default
            ((rc == 0)) || die "cannot read the routes of $service: $err"
            [[ -z $out ]] || die "$service still has a default route: $out"
        done
        # A documentation address: a lookup only, no packet is sent.
        inside "$service" ip -4 route get 192.0.2.1
        ((rc != 0)) || die "$service can route outside the lab: $out"
        { ((rc == 2)) && [[ -z $out ]] && grep -qx 'RTNETLINK answers: Network is unreachable' <<<"$err"; } ||
            die "cannot check outside routing in $service (status $rc): $out $err"
    done
    # The spaces around a route let the last field match like any other.
    inside endpoint-route ip -4 route get "$ue_ip"
    ((rc == 0)) || die "the endpoint cannot look up the phone: $err"
    back=" ${out%%$'\n'*} "
    [[ $back == " $ue_ip "* && $back == *" via 10.100.5.7 "* ]] || die "the endpoint has the wrong route back to the phone: $out"
    inside upf ip -4 route get "$ue_ip"
    ((rc == 0)) || die "the UPF cannot look up the phone: $err"
    down=" ${out%%$'\n'*} "
    [[ $down == " $ue_ip "* && $down == *" dev ogstun "* ]] || die "the UPF does not send the phone's traffic into ogstun: $out"
}
check_isolation
: >"$run/routes.txt"
for service in ue upf endpoint-route witness-route; do
    inside "$service" sh -c 'ip rule && ip route show table all && ip -o link'
    ((rc == 0)) || die "cannot list the routes of $service: $err"
    printf '## %s\n%s\n' "$service" "$out" >>"$run/routes.txt"
    # Isolation rests on the lookups above; this list is kept for diagnosis. It must
    # still not show a default route. The phone keeps its own routes.
    [[ $service == ue || $'\n'$out != *$'\ndefault '* ]] || die "$service shows a default route in its route list"
done
containers=$(dc ps --quiet) || die "cannot list the running containers"
# shellcheck disable=SC2086 # one argument per container ID
timeout 60 docker inspect --format '{{.Name}} {{.Image}} {{.State.StartedAt}}' $containers >"$run/containers.txt"

phone_slots=450 witness_slots=600
if [[ $mode == restart ]]; then
    phone_slots=800 witness_slots=950
    upf_id=$(dc ps --quiet upf) && [[ -n $upf_id ]] || die "cannot find the UPF container"
    upf_started() { timeout 60 docker inspect --format '{{.State.StartedAt}}' "$upf_id"; }
fi
# Interface and neighbour addresses on N3, to name the sender of a captured frame.
save_links() {
    for service in gnb upf; do
        inside "$service" sh -c 'ip -o link && ip neigh'
        ((rc == 0)) || die "cannot list the interfaces of $service: $err"
        printf '## %s %s\n%s\n' "$service" "$1" "$out" >>"$run/links.txt"
    done
}
save_links before
say "probes: one per 100 ms from phone and witness"
# shellcheck disable=SC2329 # called through wait_for
started() { grep -q '"event": "start"' "$run/$1" 2>/dev/null; }
dc exec -T witness python /probe.py send 10.100.5.10 "$id" witness eth0 "$witness_slots" >"$run/sent-witness.ndjson" &
witness_pid=$!
wait_for 30 "the witness sender" started sent-witness.ndjson
dc exec -T phone python /probe.py send 10.100.5.10 "$id" phone uesimtun0 "$phone_slots" >"$run/sent-phone.ndjson" &
phone_pid=$!
wait_for 30 "the phone sender" started sent-phone.ndjson
# A second phone-path stream for closure rules to read, 50 ms off the phone's grid.
# The phone's probes stay the truth. Diagnostic for now: it never stops a run.
detector_pid=""
if [[ $mode == restart ]]; then
    if anchor=$(grep -m1 '"event": "start"' "$run/sent-phone.ndjson" | jq -er .mono); then
        dc exec -T phone python /probe.py send 10.100.5.10 "$id" detector uesimtun0 "$phone_slots" "$anchor" >"$run/sent-detector.ndjson" &
        detector_pid=$!
    else
        echo "WARNING: detector not started"
    fi
fi
if [[ $mode == rehearsal ]]; then
    sleep 8
    say "path cut (UPF tunnel device down)"
    down_before=$(clock)
    dc exec -T upf ip link set ogstun down
    down_after=$(clock)
    dc exec -T upf ip -o link show ogstun >"$run/ogstun-cut.txt"
    grep -q 'state DOWN' "$run/ogstun-cut.txt" || die "the tunnel device did not go down"
    sleep 8
    say "path restored"
    up_before=$(clock)
    dc exec -T upf ip link set ogstun up
    up_after=$(clock)
else
    sleep 15
    started_before=$(upf_started) || die "cannot inspect the UPF"
    action_before=$(clock)
    if [[ $arm == term ]]; then
        say "restarting the UPF"
        timeout 60 docker container restart --signal SIGTERM -t 10 "$upf_id" >"$run/restart.txt" 2>&1 ||
            die "the restart command failed; see $run/restart.txt"
    else
        say "sham: no action"
    fi
    action_after=$(clock)
    started_after=$(upf_started) || die "cannot inspect the UPF"
fi
wait "$phone_pid" || die "the phone sender failed"
wait "$witness_pid" || die "the witness sender failed"
if [[ -n $detector_pid ]]; then wait "$detector_pid" || echo "WARNING: the detector sender failed"; fi
sleep 3

events endpoint endpoint.ndjson
events capture capture.ndjson
if [[ $mode == rehearsal ]]; then
    jq -n --arg run "$id" --arg ue "$ue_ip" \
        --argjson db "$down_before" --argjson da "$down_after" --argjson ub "$up_before" --argjson ua "$up_after" \
        '{run: $run, ue_ip: $ue, endpoint: "10.100.5.10", gnb_n3: "10.100.2.2", upf_n3: "10.100.2.7",
          transitions: {down_before: $db, down_after: $da, up_before: $ub, up_after: $ua}}' >"$run/meta.json"
else
    started_end=$(upf_started) || die "cannot inspect the UPF"
    # Save the evidence before any later check can stop the run.
    for service in smf ue gnb; do
        dc logs --no-color --no-log-prefix --timestamps "$service" >"$run/$service.log" || die "cannot read the $service log"
    done
    jq -n --arg run "$id" --arg ue "$ue_ip" --arg arm "$arm" --arg sb "$started_before" --arg sa "$started_after" --arg se "$started_end" \
        --argjson before "$action_before" --argjson after "$action_after" \
        '{run: $run, ue_ip: $ue, endpoint: "10.100.5.10", gnb_n3: "10.100.2.2", upf_n3: "10.100.2.7",
          restart: {arm: $arm, before: $before, after: $after, started_before: $sb, started_after: $sa, started_end: $se}}' >"$run/meta.json"
    save_links after
    check_isolation
fi

if dc logs --no-color --no-log-prefix n4 >"$run/n4.ndjson"; then
    python3 -I "$here/n4.py" report "$run" 2>&1 | tee "$run/n4.txt" || echo "WARNING: no N4 report"
else
    echo "WARNING: N4 records not saved"
fi

if [[ $mode == restart ]]; then
    python3 -I "$here/detector.py" "$run" 2>&1 | tee "$run/detector.txt" || echo "WARNING: no detector report"
fi

say "offline check"
result=0
if [[ $mode == restart ]]; then
    python3 -I "$here/restart.py" "$run" >"$run/verdict.txt" || result=$?
    cat "$run/verdict.txt"
    reported=$(jq -r .verdict "$run/report.json") || reported=none
    if [[ $result:$reported == 0:MEASURED ]]; then verdict=MEASURED; else verdict=INCONCLUSIVE result=2; fi
    complete=1
    exit "$result"
fi
# Not piped: a failed write must not read as a path failure.
python3 -I "$here/validate.py" "$run" >"$run/verdict.txt" || result=$?
cat "$run/verdict.txt"
# A crashed validator also exits 1, so PASS and FAIL need the matching report.
reported=$(jq -r .verdict "$run/report.json") || reported=none
case $result:$reported in 0:PASS) verdict=PASS ;; 1:FAIL) verdict=FAIL ;; *) verdict=INCONCLUSIVE result=2 ;; esac
if [[ $verdict == PASS ]] && ! python3 -I "$here/validate.py" --corruption-check "$run" | tee -a "$run/verdict.txt"; then
    verdict=INCONCLUSIVE result=2
fi
complete=1
exit "$result"
