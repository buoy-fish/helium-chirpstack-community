#!/usr/bin/env bash
# Runs ssm-document.yaml's script the way the SSM agent does: with /bin/sh,
# which is dash on the box (Ubuntu 24.04, per SSM), not bash. git is stubbed.
# (shellcheck -s sh doesn't catch `set -o pipefail`: POSIX 2024 added it, but
# the box's dash doesn't have it. That broke the first deploy, 2026-12-08.)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The block under `runCommand: - |`, up to the first line indented less.
awk '/^        - \|$/ {on=1; next} on && /^ {0,9}[^ ]/ {exit} on {sub(/^          /, ""); print}' \
  "$here/ssm-document.yaml" > "$tmp/script"
[ -s "$tmp/script" ] || { echo "no runCommand script found in ssm-document.yaml" >&2; exit 1; }

run(){  # sha -> the script's output and exit code, under sh
  sed -e "s/{{ *sha *}}/$1/g" -e 's/{{ *action *}}/deploy/g' -e 's/{{ *runId *}}/42/g' \
    "$tmp/script" > "$tmp/document.sh"
  docker run --rm -q -v "$here/testdata":/t:ro -v "$tmp":/d:ro ubuntu:24.04 \
    sh -c 'PATH=/t:$PATH; sh /d/document.sh; echo "exit=$?"' 2>&1
}
check(){  # name, got, want
  [ "$2" = "$3" ] || { printf '%s: document script under sh:\n%s\nwant:\n%s\n' "$1" "$2" "$3" >&2; exit 1; }
}

good=0123456789abcdef0123456789abcdef01234567
check "on packaging" "$(run $good)" "reached $good /home/ubuntu/hcc-deploy/runs/42
exit=0"
bad=ffffffffffffffffffffffffffffffffffffffff
check "not on packaging" "$(run $bad)" "$bad is not on packaging
exit=1"
echo "ok: the document's script runs under sh, and refuses a commit not on packaging"
