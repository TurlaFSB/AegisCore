# Lab images

This directory builds the two images the experiments run on, from source, at pinned revisions:

| Image | Source | Pinned commit |
|---|---|---|
| `aegis-lab/open5gs` | [Open5GS](https://github.com/open5gs/open5gs) `v2.8.0` (annotated tag, object `f2808a2fe0accd438008ff0564fe9ff4bba3d6ae`) | `157f611a530e292e40ec50f9d23f0ef5d4fcd6a6` |
| `aegis-lab/ueransim` | [UERANSIM](https://github.com/aligungr/UERANSIM) `v3.3.0` (lightweight tag) | `6bf5a1a96aaef6ae8778b9d8b477ac6e2bbf8156` |

This stage builds and checks packaging only. It starts no core network function, creates no network, attaches no subscriber and contains no Guard, Sentinel or observer. We found no verified upstream runtime image for these revisions, which is why the images are built here.

## Files

| Path | Purpose |
|---|---|
| `versions.env` | Every pinned input: tags, tag object, commits, platform and base image. |
| `build/Dockerfile.open5gs` | Stages `source` (clone and verify), `build`, `runtime`. |
| `build/Dockerfile.ueransim` | The same stages, plus the binder wrapper and a one-socket probe. |
| `../scripts/build-lab.sh` | Builds, checks, records evidence and cleans up. |

## Prerequisites

- Ubuntu 24.04 on WSL 2 with Docker Desktop running, `docker buildx`, `git`, `jq`, `sha256sum`, `awk`, `grep`, `cmp` and `timeout`.
- A linux/amd64 Docker server. The script refuses any other platform.
- Internet access from Docker to Ubuntu package mirrors, GitHub and the Docker registry.
- A clean checkout at the revision you were asked to test. A dirty tree is refused unless `AEGIS_ALLOW_DIRTY=1`, and the run is then recorded as dirty.
- Roughly 7.4 GiB of memory visible to WSL (the target host). Do not raise the WSL limit for this task. The script builds with two compile jobs and samples memory every five seconds so pressure is measured, not assumed.

## Commands

All commands run from the repository root.

```bash
bash scripts/build-lab.sh --help
bash scripts/build-lab.sh --resolve-bases
bash scripts/build-lab.sh --self-test-pin-mismatch --bases-file runs/<attempt>/bases.env
bash scripts/build-lab.sh --bases-file runs/<attempt>/bases.env --series <label>
```

| Option | Meaning |
|---|---|
| `--resolve-bases` | Resolve `ubuntu:24.04` to the digest of its linux/amd64 manifest, pull and verify it, print the lines for `versions.env` and write `runs/<attempt>/bases.env`. |
| `--self-test-pin-mismatch` | Run only the verification stage. For each component, a control with the correct pin must pass, and a run with only the expected commit replaced must fail with status 42 and a commit-mismatch message whose actual value is the pinned commit. A network or unrelated failure fails the test. |
| `--mode all` (default) | Cold and warm on builder A, then clean on a new builder B. |
| `--mode cold` / `warm` / `clean` | `cold`: builder A, cache disabled. `warm`: a cold build and then a warm one on the same builder, with the cache enabled. `clean`: builder B, cache disabled. |
| `--component` | `all` (default), `open5gs` or `ueransim`. Components are built one at a time. |
| `--jobs N` | Compile jobs, 1 to 16, default 2. Do not raise it until the memory samples show room. |
| `--series ID` | Groups several attempts. Each attempt still has its own ID. |
| `--bases-file PATH` | Supplies the base digest while `versions.env` says `UNRESOLVED`. |
| `--expect-sha SHA` | Refuses to run unless `HEAD` is exactly that commit. |

### Base image digest

`versions.env` holds `BASE_IMAGE_REF=UNRESOLVED` because the environment that prepared this change could not reach a registry, and a digest must not be invented. Until a digest is committed, the build refuses to start (exit 6) unless `--bases-file` is given. The file is parsed as plain `KEY=VALUE` data, only `BASE_IMAGE_NAME` and `BASE_IMAGE_REF` are accepted from it, and its SHA-256 is recorded in `build.json`. After the first accepted run, the resolved value goes into `versions.env` in a separate commit.

## What the script does

1. Checks the tree, the revision, the unchanged SHA-256 of `scripts/preflight.sh` and the Docker server platform.
2. Creates builder A (new, `docker-container` driver). For each component it builds with the cache disabled (cold), then with the cache enabled and identical inputs (warm). It then removes builder A and its state.
3. Creates builder B, with no state from A, and builds each component with the cache disabled (clean). It removes B afterwards.
4. After each build, runs the packaged checks below against the loaded image.

Each build verifies the source before compiling: the clone must have the pinned tag object (where one is pinned), a peeled commit equal to the expected commit, a `HEAD` equal to that commit and no working-tree changes. A mismatch stops the build with status 42 inside Docker and status 4 from the script.

Images are tagged `aegis-lab/<component>:<mode>-<id>`. Labels contain inputs only, never a run ID or a timestamp.

### Checks per image

- Labels: revision, version and base reference.
- `build-info.txt` inside the image: commit and tag object, plus the toolchain versions.
- **Open5GS:** `open5gs-{nrfd,scpd,amfd,smfd,upfd,ausfd,udmd,udrd,pcfd} -v` must exit 0 with stdout exactly `Open5GS v2.8.0` followed by two newlines and empty stderr.
- **UERANSIM:** `nr-gnb`, `nr-ue` and `nr-cli` with `--version` must exit 1 (the upstream behaviour) with stdout exactly `v3.3.0` and a newline, and empty stderr. An unrelated exit 1 fails because the bytes must match.
- Linkage: `ldd` over every executable must show no unresolved library.
- Binder: a probe that binds a wildcard IPv4 UDP socket prints `0.0.0.0` unwrapped and `127.0.0.1` through `nr-binder`, with exit 0 and empty stderr, also from another working directory. A missing library must make the wrapper exit 66. As a control, the unmodified upstream script run from another directory is shown to exit 0, print `0.0.0.0` and only warn on stderr, which is the silent failure the wrapper prevents.
- A SHA-256 listing of every installed file, compared across modes.

The binder checks test packaging only. They do not test UE traffic.

## Reading the results

- **Exit status.** 0 passed. 1 a build or a check failed. 2 a precondition failed. 3 the work passed but cleanup did not. 4 the source did not match the pin. 5 the wrong-pin self-test failed. 6 the base digest is unresolved or could not be verified. `build.json` records the status and the stage that failed.
- **Image IDs.** Cold, warm and clean images normally have different IDs, because the image configuration and layer metadata differ. A different ID does not mean different binaries, and an equal ID is not a reproducibility claim.
- **File listings.** The script reports whether the installed files are byte-identical across modes. Treat this as evidence for these runs only. A warm run reuses the cold run's layers, so it cannot show reproducibility by itself. Only the clean run, from a new builder, is an independent build.
- **Step counts.** `cached_steps` and `executed_steps` count BuildKit step lines in the log, including internal steps. A warm build that shows few cached steps is a finding to report, not to fix by editing the log.
- **Memory.** Each row has the minimum available memory, the largest swap use since the first sample and the largest BuildKit container reading. A run too short to take a sample shows `unavailable`.

## Evidence

`runs/<attempt>/` is gitignored and holds `build.json`, `logs/` (one plain-progress log per build), `checks/<component>-<mode>/` (stdout, stderr, status and expected bytes per check), `memory/` and `rows.ndjson`. Do not publish raw logs without reading them first. They contain your WSL kernel string, Docker version and builder names, but the script records no credentials.

## Troubleshooting

| Symptom | Likely cause and action |
|---|---|
| Exit 2 with "uncommitted changes" | Commit or stash, or set `AEGIS_ALLOW_DIRTY=1` for a recorded dirty run. |
| Exit 2 with "docker buildx is not available" | Update Docker Desktop. |
| Exit 6, `UNRESOLVED` | Run `--resolve-bases`, then pass `--bases-file`. |
| Exit 6 during `--resolve-bases` | No registry access or Docker Hub rate limit. Read `runs/<attempt>/logs/resolve-pull.log`. |
| Exit 4 | The upstream tag no longer points where `versions.env` says, or the file was edited. Do not change the pin to make it pass. Report the expected and actual values from the log. |
| Exit 1 with a compile error and `Killed` | The build ran out of memory. Keep `--jobs 2` or lower and report the memory samples. Do not raise the WSL limit without a measurement. |
| Exit 5 | The self-test failed for another reason, usually the network. Read the `selftest-*` logs. |
| Exit 3 | A builder or its state volume was not removed. Remove it with `docker buildx rm --force <name>`. The name is in `build.json` and `logs/cleanup.log`. |

## Reproducibility limits

- The base image is pinned by digest once resolved, but `apt-get` installs the current Ubuntu 24.04 archive versions, which are not pinned. The installed versions are recorded in `/opt/aegis-lab/packages.txt` and `build-info.txt` and in the check output. A later build can differ.
- The pinned Open5GS tag declares four meson wraps. With `libtins-dev` installed, a native build on Ubuntu 24.04 fetched two of them from GitHub while configuring: `freeDiameter` (tag `r1.5.0`) and `prometheus-client-c` (the branch `open5gs`, so its commit can move). `libtins` and `usrsctp` were not fetched in that build. The commits actually used are recorded as `subproject.*` in `build-info.txt`. They are not enforced here. Compare them across attempts, and pin them in a later change if they move.
- The BuildKit container image for the `docker-container` driver is pulled by Docker, not pinned here. Its reference and ID are recorded in `build.json`.
- The Docker image store (classic or containerd) changes how image IDs are reported. Both the inspected ID and the BuildKit-reported ID are recorded.
- Timing and memory depend on the laptop's state at the time. Close heavy programs before a timed run, and report any that were open.
- Evidence from the build-time commands in these Dockerfiles was checked natively on Ubuntu 24.04 outside Docker. The Docker builds themselves, the cache behaviour and the memory behaviour are measured only on the laptop.
