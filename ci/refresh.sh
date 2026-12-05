#!/usr/bin/env bash
# Rewrites patches/ from the commits in build/src on top of the ref it was
# applied to (ci/apply.sh), so line offsets and context match that upstream.
# Usage: ci/refresh.sh [ref]  (default: the pin in UPSTREAM)
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../UPSTREAM
. "$root/UPSTREAM"
ref=${1:-$UPSTREAM_REF}
src=$root/build/src

if [ -d "$src/.git/rebase-apply" ]; then
  echo "build/src is still mid-am; finish it first (git am --continue)." >&2
  exit 1
fi
rm -f "$root"/patches/*.patch
git -C "$src" format-patch -q --zero-commit --no-signature --no-stat \
  -o "$root/patches" "$ref..HEAD"
ls "$root/patches"
