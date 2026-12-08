#!/usr/bin/env bash
# Runs ssm-document.yaml's script the way the SSM agent does: with /bin/sh,
# which is dash on the box (Ubuntu 24.04, per SSM), not bash. git is stubbed; passing
# means the script got through to `exec bash deploy/<action>.sh`.
# (shellcheck -s sh doesn't catch `set -o pipefail`: POSIX 2024 added it, but
# the box's dash doesn't have it. That broke the first deploy, 2026-12-08.)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
sha=0123456789abcdef0123456789abcdef01234567
sed -n '/^        - |$/,$p' "$here/ssm-document.yaml" | tail -n +2 \
  | sed -e 's/^          //' -e "s/{{ *sha *}}/$sha/g" -e 's/{{ *action *}}/deploy/g' -e 's/{{ *runId *}}/42/g' \
  > "$here/testdata/.document.sh"
trap 'rm -f "$here/testdata/.document.sh"' EXIT
out=$(docker run --rm -q -v "$here/testdata":/t:ro ubuntu:24.04 \
        sh -c 'PATH=/t:$PATH; sh /t/.document.sh' 2>&1) || true
want="reached $sha /home/ubuntu/hcc-deploy/runs/42"
[ "$out" = "$want" ] || { printf 'document script under sh:\n%s\nwant: %s\n' "$out" "$want" >&2; exit 1; }
echo "ok: the document's script runs under sh"
