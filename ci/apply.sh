#!/usr/bin/env bash
# Checks out upstream at UPSTREAM_REF into build/src and applies patches/*.patch
# in order, one commit per patch. Usage: ci/apply.sh [ref]  (default: the pin)
#
# Exit 3 = a patch no longer applies; any other failure (clone, unknown ref) = 1.
# When a patch stops applying, build/src is left mid-`git am` so you can fix it:
#   cd build/src && <resolve> && git add -A && git am --continue
#   (repeat per patch), then ci/refresh.sh to rewrite patches/ from build/src.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../UPSTREAM
. "$root/UPSTREAM"
ref=${1:-$UPSTREAM_REF}
src=$root/build/src

# Linux Docker leaves root-owned build output in build/src; remove it from a container then.
rm -rf "$src" 2>/dev/null || docker run --rm -v "$root/build":/b alpine rm -rf /b/src
# Full history, not --depth=1: `git am --3way` needs the blobs a patch was cut
# against, which a later upstream commit may have replaced.
git clone -q "https://github.com/$UPSTREAM_REPO" "$src"
git -C "$src" checkout -q --detach "$ref"

for p in "$root"/patches/*.patch; do
  if ! git -C "$src" -c user.name=buoy-ci -c user.email=ci@buoy.invalid \
       am -q --3way --committer-date-is-author-date "$p"; then
    echo "::error::$(basename "$p") no longer applies to $UPSTREAM_REPO@${ref:0:7}." >&2
    echo "build/src is mid-am: resolve there, 'git am --continue', then ci/refresh.sh." >&2
    git -C "$src" diff --name-only --diff-filter=U >&2 || true
    exit 3
  fi
done
echo "applied $(ls "$root"/patches/*.patch | wc -l | tr -d ' ') patches onto $UPSTREAM_REPO@${ref:0:7}"
