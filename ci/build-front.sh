#!/usr/bin/env bash
# Builds the Nuxt front from the patched tree (build/src, after ci/apply.sh)
# with the build values in ENV_FILE, checks that the built index.html carries
# exactly those values, and packs dist/ as OUT.
#
# Usage: ci/build-front.sh [ENV_FILE] [OUT]
#   ENV_FILE defaults to ci/front.ci.env (placeholder hosts, for CI).
#   OUT defaults to build/front.tgz.
#
# The front bakes its config in at build time (hostnames, default tenant, map
# key), so CI can't ship one for the box. On the box, build it ahead of the
# window from the same packaging commit as the image, with the env file
# `ci/box_config_diff.py --write-front-env` wrote from the front running now.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
src=$root/build/src
env=${1:-$root/ci/front.ci.env}
out=${2:-$root/build/front.tgz}
app=$src/nuxt/console
test -f "$env" || { echo "no env file $env" >&2; exit 1; }

docker run --rm --env-file "$env" -v "$app":/app -w /app -v hcc-npm-cache:/root/.npm \
  node:22 sh -c 'npm install --no-audit --no-fund --loglevel=error &&
    { npm run generate >/tmp/generate.log 2>&1 || { tail -40 /tmp/generate.log; exit 1; }; }'
test -f "$app/dist/200.html"

python3 "$root/ci/box_config_diff.py" --front-only "$app/dist/index.html" --expect "$env"
tar -czf "$out" -C "$app/dist" .
echo "front: $out"
