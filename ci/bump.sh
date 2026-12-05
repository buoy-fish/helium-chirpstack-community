#!/usr/bin/env bash
# Moves the pin to upstream's current HEAD (or the ref given) and re-cuts the
# patches against it. Leaves the working tree changed for a commit/PR.
# Exit 0 = patches apply (patches/ refreshed); 2 = already current;
# 3 = a patch no longer applies (UPSTREAM moved, patches/ untouched, build/src mid-am).
# Usage: ci/bump.sh [ref]
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../UPSTREAM
. "$root/UPSTREAM"
old=$UPSTREAM_REF
new=${1:-$(git ls-remote "https://github.com/$UPSTREAM_REPO" HEAD | cut -f1)}

if ! [[ $new =~ ^[0-9a-f]{40}$ ]]; then
  echo "not a full commit SHA: $new" >&2
  exit 1
fi
if [ "$new" = "$old" ]; then
  echo "already at $UPSTREAM_REPO@${old:0:7}"
  exit 2
fi
sed -i.bak "s/^UPSTREAM_REF=.*/UPSTREAM_REF=$new/" "$root/UPSTREAM" && rm "$root/UPSTREAM.bak"

if "$root/ci/apply.sh" "$new"; then
  "$root/ci/refresh.sh" "$new" >/dev/null
  echo "pin ${old:0:7} -> ${new:0:7}; patches re-cut"
else
  exit 3
fi
