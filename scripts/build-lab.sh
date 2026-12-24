#!/usr/bin/env bash
# Build and check the pinned Open5GS and UERANSIM lab images.
#
# Reads lab/versions.env, builds one image at a time from lab/build/, checks the
# packaged executables, and writes evidence to runs/<attempt-id>/ (gitignored):
# build.json, per-build logs, per-check output and memory samples. It does not
# start any service, create a network or attach a subscriber.
#
# Run from anywhere inside the repository: bash scripts/build-lab.sh --help
#
# Exit status: 0 everything requested passed and cleanup succeeded
#              1 a build or an acceptance check failed
#              2 a precondition failed (usage, dirty tree, Docker unavailable,
#                preflight script changed, inputs changed during the run)
#              3 the work passed but cleanup failed or could not be verified
#                (builder removal is never reported as done on an unverified
#                inventory)
#              4 the pinned source did not match versions.env during a real build
#              5 the wrong-pin self-test did not fail for the expected cause
#              6 the base image digest is unresolved, conflicts with the pinned value
#                or could not be resolved or verified
#
# The script prints its final success line only after cleanup has been verified
# and build.json has been written and validated. If evidence cannot be saved,
# the run fails with status 1 even when every build and check passed.
set -Eeuo pipefail

PREFLIGHT_SHA256=77a7a48891e54fd8446c77fe2dca27dd7c1fa742b8fa1437a5018f0d656abcdd
SAMPLE_SECONDS=5
BUILD_TIMEOUT=7200   # seconds allowed for one image build

usage() {
    cat <<'USAGE'
Usage: bash scripts/build-lab.sh [options]

Builds, in this order: cold and warm on one new builder, then clean on a second
new builder. Both builders are created by this run and removed before it exits.
Images are loaded into the local Docker image store. No cache of yours is pruned.

  --resolve-bases            Resolve and verify the linux/amd64 digest of the base
                             image, print the lines for lab/versions.env, write
                             runs/<attempt>/bases.env, and stop.
  --self-test-pin-mismatch   Run only the wrong-pin negative test: for each
                             component a correct-pin control must pass and a
                             run with only the expected commit changed must
                             fail with the commit-mismatch message.
  --mode MODE                all (default): cold + warm, then clean
                             cold:  cold only (cache disabled)
                             warm:  cold, then warm on the same builder
                             clean: clean only (new builder, cache disabled)
  --component NAME           all (default), open5gs or ueransim
  --jobs N                   Parallel compile jobs, 1-16 (default 2)
  --series ID                Shared label for related attempts (default: the
                             attempt ID). Letters, digits, '.', '_' and '-'.
  --bases-file PATH          Operator file with BASE_IMAGE_NAME and
                             BASE_IMAGE_REF, used while versions.env still says
                             UNRESOLVED. Its hash is recorded in build.json.
  --expect-sha SHA           Refuse to run unless HEAD is exactly this commit.
  -h, --help                 Show this text.

Environment: AEGIS_ALLOW_DIRTY=1 records a run from a dirty working tree.
USAGE
}

die() {
    local code=$1
    shift
    echo "ERROR: $*" >&2
    exit "$code"
}

# ---------------------------------------------------------------- arguments
mode=all
component=all
jobs=2
series=
bases_file=
expect_sha=
do_resolve=0
do_selftest=0

while (($#)); do
    case $1 in
        --resolve-bases) do_resolve=1 ;;
        --self-test-pin-mismatch) do_selftest=1 ;;
        --mode) (($# >= 2)) || die 2 "--mode needs a value"; mode=$2; shift ;;
        --component) (($# >= 2)) || die 2 "--component needs a value"; component=$2; shift ;;
        --jobs) (($# >= 2)) || die 2 "--jobs needs a value"; jobs=$2; shift ;;
        --series) (($# >= 2)) || die 2 "--series needs a value"; series=$2; shift ;;
        --bases-file) (($# >= 2)) || die 2 "--bases-file needs a value"; bases_file=$2; shift ;;
        --expect-sha) (($# >= 2)) || die 2 "--expect-sha needs a value"; expect_sha=$2; shift ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; die 2 "unknown option: $1" ;;
    esac
    shift
done

[[ $mode =~ ^(all|cold|warm|clean)$ ]] || die 2 "--mode must be all, cold, warm or clean"
[[ $component =~ ^(all|open5gs|ueransim)$ ]] || die 2 "--component must be all, open5gs or ueransim"
[[ $jobs =~ ^([1-9]|1[0-6])$ ]] || die 2 "--jobs must be a plain decimal integer from 1 to 16"
[[ -z $series || $series =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die 2 "--series may use letters, digits, '.', '_' and '-' (64 characters at most)"
[[ -z $expect_sha || $expect_sha =~ ^[0-9a-f]{40}$ ]] || die 2 "--expect-sha must be a full 40-character lowercase commit ID"
((do_resolve + do_selftest <= 1)) || die 2 "--resolve-bases and --self-test-pin-mismatch cannot be combined"
[[ ${AEGIS_ALLOW_DIRTY:-0} =~ ^[01]$ ]] || die 2 "AEGIS_ALLOW_DIRTY must be 0 or 1"

# -------------------------------------------------------------- repository
unset CDPATH
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || die 2 "cannot resolve the script directory"
repo_root=$(git -C "$script_dir" rev-parse --show-toplevel) || die 2 "the script is not inside a git work tree"
[[ ${BASH_SOURCE[0]} -ef "$repo_root/scripts/build-lab.sh" ]] || die 2 "unexpected script path under $repo_root"
cd "$repo_root" || die 2 "cannot open the repository root"

for tool in docker jq git sha256sum awk grep cmp timeout; do
    command -v "$tool" >/dev/null || die 2 "$tool is not installed"
done

git_sha=$(git rev-parse HEAD) || die 2 "git rev-parse HEAD failed"
git_branch=$(git rev-parse --abbrev-ref HEAD) || die 2 "git rev-parse --abbrev-ref HEAD failed"
git_status=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none) || die 2 "git status failed"
[[ -z $expect_sha || $git_sha == "$expect_sha" ]] || die 2 "HEAD is $git_sha, not the expected $expect_sha"
tree_state=clean
if [[ -n $git_status ]]; then
    tree_state=dirty
    if [[ ${AEGIS_ALLOW_DIRTY:-0} != 1 ]]; then
        echo "ERROR: the working tree has uncommitted changes:" >&2
        printf '%s\n' "$git_status" >&2
        die 2 "commit or stash them, or rerun with AEGIS_ALLOW_DIRTY=1 to record a dirty run"
    fi
fi

hash_of() { sha256sum -- "$1" | awk '{print $1}'; }

for f in lab/versions.env lab/build/Dockerfile.open5gs lab/build/Dockerfile.ueransim scripts/preflight.sh scripts/build-lab.sh; do
    [[ -f $f ]] || die 2 "missing $f"
done
preflight_sha=$(hash_of scripts/preflight.sh)
[[ $preflight_sha == "$PREFLIGHT_SHA256" ]] || die 2 "scripts/preflight.sh has SHA-256 $preflight_sha, expected $PREFLIGHT_SHA256"

# ----------------------------------------------------------- pinned inputs
declare -A V=()
declare -A ALLOWED=([OPEN5GS_REPO_URL]=1 [OPEN5GS_TAG]=1 [OPEN5GS_TAG_OBJECT]=1 [OPEN5GS_COMMIT]=1
    [UERANSIM_REPO_URL]=1 [UERANSIM_TAG]=1 [UERANSIM_TAG_OBJECT]=1 [UERANSIM_COMMIT]=1
    [TARGET_PLATFORM]=1 [BASE_IMAGE_NAME]=1 [BASE_IMAGE_REF]=1
    [BUILDKIT_IMAGE_REF]=1)

env_line_re='^([A-Z0-9_]+)=([A-Za-z0-9._:/@+-]*)$'

# Parse KEY=VALUE data into the associative array named by the third argument.
# The file is never sourced. A key may appear only once. Arguments: path,
# 0|1 (1 = only the base-image keys are allowed), array name.
load_env() {
    local path=$1 base_only=$2 line key n=0
    local -n target=$3
    local -A seen=()
    while IFS= read -r line || [[ -n $line ]]; do
        n=$((n + 1))
        [[ -z $line || $line == \#* ]] && continue
        if [[ ! $line =~ $env_line_re ]]; then
            die 2 "$path line $n is not a plain KEY=VALUE line"
        fi
        key=${BASH_REMATCH[1]}
        [[ -n ${ALLOWED[$key]:-} ]] || die 2 "$path line $n: unknown key $key"
        [[ -z ${seen[$key]:-} ]] || die 2 "$path line $n: $key is set more than once"
        seen[$key]=1
        if ((base_only)) && [[ $key != BASE_IMAGE_NAME && $key != BASE_IMAGE_REF ]]; then
            die 2 "$path line $n: only BASE_IMAGE_NAME and BASE_IMAGE_REF are allowed in a bases file"
        fi
        # shellcheck disable=SC2034,SC2004  # target is a nameref to the caller's array
        target[$key]=${BASH_REMATCH[2]}
    done <"$path"
}

load_env lab/versions.env 0 V
versions_sha=$(hash_of lab/versions.env)
versions_base_ref=${V[BASE_IMAGE_REF]:-}
bases_origin=lab/versions.env
bases_file_sha=
if [[ -n $bases_file ]]; then
    [[ -f $bases_file && ! -L $bases_file ]] || die 2 "--bases-file must be a regular file"
    declare -A B=()
    load_env "$bases_file" 1 B
    [[ -n ${B[BASE_IMAGE_NAME]:-} && -n ${B[BASE_IMAGE_REF]:-} ]] || die 6 "$bases_file must set both BASE_IMAGE_NAME and BASE_IMAGE_REF"
    [[ ${B[BASE_IMAGE_NAME]} == "${V[BASE_IMAGE_NAME]:-}" ]] || die 6 "$bases_file names ${B[BASE_IMAGE_NAME]}, but lab/versions.env names ${V[BASE_IMAGE_NAME]:-nothing}"
    [[ ${B[BASE_IMAGE_REF]} =~ ^${B[BASE_IMAGE_NAME]%%:*}@sha256:[0-9a-f]{64}$ ]] || die 6 "BASE_IMAGE_REF in $bases_file must be ${B[BASE_IMAGE_NAME]%%:*}@sha256:<64 hex>"
    if [[ $versions_base_ref != UNRESOLVED && $versions_base_ref != "${B[BASE_IMAGE_REF]}" ]]; then
        die 6 "$bases_file conflicts with the digest committed in lab/versions.env"
    fi
    V[BASE_IMAGE_REF]=${B[BASE_IMAGE_REF]}
    bases_file_sha=$(hash_of "$bases_file")
    bases_origin="operator file sha256:$bases_file_sha"
fi

for key in OPEN5GS_REPO_URL OPEN5GS_TAG OPEN5GS_COMMIT UERANSIM_REPO_URL UERANSIM_TAG UERANSIM_COMMIT TARGET_PLATFORM BASE_IMAGE_NAME BASE_IMAGE_REF BUILDKIT_IMAGE_REF; do
    [[ -n ${V[$key]:-} ]] || die 2 "lab/versions.env does not set $key"
done
[[ ${V[OPEN5GS_COMMIT]} =~ ^[0-9a-f]{40}$ && ${V[UERANSIM_COMMIT]} =~ ^[0-9a-f]{40}$ ]] || die 2 "the expected commits must be 40 lowercase hex characters"
[[ -z ${V[OPEN5GS_TAG_OBJECT]:-} || ${V[OPEN5GS_TAG_OBJECT]} =~ ^[0-9a-f]{40}$ ]] || die 2 "OPEN5GS_TAG_OBJECT must be empty or 40 hex characters"
[[ -z ${V[UERANSIM_TAG_OBJECT]:-} || ${V[UERANSIM_TAG_OBJECT]} =~ ^[0-9a-f]{40}$ ]] || die 2 "UERANSIM_TAG_OBJECT must be empty or 40 hex characters"
[[ ${V[BUILDKIT_IMAGE_REF]} =~ ^moby/buildkit@sha256:[0-9a-f]{64}$ ]] || die 2 "BUILDKIT_IMAGE_REF must be moby/buildkit@sha256:<64 hex>"
[[ ${V[TARGET_PLATFORM]} == linux/amd64 ]] || die 2 "only linux/amd64 is supported, not ${V[TARGET_PLATFORM]}"
[[ ${V[BASE_IMAGE_NAME]} =~ ^[a-z0-9._/-]+:[A-Za-z0-9._-]+$ ]] || die 2 "BASE_IMAGE_NAME must look like name:tag"
if [[ ${V[BASE_IMAGE_REF]} != UNRESOLVED ]]; then
    [[ ${V[BASE_IMAGE_REF]} =~ ^${V[BASE_IMAGE_NAME]%%:*}@sha256:[0-9a-f]{64}$ ]] || die 6 "BASE_IMAGE_REF must be ${V[BASE_IMAGE_NAME]%%:*}@sha256:<64 hex>, not ${V[BASE_IMAGE_REF]}"
fi

# Hash every input once, at entry. Every build re-checks these before it starts,
# so a recipe edited mid-run is refused instead of recorded under the wrong hash.
entry_git_status=$git_status
entry_h_do=$(hash_of lab/build/Dockerfile.open5gs)
entry_h_du=$(hash_of lab/build/Dockerfile.ueransim)
entry_h_script=$(hash_of scripts/build-lab.sh)

inputs_unchanged() {
    local head tree
    head=$(git rev-parse HEAD) || return 1
    [[ $head == "$git_sha" ]] || return 1
    tree=$(git status --porcelain=v1 --untracked-files=all --ignore-submodules=none) || return 1
    [[ $tree == "$entry_git_status" ]] || return 1
    [[ $(hash_of lab/versions.env) == "$versions_sha" ]] || return 1
    [[ $(hash_of lab/build/Dockerfile.open5gs) == "$entry_h_do" ]] || return 1
    [[ $(hash_of lab/build/Dockerfile.ueransim) == "$entry_h_du" ]] || return 1
    [[ $(hash_of scripts/build-lab.sh) == "$entry_h_script" ]] || return 1
}

# ---------------------------------------------------------------- evidence
started_at=$(date -u +%Y-%m-%dT%H:%M:%SZ) || die 2 "cannot read the start time"
stamp=$(date -u +%Y%m%dT%H%M%SZ) || die 2 "cannot timestamp the attempt"
nonce=$(cat /proc/sys/kernel/random/uuid) || die 2 "cannot allocate a unique attempt ID"
[[ $nonce =~ ^[0-9a-f-]{36}$ ]] || die 2 "invalid attempt nonce"
attempt_id="build-$stamp-$nonce"
short_id=${nonce%%-*}
builder_suffix=$nonce
series=${series:-$attempt_id}
run_dir="runs/$attempt_id"
[[ ! -L runs ]] || die 2 "runs must not redirect evidence through a symlink"
git check-ignore -q -- "$run_dir/" || die 2 "run directory must be gitignored"
mkdir -p runs || die 2 "cannot create runs"
mkdir -m 700 "$run_dir" || die 2 "cannot create $run_dir"
mkdir -m 700 "$run_dir/logs" "$run_dir/checks" "$run_dir/memory" || die 2 "cannot create evidence directories"
rows_file="$run_dir/rows.ndjson"
checks_file="$run_dir/checks.ndjson"
cleanup_file="$run_dir/cleanup.ndjson"
: >"$rows_file"
: >"$checks_file"
: >"$cleanup_file"

stage=precondition
failure_stage=
owned_builders=()
declare -A BUILDER_CTR=() BUILDER_VOLS=() BUILDER_MADE=() BUILDER_PENDING=() BUILDER_CID=()
NEW_BUILDER=
cleanup_note=ok
success_message=
expected_rows=0
expected_selftest_checks=0
sampler_pid=
host_info='{}'
docker_server='unavailable'

# ------------------------------------------------------------- build.json
write_build_json() {
    local status=$1
    set +e
    jq -n \
        --arg attempt "$attempt_id" --arg series "$series" --arg started "$started_at" \
        --arg finished "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        --arg sha "$git_sha" --arg branch "$git_branch" --arg tree "$tree_state" \
        --arg mode "$mode" --arg component "$component" --argjson jobs "$jobs" \
        --arg self_test "$do_selftest" --arg resolve "$do_resolve" \
        --arg platform "${V[TARGET_PLATFORM]}" \
        --arg o_url "${V[OPEN5GS_REPO_URL]}" --arg o_tag "${V[OPEN5GS_TAG]}" --arg o_obj "${V[OPEN5GS_TAG_OBJECT]:-}" --arg o_commit "${V[OPEN5GS_COMMIT]}" \
        --arg u_url "${V[UERANSIM_REPO_URL]}" --arg u_tag "${V[UERANSIM_TAG]}" --arg u_obj "${V[UERANSIM_TAG_OBJECT]:-}" --arg u_commit "${V[UERANSIM_COMMIT]}" \
        --arg base_name "${V[BASE_IMAGE_NAME]}" --arg base_ref "${V[BASE_IMAGE_REF]}" --arg base_origin "$bases_origin" \
        --arg h_versions "$versions_sha" --arg h_bases "$bases_file_sha" \
        --arg h_do "$entry_h_do" --arg h_du "$entry_h_du" \
        --arg h_script "$entry_h_script" --arg h_pre "$preflight_sha" \
        --argjson host "$host_info" --arg docker_server "$docker_server" \
        --arg failure_stage "$failure_stage" --arg cleanup "$cleanup_note" --argjson status "$status" \
        --slurpfile rows "$rows_file" --slurpfile checks "$checks_file" --slurpfile cleanups "$cleanup_file" \
        '{
          attempt_id: $attempt, series_id: $series, started_at: $started, finished_at: $finished,
          exit_status: $status, failure_stage: (if $failure_stage == "" then null else $failure_stage end),
          cleanup: { note: $cleanup, attempts: $cleanups },
          repository: { sha: $sha, branch: $branch, tree: $tree },
          request: { mode: $mode, component: $component, jobs: $jobs,
                     resolve_bases: ($resolve == "1"), self_test_pin_mismatch: ($self_test == "1") },
          platform: $platform,
          sources: {
            open5gs: { url: $o_url, tag: $o_tag, tag_object: (if $o_obj == "" then null else $o_obj end), commit: $o_commit },
            ueransim: { url: $u_url, tag: $u_tag, tag_object: (if $u_obj == "" then null else $u_obj end), commit: $u_commit }
          },
          base_image: { name: $base_name, ref: $base_ref, origin: $base_origin },
          input_sha256: { versions_env: $h_versions, bases_file: (if $h_bases == "" then null else $h_bases end),
                          dockerfile_open5gs: $h_do, dockerfile_ueransim: $h_du,
                          build_script: $h_script, preflight_script: $h_pre },
          host: $host, docker_server: $docker_server,
          builds: $rows, checks: $checks
        }' >"$run_dir/build.json.tmp" 2>"$run_dir/build-json.err" && mv "$run_dir/build.json.tmp" "$run_dir/build.json"
    local rc=$?
    set -e
    return $rc
}

# --------------------------------------------------------------- cleanup
stop_sampler() {
    if [[ -n $sampler_pid ]]; then
        kill "$sampler_pid" 2>/dev/null || true
        wait "$sampler_pid" 2>/dev/null || true
        sampler_pid=
    fi
}

# Remove what this run can show it created. A container or volume is removed only
# if it carries this attempt's label, and a builder only if this run's own create
# call succeeded. A matching name is never enough. Removal counts as done only
# when no creation is unresolved and successful inventories of builders,
# containers and volumes show none of the names. A failed or timed-out inventory
# is not proof of absence.
remove_builder() {
    local b=$1 phase=$2 log="$run_dir/logs/cleanup.log" ok=true problems=() listing n v owner info
    local ctr=${BUILDER_CTR[$b]:-$b-buildkit}
    local -a vols=()
    read -r -a vols <<<"${BUILDER_VOLS[$b]:-$b-state}"
    if [[ -n ${BUILDER_PENDING[$b]:-} ]]; then
        ok=false; problems+=("outcome of ${BUILDER_PENDING[$b]} is unknown, it may still complete")
    fi
    {
        echo "== $phase: remove builder $b"
        if [[ -n ${BUILDER_MADE[$b]:-} ]]; then
            timeout --kill-after=5 60 docker buildx rm --force "$b"
            echo "buildx rm status $?"
        fi
        # Act only on a lookup that succeeded. Remove the container by the ID that
        # was checked, so another container taking the name is never the target.
        if info=$(timeout --kill-after=5 60 docker container inspect --format '{{.Id}} {{index .Config.Labels "aegis.attempt"}}' "${BUILDER_CID[$b]:-$ctr}") \
            && [[ ${info#* } == "$builder_suffix" ]]; then
            timeout --kill-after=5 60 docker rm --force --volumes "${info%% *}"
            echo "container rm status $?"
        else
            echo "container not removed: no successful lookup with this attempt's label"
        fi
        for v in "${vols[@]}"; do
            if owner=$(timeout --kill-after=5 60 docker volume inspect --format '{{index .Labels "aegis.attempt"}}' "$v") \
                && [[ $owner == "$builder_suffix" ]]; then
                timeout --kill-after=5 60 docker volume rm "$v"
                echo "volume rm status $?"
            else
                echo "volume $v not removed: no successful lookup with this attempt's label"
            fi
        done
    } >>"$log" 2>&1 || true
    if listing=$(timeout --kill-after=5 60 docker buildx ls --format '{{.Name}}' 2>>"$log"); then
        ! grep -Fxq -- "$b" <<<"$listing" || { ok=false; problems+=("builder still listed"); }
    else
        ok=false; problems+=("builder inventory failed")
    fi
    if listing=$(timeout --kill-after=5 60 docker ps -a --format '{{.Names}}' 2>>"$log"); then
        ! grep -Fxq -- "$ctr" <<<"$listing" || { ok=false; problems+=("container $ctr still present"); }
    else
        ok=false; problems+=("container inventory failed")
    fi
    if listing=$(timeout --kill-after=5 60 docker volume ls -q 2>>"$log"); then
        for v in "${vols[@]}"; do
            ! grep -Fxq -- "$v" <<<"$listing" || { ok=false; problems+=("volume $v still present"); }
        done
    else
        ok=false; problems+=("volume inventory failed")
    fi
    n=${#problems[@]}
    jq -nc --arg builder "$b" --arg phase "$phase" --arg ctr "$ctr" --arg vols "${vols[*]}" --argjson verified "$ok" --arg why "${problems[*]:-}" \
        '{builder: $builder, phase: $phase, container: $ctr, volumes: $vols, verified_removed: $verified, problems: $why}' >>"$cleanup_file" \
        || { echo "ERROR: cannot record the cleanup of $b in $cleanup_file" >&2; return 1; }
    ((n == 0))
}

drop_builder() {
    local keep=() b
    for b in "${owned_builders[@]}"; do [[ $b == "$1" ]] || keep+=("$b"); done
    owned_builders=("${keep[@]}")
}

# Evidence a successful run must have. Returns nonzero if any is missing.
required_evidence_ok() {
    local f="$run_dir/build.json"
    if ((do_resolve)); then
        [[ -s $run_dir/bases.env ]] && grep -Eqx 'BASE_IMAGE_REF=[a-z0-9._/-]+@sha256:[0-9a-f]{64}' "$run_dir/bases.env"
    elif ((do_selftest)); then
        jq -e --argjson n "$expected_selftest_checks" '(.checks | length) == $n and (.checks | all(.pass))' "$f" >/dev/null
    else
        jq -e --argjson n "$expected_rows" '
            (.builds | length) == $n
            and (.builds | all(.built == true and .checks_passed == true and .installed_files_sha256_of_listing != "unavailable"))
            and (.checks | length > 0 and all(.pass))' "$f" >/dev/null
    fi
}

validate_build_json() {
    local status=$1
    jq -e --arg a "$attempt_id" --argjson s "$status" '
        type == "object" and .attempt_id == $a and .exit_status == $s
        and (.builds | type == "array") and (.checks | type == "array")' "$run_dir/build.json" >/dev/null 2>>"$run_dir/build-json.err"
}

on_exit() {
    local status=$?
    trap - EXIT
    set +e
    stop_sampler
    local b
    for b in "${owned_builders[@]}"; do
        if ! remove_builder "$b" exit; then
            cleanup_note="builder $b was not verified as removed; see logs/cleanup.log and cleanup.ndjson"
            echo "WARNING: $cleanup_note" >&2
            ((status == 0)) && status=3
        fi
    done
    if ((status != 0)) && [[ -z $failure_stage ]]; then
        failure_stage=$stage
    fi
    # Finalize the evidence. A run whose record is missing or incomplete has failed.
    local saved=1
    if write_build_json "$status" && validate_build_json "$status"; then
        saved=0
        if ((status == 0)) && ! required_evidence_ok; then
            echo "ERROR: required evidence is missing or incomplete; see $run_dir/build.json" >&2
            saved=1
        fi
    else
        echo "ERROR: build.json could not be written or validated; see $run_dir/build-json.err" >&2
    fi
    if ((saved != 0)) && ((status == 0)); then
        status=1
        failure_stage=evidence_finalization
        if ! { write_build_json "$status" && validate_build_json "$status"; }; then
            printf 'exit_status=%s\nfailure_stage=%s\nreason=build.json could not be written or validated\n' "$status" "$failure_stage" >"$run_dir/EVIDENCE-INCOMPLETE.txt"
        fi
    fi
    if ((status == 0)) && [[ -n $success_message ]]; then
        echo "$success_message"
    fi
    echo "Evidence: $run_dir (exit status $status)"
    exit "$status"
}
trap on_exit EXIT
trap 'exit 130' INT TERM

# -------------------------------------------------------------- docker
stage=docker
timeout --kill-after=5 60 docker info >/dev/null 2>&1 || die 2 "the Docker daemon is not reachable"
timeout --kill-after=5 60 docker buildx version >/dev/null 2>&1 || die 2 "docker buildx is not available"
server_os=$(timeout --kill-after=5 60 docker info --format '{{.OSType}}/{{.Architecture}}' 2>/dev/null) || die 2 "cannot read the Docker server platform"
[[ $server_os == linux/x86_64 || $server_os == linux/amd64 ]] || die 2 "the Docker server is $server_os, not linux/amd64"
docker_server=$(timeout --kill-after=5 60 docker version --format '{{.Server.Version}}' 2>/dev/null || echo unavailable)
host_info=$(jq -n \
    --arg docker_client "$(timeout --kill-after=5 60 docker version --format '{{.Client.Version}}' 2>/dev/null || echo unavailable)" \
    --arg buildx "$(timeout --kill-after=5 60 docker buildx version 2>/dev/null | head -n 1 || echo unavailable)" \
    --arg os "$(timeout --kill-after=5 60 docker info --format '{{.OperatingSystem}}' 2>/dev/null || echo unavailable)" \
    --arg store "$(timeout --kill-after=5 60 docker info --format '{{.Driver}}' 2>/dev/null || echo unavailable)" \
    --arg mem "$(timeout --kill-after=5 60 docker info --format '{{.MemTotal}}' 2>/dev/null || echo unavailable)" \
    --arg kernel "$(uname -r)" \
    --arg wsl_mem "$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo unavailable)" \
    --arg wsl_swap "$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo unavailable)" \
    '{docker_client: $docker_client, buildx: $buildx, daemon_os: $os, daemon_storage_driver: $store,
      daemon_mem_total_bytes: $mem, kernel: $kernel, visible_mem_kb: $wsl_mem, visible_swap_kb: $wsl_swap}')

# ------------------------------------------------------------- base image
# Print the digest of the linux/amd64 manifest behind NAME:TAG.
resolve_amd64_digest() {
    local name=$1 raw
    raw=$(timeout --kill-after=5 120 docker buildx imagetools inspect --raw "$name") || return 1
    jq -r '
        [ .manifests[]?
          | select(.platform.os == "linux" and .platform.architecture == "amd64"
                   and ((.platform.variant // "") == "")
                   and ((.annotations["vnd.docker.reference.type"] // "") == ""))
          | .digest ] as $d
        | if ($d | length) == 1 then $d[0] else error("expected exactly one linux/amd64 manifest, found \($d | length)") end
    ' <<<"$raw"
}

if ((do_resolve)); then
    stage=resolve_bases
    repo_name=${V[BASE_IMAGE_NAME]%%:*}
    digest=$(resolve_amd64_digest "${V[BASE_IMAGE_NAME]}") || { failure_stage=resolve_bases; die 6 "could not resolve ${V[BASE_IMAGE_NAME]} to one linux/amd64 digest"; }
    [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { failure_stage=resolve_bases; die 6 "unexpected digest format: $digest"; }
    ref="$repo_name@$digest"
    # Verify the digest names a linux/amd64 image: fetch it and inspect it.
    timeout --kill-after=10 600 docker pull --platform linux/amd64 "$ref" >"$run_dir/logs/resolve-pull.log" 2>&1 || { failure_stage=resolve_bases; die 6 "could not pull $ref; see $run_dir/logs/resolve-pull.log"; }
    got=$(timeout --kill-after=5 60 docker image inspect --format '{{.Os}}/{{.Architecture}}' "$ref" 2>/dev/null) || { failure_stage=resolve_bases; die 6 "cannot inspect $ref"; }
    [[ $got == linux/amd64 ]] || { failure_stage=resolve_bases; die 6 "$ref is $got, not linux/amd64"; }
    {
        echo "# Resolved by scripts/build-lab.sh --resolve-bases in $attempt_id."
        echo "# The digest is for the linux/amd64 manifest of ${V[BASE_IMAGE_NAME]} at resolution time."
        echo "BASE_IMAGE_NAME=${V[BASE_IMAGE_NAME]}"
        echo "BASE_IMAGE_REF=$ref"
    } >"$run_dir/bases.env"
    V[BASE_IMAGE_REF]=$ref
    echo "Resolved ${V[BASE_IMAGE_NAME]} to the linux/amd64 manifest $digest (verified: $got)."
    echo "Lines for lab/versions.env, also saved in $run_dir/bases.env:"
    echo "BASE_IMAGE_NAME=${V[BASE_IMAGE_NAME]}"
    echo "BASE_IMAGE_REF=$ref"
    if [[ $versions_base_ref == UNRESOLVED ]]; then
        echo "lab/versions.env still says UNRESOLVED. Use them for a first build with: --bases-file $run_dir/bases.env"
    elif [[ $versions_base_ref == "$ref" ]]; then
        echo "This is the digest already committed in lab/versions.env."
    else
        echo "NOTE: this differs from the digest committed in lab/versions.env ($versions_base_ref). The tag may have moved. Nothing was changed."
    fi
    stage="done"
    exit 0
fi

stage=base_image
if [[ ${V[BASE_IMAGE_REF]} == UNRESOLVED ]]; then
    die 6 "BASE_IMAGE_REF is UNRESOLVED in lab/versions.env. Run: bash scripts/build-lab.sh --resolve-bases, then pass --bases-file, or commit the digest."
fi
[[ ${V[BASE_IMAGE_REF]} =~ ^[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] || die 6 "BASE_IMAGE_REF must be name@sha256:<64 hex>, not ${V[BASE_IMAGE_REF]}"
base_ref=${V[BASE_IMAGE_REF]}

# ---------------------------------------------------------------- builders
# Create and start a builder owned by this run; its name is left in NEW_BUILDER.
# This must not run in a command substitution, or the ownership record is lost.
new_builder() {
    local letter=$1 name="aegis-lab-${1,,}-$builder_suffix"
    local ctr="$name-buildkit" vol="$name-state" image=${V[BUILDKIT_IMAGE_REF]} listing
    local log="$run_dir/logs/builder-$letter-create.log"
    stage=create_builder_$letter
    # None of the three names may exist already, or cleanup could remove
    # something this run did not create.
    listing=$(timeout --kill-after=5 60 docker buildx ls --format '{{.Name}}') || die 1 "cannot list builders"
    ! grep -Fxq -- "$name" <<<"$listing" || die 1 "builder $name already exists"
    listing=$(timeout --kill-after=5 60 docker ps -a --format '{{.Names}}') || die 1 "cannot list containers"
    ! grep -Fxq -- "$ctr" <<<"$listing" || die 1 "container $ctr already exists"
    listing=$(timeout --kill-after=5 60 docker volume ls -q) || die 1 "cannot list volumes"
    ! grep -Fxq -- "$vol" <<<"$listing" || die 1 "volume $vol already exists"
    timeout --kill-after=10 600 docker pull "$image" >"$log" 2>&1 || die 1 "cannot pull $image; see $log"
    # Track the names before creating anything. Each creation stays pending until
    # its command succeeds, so a failure, timeout or interrupt leaves the outcome
    # recorded as unknown: the daemon may still finish the request.
    owned_builders+=("$name")
    BUILDER_CTR[$name]=$ctr
    BUILDER_VOLS[$name]=$vol
    BUILDER_PENDING[$name]="docker volume create"
    timeout --kill-after=10 60 docker volume create --label "aegis.attempt=$builder_suffix" "$vol" >>"$log" 2>&1 \
        || die 1 "cannot create volume $vol; see $log"
    unset 'BUILDER_PENDING[$name]'
    # volume create succeeds for an existing name, so check whose volume this is.
    local owner
    owner=$(timeout --kill-after=5 60 docker volume inspect --format '{{index .Labels "aegis.attempt"}}' "$vol") || die 1 "cannot inspect volume $vol"
    [[ $owner == "$builder_suffix" ]] || die 1 "volume $vol was not created by this attempt"
    # BuildKit is started directly and attached with the remote driver. On the
    # project laptop the docker-container driver stalled while creating it.
    BUILDER_PENDING[$name]="docker run"
    local cid
    cid=$(timeout --kill-after=10 120 docker run --detach --privileged --pull never --name "$ctr" \
        --label "aegis.attempt=$builder_suffix" --volume "$vol:/var/lib/buildkit" "$image" 2>>"$log") \
        || die 1 "cannot start container $ctr; see $log"
    [[ $cid =~ ^[0-9a-f]{64}$ ]] || die 1 "docker run did not return a container ID for $ctr"
    BUILDER_CID[$name]=$cid
    BUILDER_PENDING[$name]="docker buildx create"
    timeout --kill-after=10 60 docker buildx create --name "$name" --driver remote "docker-container://$ctr" >>"$log" 2>&1 \
        || die 1 "cannot create builder $name; see $log"
    BUILDER_MADE[$name]=1
    unset 'BUILDER_PENDING[$name]'
    local boot_rc=0
    timeout --kill-after=10 300 docker buildx inspect --bootstrap "$name" >"$run_dir/logs/builder-$letter-bootstrap.log" 2>&1 || boot_rc=$?
    if ((boot_rc == 124 || boot_rc == 137)); then
        die 1 "builder $name did not start within 300 seconds (Docker Desktop may be stalled); see $run_dir/logs/builder-$letter-bootstrap.log"
    elif ((boot_rc != 0)); then
        die 1 "cannot start builder $name; see $run_dir/logs/builder-$letter-bootstrap.log"
    fi
    local report="$run_dir/logs/builder-$letter-bootstrap.log"
    if grep -qE '^(Error|ERROR):' "$report" || ! grep -qE '^Status:[[:space:]]+running[[:space:]]*$' "$report" \
        || ! grep -qE '^[[:space:]]*Platforms:.*linux/amd64([^/0-9]|$)' "$report"; then
        die 1 "builder $name did not report a running linux/amd64 worker; see $report"
    fi
    NEW_BUILDER=$name
}

builder_container() {
    printf '%s' "${BUILDER_CTR[$1]:-}"
}

builder_image_note() {
    local c
    c=$(builder_container "$1")
    [[ -n $c ]] || { echo unavailable; return; }
    timeout --kill-after=5 60 docker inspect --format '{{.Config.Image}} {{.Image}}' "$c" 2>/dev/null || echo unavailable
}

# ---------------------------------------------------------- memory samples
start_sampler() {
    local file=$1 container=$2
    (
        set +e
        echo "epoch_s mem_available_kb swap_free_kb buildkit_mem"
        while :; do
            avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null)
            swap=$(awk '/^SwapFree:/ {print $2}' /proc/meminfo 2>/dev/null)
            bk=unavailable
            if [[ -n $container ]]; then
                bk=$(timeout --kill-after=5 8 docker stats --no-stream --format '{{.MemUsage}}' "$container" 2>/dev/null | awk '{print $1}')
                [[ -n $bk ]] || bk=unavailable
            fi
            echo "$(date +%s) ${avail:-unavailable} ${swap:-unavailable} $bk"
            sleep "$SAMPLE_SECONDS"
        done
    ) >"$file" 2>/dev/null &
    sampler_pid=$!
}

# Summarise a samples file as JSON: minimum available memory, maximum swap in
# use against the swap seen first, and the largest BuildKit container reading.
summarise_samples() {
    local file=$1
    awk '
        function bytes(s,   n, u) {
            if (s !~ /^[0-9.]+[KMG]iB$|^[0-9.]+B$/) return -1
            n = s + 0
            u = s; sub(/^[0-9.]+/, "", u)
            if (u == "KiB") return n * 1024
            if (u == "MiB") return n * 1048576
            if (u == "GiB") return n * 1073741824
            return n
        }
        NR == 1 { next }
        $2 ~ /^[0-9]+$/ { n++; if (minA == "" || $2 < minA) minA = $2 }
        $3 ~ /^[0-9]+$/ { if (swap0 == "") swap0 = $3; if (minS == "" || $3 < minS) minS = $3 }
        { b = bytes($4); if (b >= 0 && b > maxB) maxB = b }
        END {
            printf "{\"samples\": %d, \"min_mem_available_kb\": %s, \"max_swap_used_since_first_sample_kb\": %s, \"max_buildkit_container_bytes\": %s}\n",
                n + 0, (minA == "" ? "\"unavailable\"" : minA),
                (swap0 == "" ? "\"unavailable\"" : swap0 - minS),
                (maxB == "" ? "\"unavailable\"" : sprintf("%.0f", maxB))
        }' "$file"
}

# ------------------------------------------------------------ check helpers
cur_row=
row_checks_failed=0

record_check() {
    local name=$1 pass=$2 expected=$3 actual=$4
    jq -nc --arg row "$cur_row" --arg name "$name" --argjson pass "$pass" --arg expected "$expected" --arg actual "$actual" \
        '{row: $row, name: $name, pass: $pass, expected: $expected, actual: $actual}' >>"$checks_file"
    if [[ $pass == true ]]; then
        printf '  PASS  %s\n' "$name"
    else
        printf '  FAIL  %s (expected %s; got %s)\n' "$name" "$expected" "$actual"
        row_checks_failed=$((row_checks_failed + 1))
    fi
}

# run_check NAME TAG EXPECTED_STATUS EXPECTED_STDOUT_PRINTF_FORMAT STDERR_RULE [docker run options] -- ENTRYPOINT [ARGS]
# STDERR_RULE is "empty", "any" or "contains:TEXT".
run_check() {
    local name=$1 tag=$2 want_status=$3 out_fmt=$4 err_rule=$5
    shift 5
    local -a opts=()
    while (($#)) && [[ $1 != -- ]]; do opts+=("$1"); shift; done
    shift
    local entry=$1
    shift
    local dir="$run_dir/checks/$cur_row" st=0 ok=true why=
    mkdir -p "$dir"
    timeout --kill-after=5 120 docker run --rm --network none --pull never "${opts[@]}" --entrypoint "$entry" "$tag" "$@" >"$dir/$name.out" 2>"$dir/$name.err" || st=$?
    printf '%s\n' "$st" >"$dir/$name.status"
    [[ $st == "$want_status" ]] || { ok=false; why="status $st"; }
    if [[ $out_fmt != - ]]; then
        # shellcheck disable=SC2059
        printf "$out_fmt" >"$dir/$name.expected-out"
        cmp -s "$dir/$name.out" "$dir/$name.expected-out" || { ok=false; why="$why stdout differs"; }
    fi
    case $err_rule in
        empty) [[ ! -s $dir/$name.err ]] || { ok=false; why="$why stderr not empty"; } ;;
        contains:*) grep -qF -- "${err_rule#contains:}" "$dir/$name.err" || { ok=false; why="$why stderr lacks '${err_rule#contains:}'"; } ;;
        any) ;;
    esac
    record_check "$name" "$ok" "status $want_status, stdout ${out_fmt//\\n/\\\\n}, stderr $err_rule" "${why:-as expected}"
}

# Container-side scripts. Each fails loudly: a failed ldd, find or sha256sum
# makes the script exit nonzero and print a marker, and the host re-checks the
# output, so no pipeline can hide a failed producer.
# shellcheck disable=SC2016  # the body is run by the container's shell, not expanded here
LDD_BODY='rc=0; n=0
for f in "$@"; do
    n=$((n + 1))
    echo "== $f"
    if [ ! -f "$f" ]; then echo "LDD-FAILED $f (not a regular file)"; rc=1; continue; fi
    if out=$(ldd "$f" 2>&1); then printf "%s\n" "$out"; else echo "LDD-FAILED $f"; printf "%s\n" "$out"; rc=1; fi
done
echo "LDD-COUNT $n"
exit $rc'
# shellcheck disable=SC2016
MANIFEST_BODY='cd "$1" || exit 2
find . -type f >/tmp/aegis-list.raw || exit 3
sort /tmp/aegis-list.raw >/tmp/aegis-list || exit 3
[ -s /tmp/aegis-list ] || exit 4
while IFS= read -r f; do sha256sum "$f" || exit 5; done </tmp/aegis-list
exit 0'

# Validate a linkage report: no failed or unresolved library and at least N executables.
validate_linkage() {
    local file=$1 min=$2 count bad
    bad=$(grep -cE 'LDD-FAILED|not found' "$file" || true)
    count=$(awk '$1 == "LDD-COUNT" {print $2}' "$file")
    if [[ $bad == 0 && ${count:-0} -ge $min ]]; then
        record_check linkage_resolved true "no failed or unresolved library, at least $min executables" "${count} executables, none unresolved"
    else
        record_check linkage_resolved false "no failed or unresolved library, at least $min executables" "${count:-0} executables, $bad problem line(s)"
    fi
}

# Validate a file manifest: every line is "<64 hex>  ./path", the required paths
# are present, and the listing is not empty.
validate_manifest() {
    local file=$1 lines malformed missing=() req
    shift
    lines=$(wc -l <"$file")
    malformed=$(grep -cvE '^[0-9a-f]{64}  \./.+$' "$file" || true)
    for req in "$@"; do
        awk -v p="$req" '$2 == p {found = 1} END {exit !found}' "$file" || missing+=("$req")
    done
    if ((lines > 0 && malformed == 0 && ${#missing[@]} == 0)); then
        record_check file_manifest true "non-empty manifest of well-formed rows with all required paths" "$lines files"
        return 0
    fi
    record_check file_manifest false "non-empty manifest of well-formed rows with all required paths" "$lines rows, $malformed malformed, missing: ${missing[*]:-none}"
    return 1
}

# Validate build-info.txt: each required key is present and non-empty.
validate_build_info() {
    local file=$1 k v ok
    shift
    for k in "$@"; do
        v=$(awk -F= -v k="$k" '$1 == k {sub(/^[^=]*=/, ""); print; exit}' "$file")
        ok=true; [[ -n $v ]] || ok=false
        record_check "build_info_$k" "$ok" "a non-empty value" "${v:-missing}"
    done
}

check_image() {
    local comp=$1 tag=$2 dir="$run_dir/checks/$cur_row" labels info want_commit want_obj want_tag b
    mkdir -p "$dir"
    local ucomp=${comp^^}
    want_commit=${V[${ucomp}_COMMIT]}
    want_obj=${V[${ucomp}_TAG_OBJECT]:-}
    want_tag=${V[${ucomp}_TAG]}

    labels=$(timeout --kill-after=5 60 docker image inspect --format '{{json .Config.Labels}}' "$tag") || labels='{}'
    printf '%s\n' "$labels" >"$dir/labels.json"
    local ok=true got
    got=$(jq -r '."org.opencontainers.image.revision" // "missing"' <<<"$labels")
    [[ $got == "$want_commit" ]] || ok=false
    record_check label_revision "$ok" "$want_commit" "$got"
    ok=true; got=$(jq -r '."org.opencontainers.image.version" // "missing"' <<<"$labels")
    [[ $got == "$want_tag" ]] || ok=false
    record_check label_version "$ok" "$want_tag" "$got"
    ok=true; got=$(jq -r '."aegis.lab.base" // "missing"' <<<"$labels")
    [[ $got == "$base_ref" ]] || ok=false
    record_check label_base "$ok" "$base_ref" "$got"

    run_check build_info "$tag" 0 - any -- /bin/cat /opt/aegis-lab/build-info.txt
    info="$dir/build-info.txt"
    cp "$dir/build_info.out" "$info"
    ok=true; got=$(awk -F= '$1 == "commit" {print $2}' "$info")
    [[ $got == "$want_commit" ]] || ok=false
    record_check build_info_commit "$ok" "$want_commit" "${got:-missing}"
    if [[ -n $want_obj ]]; then
        ok=true; got=$(awk -F= '$1 == "tag_object" {print $2}' "$info")
        [[ $got == "$want_obj" ]] || ok=false
        record_check build_info_tag_object "$ok" "$want_obj" "${got:-missing}"
    fi
    ok=true; got=$(awk -F= '$1 == "base_ref" {print $2}' "$info")
    [[ $got == "$base_ref" ]] || ok=false
    record_check build_info_base_ref "$ok" "$base_ref" "${got:-missing}"
    run_check packages "$tag" 0 - any -- /bin/cat /opt/aegis-lab/packages.txt
    local pk_lines pk_missing=() want_pk
    pk_lines=$(wc -l <"$dir/packages.out")
    for want_pk in libsctp1 iproute2; do
        awk -v p="$want_pk" '$1 == p || $1 == p ":amd64" {f = 1} END {exit !f}' "$dir/packages.out" || pk_missing+=("$want_pk")
    done
    if ((pk_lines >= 20 && ${#pk_missing[@]} == 0)); then
        record_check packages_recorded true "at least 20 package rows including libsctp1 and iproute2" "$pk_lines rows"
    else
        record_check packages_recorded false "at least 20 package rows including libsctp1 and iproute2" "$pk_lines rows, missing: ${pk_missing[*]:-none}"
    fi

    if [[ $comp == open5gs ]]; then
        for b in nrfd scpd amfd smfd upfd ausfd udmd udrd pcfd; do
            run_check "version_open5gs-$b" "$tag" 0 "Open5GS ${V[OPEN5GS_TAG]}\n\n" empty -- "/opt/open5gs/bin/open5gs-$b" -v
        done
        validate_build_info "$info" tag gcc meson ninja cmake
        run_check linkage "$tag" 0 - empty -- /bin/sh -c "set -- /opt/open5gs/bin/*; $LDD_BODY" sh
        validate_linkage "$dir/linkage.out" 9
        run_check file_hashes "$tag" 0 - empty -- /bin/sh -c "$MANIFEST_BODY" sh /opt/open5gs
        local -a req=()
        for b in nrfd scpd amfd smfd upfd ausfd udmd udrd pcfd; do req+=("./bin/open5gs-$b"); done
        if validate_manifest "$dir/file_hashes.out" "${req[@]}"; then cp "$dir/file_hashes.out" "$dir/files.sha256"; fi
    else
        for b in nr-gnb nr-ue nr-cli; do
            run_check "version_$b" "$tag" 1 "${V[UERANSIM_TAG]}\n" empty -- "/opt/ueransim/bin/$b" --version
        done
        validate_build_info "$info" tag gcc gxx cmake make
        run_check linkage "$tag" 0 - empty -- /bin/sh -c "$LDD_BODY" sh /opt/ueransim/bin/nr-gnb /opt/ueransim/bin/nr-ue /opt/ueransim/bin/nr-cli /opt/ueransim/lib/libdevbnd.so /opt/ueransim/libexec/aegis-bind-probe
        validate_linkage "$dir/linkage.out" 5
        run_check file_hashes "$tag" 0 - empty -- /bin/sh -c "$MANIFEST_BODY" sh /opt/ueransim
        if validate_manifest "$dir/file_hashes.out" ./bin/nr-gnb ./bin/nr-ue ./bin/nr-cli ./bin/nr-binder ./lib/libdevbnd.so ./libexec/aegis-bind-probe ./libexec/nr-binder.upstream; then
            cp "$dir/file_hashes.out" "$dir/files.sha256"
        fi
        local probe=/opt/ueransim/libexec/aegis-bind-probe
        run_check binder_unwrapped "$tag" 0 '0.0.0.0\n' empty -- "$probe"
        run_check binder_wrapped "$tag" 0 '127.0.0.1\n' empty -- /opt/ueransim/bin/nr-binder 127.0.0.1 "$probe"
        run_check binder_wrapped_other_directory "$tag" 0 '127.0.0.1\n' empty --workdir /tmp -- /opt/ueransim/bin/nr-binder 127.0.0.1 "$probe"
        run_check binder_missing_library_fails "$tag" 66 '' 'contains:cannot read /nonexistent/libdevbnd.so' \
            -e AEGIS_DEVBND_LIB=/nonexistent/libdevbnd.so -- /opt/ueransim/bin/nr-binder 127.0.0.1 "$probe"
        # Control: the unmodified upstream script, run from another directory, loads no
        # library, prints a loader warning and still exits 0 with the wildcard address.
        run_check binder_upstream_wrong_directory_control "$tag" 0 '0.0.0.0\n' 'contains:libdevbnd.so' \
            --workdir /tmp -- /opt/ueransim/libexec/nr-binder.upstream 127.0.0.1 "$probe"
    fi
}

# ------------------------------------------------------------- one build
# Records printed by the build's own processes. BuildKit's plain progress prints
# process output as "#<step> <seconds> <text>". The same words also appear in the
# echoed Dockerfile instruction, in source excerpts (">>>" lines) and in the final
# error summary, so only lines in the process-output shape count as records.
child_records() {
    sed -nE 's/^#[0-9]+[[:space:]]+[0-9]+(\.[0-9]+)?[[:space:]]+(PIN-(OK|MISMATCH) .*)$/\2/p' "$1"
}

# True when BuildKit reported that a step's process exited with status 42, the
# status the pin verification uses. The line must end with that report, which
# command text cannot supply.
log_has_child_exit_42() {
    grep -qE '^(#[0-9]+ )?ERROR: .*did not complete successfully: exit code: 42$' "$1"
}

require_inputs_unchanged() {
    if ! inputs_unchanged; then
        failure_stage="inputs_changed:$1"
        die 2 "the repository or a build input changed during the run (before $1); rerun from a stable checkout"
    fi
}

build_args() {
    local comp=$1 ucomp=${1^^}
    printf '%s\n' \
        --build-arg "BASE_IMAGE_REF=$base_ref" \
        --build-arg "${ucomp}_REPO_URL=${V[${ucomp}_REPO_URL]}" \
        --build-arg "${ucomp}_TAG=${V[${ucomp}_TAG]}" \
        --build-arg "${ucomp}_TAG_OBJECT=${V[${ucomp}_TAG_OBJECT]:-}" \
        --build-arg "${ucomp}_COMMIT=${V[${ucomp}_COMMIT]}" \
        --build-arg "BUILD_JOBS=$jobs"
}

# build_one COMPONENT MODE BUILDER_NAME
build_one() {
    local comp=$1 bmode=$2 builder=$3
    cur_row="$comp-$bmode"
    row_checks_failed=0
    require_inputs_unchanged "$cur_row"
    local tag="aegis-lab/$comp:$bmode-$short_id" log="$run_dir/logs/$cur_row.log" iid_file="$run_dir/$cur_row.iid"
    local -a args=() cache=()
    mapfile -t args < <(build_args "$comp")
    [[ $bmode == warm ]] || cache=(--no-cache)

    echo "== $comp $bmode build (builder $builder, $jobs jobs) =="
    stage="build:$cur_row"
    local t0 t1 rc=0 container
    container=$(builder_container "$builder")
    start_sampler "$run_dir/memory/$cur_row.samples" "$container"
    cp /proc/meminfo "$run_dir/memory/$cur_row.meminfo-before" 2>/dev/null || true
    t0=$(date +%s.%N)
    timeout --kill-after=30 "$BUILD_TIMEOUT" docker buildx build --builder "$builder" --platform "${V[TARGET_PLATFORM]}" \
        --file "lab/build/Dockerfile.$comp" --target runtime --progress=plain \
        "${cache[@]}" "${args[@]}" --iidfile "$iid_file" --load --tag "$tag" lab/build >"$log" 2>&1 || rc=$?
    t1=$(date +%s.%N)
    cp /proc/meminfo "$run_dir/memory/$cur_row.meminfo-after" 2>/dev/null || true
    stop_sampler
    local elapsed mem
    elapsed=$(awk -v a="$t0" -v b="$t1" 'BEGIN {printf "%.1f", b - a}')
    mem=$(summarise_samples "$run_dir/memory/$cur_row.samples" 2>/dev/null) || mem=
    jq -e . <<<"$mem" >/dev/null 2>&1 || mem='{"samples": 0, "min_mem_available_kb": "unavailable", "max_swap_used_since_first_sample_kb": "unavailable", "max_buildkit_container_bytes": "unavailable"}'

    local cached executed
    cached=$(grep -cE '^#[0-9]+ CACHED' "$log" || true)
    executed=$(grep -cE '^#[0-9]+ DONE ' "$log" || true)

    if ((rc != 0)); then
        local exit_code
        local recs
        recs=$(child_records "$log")
        if grep -q '^PIN-MISMATCH ' <<<"$recs" && log_has_child_exit_42 "$log"; then
            echo "  The pinned source did not match versions.env:" >&2
            grep '^PIN-MISMATCH ' <<<"$recs" | sort -u >&2
            failure_stage="pin_verification:$cur_row"
            exit_code=4
        else
            echo "  The build failed (docker exit status $rc). Last lines of $log:" >&2
            tail -n 25 "$log" >&2
            failure_stage="build:$cur_row"
            exit_code=1
        fi
        jq -nc --arg row "$cur_row" --arg comp "$comp" --arg mode "$bmode" --arg builder "$builder" --arg tag "$tag" \
            --argjson rc "$rc" --argjson elapsed "$elapsed" --argjson mem "$mem" --argjson cached "$cached" --argjson executed "$executed" \
            '{row: $row, component: $comp, mode: $mode, builder: $builder, tag: $tag, built: false, docker_exit_status: $rc,
              elapsed_s: $elapsed, memory: $mem, cached_steps: $cached, executed_steps: $executed}' >>"$rows_file"
        exit "$exit_code"
    fi

    local image_id iid size
    image_id=$(timeout --kill-after=5 60 docker image inspect --format '{{.Id}}' "$tag") || { failure_stage="inspect:$cur_row"; die 1 "cannot inspect $tag"; }
    iid=$(cat "$iid_file" 2>/dev/null || echo unavailable)
    size=$(timeout --kill-after=5 60 docker image inspect --format '{{.Size}}' "$tag" 2>/dev/null || echo unavailable)
    echo "  built $tag: image ID $image_id, ${elapsed}s, $cached cached and $executed executed steps"

    stage="checks:$cur_row"
    check_image "$comp" "$tag"

    local info_json='{}'
    if [[ -s "$run_dir/checks/$cur_row/build-info.txt" ]]; then
        info_json=$(jq -Rn '[inputs | select(contains("=")) | {key: (split("=")[0]), value: (split("=")[1:] | join("="))}] | from_entries' <"$run_dir/checks/$cur_row/build-info.txt")
    fi
    local files_sha=unavailable
    [[ -s "$run_dir/checks/$cur_row/files.sha256" ]] && files_sha=$(hash_of "$run_dir/checks/$cur_row/files.sha256")
    local passed=true
    ((row_checks_failed == 0)) || passed=false
    jq -nc --arg row "$cur_row" --arg comp "$comp" --arg mode "$bmode" --arg builder "$builder" --arg tag "$tag" \
        --arg image_id "$image_id" --arg iid "$iid" --arg size "$size" --arg bk "$(builder_image_note "$builder")" \
        --argjson elapsed "$elapsed" --argjson mem "$mem" --argjson cached "$cached" --argjson executed "$executed" \
        --argjson nocache "$([[ $bmode == warm ]] && echo false || echo true)" --argjson info "$info_json" \
        --arg files_sha "$files_sha" --argjson passed "$passed" --argjson failed "$row_checks_failed" \
        '{row: $row, component: $comp, mode: $mode, builder: $builder, builder_image: $bk, tag: $tag, built: true,
          no_cache: $nocache, elapsed_s: $elapsed, cached_steps: $cached, executed_steps: $executed,
          image_id: $image_id, buildkit_iid: $iid, ids_reported_equal: ($image_id == $iid), size_bytes: $size,
          memory: $mem, build_info: $info, installed_files_sha256_of_listing: $files_sha,
          checks_passed: $passed, checks_failed: $failed}' >>"$rows_file"

    if ((row_checks_failed > 0)); then
        failure_stage="checks:$cur_row"
        echo "  $row_checks_failed check(s) failed for $cur_row; evidence is in $run_dir/checks/$cur_row" >&2
        exit 1
    fi
}

# -------------------------------------------------------------- self-test
# Run the verification stage only. A control with the correct pin must print
# PIN-OK; the same command with only the expected commit replaced must exit
# with status 42 and print a commit mismatch whose actual value is the pinned
# commit. Anything else (a network error, another failure, unexpected success)
# fails the test.
selftest_one() {
    local comp=$1 builder=$2 ucomp=${1^^}
    local real=${V[${ucomp}_COMMIT]} wrong=0000000000000000000000000000000000000000
    local -a args=() bad=()
    mapfile -t args < <(build_args "$comp")
    local i
    for i in "${args[@]}"; do
        if [[ $i == "${ucomp}_COMMIT=$real" ]]; then bad+=("${ucomp}_COMMIT=$wrong"); else bad+=("$i"); fi
    done
    cur_row="selftest-$comp"
    stage="selftest:$comp"
    echo "== pin self-test: $comp =="
    require_inputs_unchanged "$cur_row"
    local ctl="$run_dir/logs/$cur_row-control.log" neg="$run_dir/logs/$cur_row-wrong-pin.log" rc_ctl=0 rc_neg=0
    timeout --kill-after=30 900 docker buildx build --builder "$builder" --platform "${V[TARGET_PLATFORM]}" --file "lab/build/Dockerfile.$comp" \
        --target source --progress=plain --no-cache "${args[@]}" lab/build >"$ctl" 2>&1 || rc_ctl=$?
    require_inputs_unchanged "$cur_row"
    timeout --kill-after=30 900 docker buildx build --builder "$builder" --platform "${V[TARGET_PLATFORM]}" --file "lab/build/Dockerfile.$comp" \
        --target source --progress=plain --no-cache "${bad[@]}" lab/build >"$neg" 2>&1 || rc_neg=$?

    # Control: the build succeeds and the child printed exactly one PIN-OK record for
    # this component and commit, and no mismatch record.
    local ok=true got recs
    recs=$(child_records "$ctl")
    got="status $rc_ctl, $(wc -l <<<"$recs" | tr -d ' ') record(s)"
    [[ $rc_ctl == 0 ]] || ok=false
    local obj=${V[${ucomp}_TAG_OBJECT]:-} type=tag
    if [[ -z $obj ]]; then obj=$real type=commit; fi
    local want="PIN-OK component=$comp tag=${V[${ucomp}_TAG]} tag_type=$type tag_object=$obj commit=$real"
    [[ $recs == "$want" ]] || { ok=false; got="$got, records: ${recs//$'\n'/ | }"; }
    record_check "selftest_${comp}_control_passes" "$ok" "status 0 and exactly the record: $want" "$got"

    # Negative: the build fails, BuildKit reports the step's exit status 42, and the
    # only record is the commit mismatch with the wrong expected value and the real
    # actual value. A step that failed for another reason has no such record.
    ok=true
    recs=$(child_records "$neg")
    got="status $rc_neg, records: ${recs//$'\n'/ | }"
    # 1 is the client's ordinary status for a failed build (seen on the laptop).
    # A timeout or a killed client is a failed self-test even if the text matches.
    ((rc_neg == 1)) || ok=false
    local step
    step=$(sed -nE 's/^#([0-9]+)[[:space:]]+[0-9]+(\.[0-9]+)?[[:space:]]+PIN-MISMATCH .*$/\1/p' "$neg")
    if ! [[ $step =~ ^[0-9]+$ ]] || ! grep -qE "^#$step ERROR: .*did not complete successfully: exit code: 42\$" "$neg"; then
        ok=false; got="$got, no exit status 42 report from the step that printed the mismatch"
    fi
    [[ $recs == "PIN-MISMATCH component=$comp field=commit expected=$wrong actual=$real" ]] || { ok=false; got="$got, not exactly the expected commit-mismatch record"; }
    record_check "selftest_${comp}_wrong_pin_rejected" "$ok" "failure with child exit 42 and exactly the record: PIN-MISMATCH component=$comp field=commit expected=$wrong actual=$real" "$got"
    if [[ $ok == false ]]; then
        failure_stage="selftest:$comp"
        echo "  Child records seen: ${recs:-none}. Last lines of $neg:" >&2
        tail -n 15 "$neg" >&2
    fi
}

# ------------------------------------------------------------------- main
comps=()
case $component in
    all) comps=(open5gs ueransim) ;;
    *) comps=("$component") ;;
esac

echo "Attempt $attempt_id (series $series), revision $git_sha, tree $tree_state."
echo "Base image: $base_ref (from $bases_origin)."

if ((do_selftest)); then
    expected_selftest_checks=$((2 * ${#comps[@]}))
    new_builder S
    builder_s=$NEW_BUILDER
    for c in "${comps[@]}"; do
        selftest_one "$c" "$builder_s"
    done
    if ((row_checks_failed > 0)); then
        die 5 "the wrong-pin self-test did not fail for the expected cause; see $run_dir/logs"
    fi
    require_inputs_unchanged "end of self-test"
    stage="done"
    success_message="Self-test passed: a wrong expected commit is rejected, and the control passes."
    exit 0
fi

do_cold=0 do_warm=0 do_clean=0
case $mode in
    all) do_cold=1 do_warm=1 do_clean=1 ;;
    cold) do_cold=1 ;;
    warm) do_cold=1 do_warm=1 ;;
    clean) do_clean=1 ;;
esac

expected_rows=$(( ${#comps[@]} * (do_cold + do_warm + do_clean) ))

if ((do_cold)); then
    new_builder A
    builder_a=$NEW_BUILDER
    for c in "${comps[@]}"; do
        build_one "$c" cold "$builder_a"
        if ((do_warm)); then build_one "$c" warm "$builder_a"; fi
    done
    # Builder B must not start until A is verified gone. If A cannot be verified,
    # stop here with the cleanup status.
    stage=remove_builder_A
    if remove_builder "$builder_a" phase-A; then
        drop_builder "$builder_a"
    else
        cleanup_note="builder $builder_a was not verified as removed; B was not started; see logs/cleanup.log"
        failure_stage=remove_builder_A
        echo "ERROR: $cleanup_note" >&2
        exit 3
    fi
fi
if ((do_clean)); then
    new_builder B
    builder_b=$NEW_BUILDER
    for c in "${comps[@]}"; do
        build_one "$c" clean "$builder_b"
    done
fi

# Compare installed files across the rows of each component. Every requested row
# must have a validated manifest; the comparison itself is a report.
stage=compare
for c in "${comps[@]}"; do
    for m in cold warm clean; do
        case $m in cold) ((do_cold)) || continue ;; warm) ((do_warm)) || continue ;; clean) ((do_clean)) || continue ;; esac
        [[ -s "$run_dir/checks/$c-$m/files.sha256" ]] || { failure_stage="compare:$c-$m"; die 1 "no validated file manifest for $c-$m"; }
    done
done
for c in "${comps[@]}"; do
    ref=
    for m in cold warm clean; do
        f="$run_dir/checks/$c-$m/files.sha256"
        [[ -s $f ]] || continue
        if [[ -z ${ref:-} ]]; then
            ref=$f
            ref_mode=$m
        elif cmp -s "$ref" "$f"; then
            echo "$c: installed files in $m are byte-identical to $ref_mode"
        else
            echo "$c: installed files in $m differ from $ref_mode; compare $ref and $f"
        fi
    done
done

require_inputs_unchanged "end of run"
stage="done"
success_message="All requested builds and checks passed."
