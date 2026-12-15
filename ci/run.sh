#!/usr/bin/env bash
# The whole check, the same on a laptop and in CI (Docker needed):
# apply the patches to the pinned upstream, check the box config, build and
# test the console backend, build the Nuxt front, build the console image.
# Usage: ci/run.sh [ref]   (default: the pin in UPSTREAM)
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
src=$root/build/src

"$root/ci/apply.sh" "$@"

echo "== box config"
# python:3.12 for tomllib (macOS's stock python3 is 3.9).
docker run --rm -v "$root":/w:ro -e SRC=/w/build/src python:3.12-slim \
  python3 /w/ci/test_box_config.py -v
docker run --rm -v "$root":/w:ro python:3.12-slim python3 /w/ci/test_box_config_diff.py

echo "== deploy scripts (ADR-0024): decisions + shellcheck"
# python:3.8 = the oldest the box may have; box.py must stay stdlib-only.
docker run --rm -v "$root":/w:ro python:3.8-slim python3 /w/deploy/test_box.py
docker run --rm -v "$root":/w:ro -w /w koalaman/shellcheck:stable -x -S warning deploy/*.sh
"$root/deploy/test_ssm_document.sh"
"$root/deploy/test_snapshot.sh"

echo "== bump risk: which upstream changes keep a bump from merging itself"
docker run --rm -v "$root":/w:ro python:3.12-slim python3 /w/ci/test_bump_risk.py

echo "== upstream guards: background jobs and ChirpStack delete paths"
docker run --rm -v "$root":/w:ro -e SRC=/w/build/src python:3.12-slim \
  python3 /w/ci/test_upstream_guards.py -v

echo "== backend: compile + unit tests (incl. Access shim)"
# JDK 21 = build.gradle's sourceCompatibility. The image runs on upstream's JRE.
docker run --rm -v "$src":/src -w /src -v hcc-gradle-cache:/root/.gradle \
  eclipse-temurin:21-jdk ./gradlew --no-daemon -q build

echo "== front: nuxt generate"
"$root/ci/build-front.sh"

echo "== console image"
# shellcheck source=../UPSTREAM
. "$root/UPSTREAM"
# The upstream commit actually built (ci/run.sh <ref> overrides the pin).
upstream=$(git -C "$src" rev-parse "HEAD~$(find "$root/patches" -name '*.patch' | wc -l | tr -d ' ')")
docker build -q -t hcc-console:ci \
  --label org.opencontainers.image.source=https://github.com/buoy-fish/helium-chirpstack-community \
  --label org.opencontainers.image.revision="$(git -C "$root" rev-parse HEAD)" \
  --label fish.buoy.upstream="$UPSTREAM_REPO@$upstream" \
  --label org.opencontainers.image.description="disk91 helium-chirpstack-community console, plus buoy-fish patches/" \
  --label org.opencontainers.image.title=hcc-console \
  --label org.opencontainers.image.version= \
  "$src" >/dev/null
docker image inspect hcc-console:ci --format 'built {{.Id}}'
