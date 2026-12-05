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

echo "== upstream guards: background jobs and ChirpStack delete paths"
docker run --rm -v "$root":/w:ro -e SRC=/w/build/src python:3.12-slim \
  python3 /w/ci/test_upstream_guards.py -v

echo "== backend: compile + unit tests (incl. Access shim)"
# JDK 21 = build.gradle's sourceCompatibility. The image runs on upstream's JRE.
docker run --rm -v "$src":/src -w /src -v hcc-gradle-cache:/root/.gradle \
  eclipse-temurin:21-jdk ./gradlew --no-daemon -q build

echo "== front: nuxt generate"
# npm install, not npm ci: upstream's lockfile has optional-dep drift npm ci rejects.
docker run --rm -v "$src/nuxt/console":/app -w /app -v hcc-npm-cache:/root/.npm \
  -e API_HOST=https://console.invalid -e CHIRPSTACK_HOST=https://console.invalid \
  node:22 sh -c 'npm install --no-audit --no-fund --loglevel=error &&
    { npm run generate >/tmp/generate.log 2>&1 || { tail -40 /tmp/generate.log; exit 1; }; }'
test -f "$src/nuxt/console/dist/200.html"

echo "== console image"
docker build -q -t hcc-console:ci "$src" >/dev/null
docker image inspect hcc-console:ci --format 'built {{.Id}}'
