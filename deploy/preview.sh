#!/usr/bin/env bash
# What a deploy ships, for the person approving it: our packaging commits and
# disk91's upstream commits between the deployed commit and the one about to
# go out, plus what ci/bump_risk.py flags in upstream's files. deploy.yml runs
# it in a job before the production approval. Clean upstream bumps merge
# themselves (bump.yml), so this is where a person sees that code first.
#
# Ceilings: GitHub's compare API lists at most 250 commits and 300 files (the
# compare link has the rest); DEPLOYED comes from the deployed-console tag,
# which a rollback outside deploy.yml doesn't move.
#
# Usage: deploy/preview.sh DEPLOYED TARGET   (DEPLOYED empty = not on record)
# Needs git history for both commits, gh (GH_TOKEN) and jq.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
deployed=$1 target=$2
upstream() { git -C "$root" show "$1:UPSTREAM" 2>/dev/null | sed -n "s/^$2=//p"; }
# Commit subjects and author names are not ours to trust (a compromised
# upstream writes them): show them as plain text, in a fence they can't close.
fence() { echo '```text'; tr -d '`'; echo '```'; }

echo "### What this deploy ships"
echo
if [ -z "$deployed" ]; then
  echo "No deployed commit on record, so this can't list what changes. Read packaging's history before approving."
  exit 0
fi
if [ "$deployed" = "$target" ]; then
  echo "Redeploys \`${target:0:7}\`, the commit already deployed. Nothing new."
  exit 0
fi
if git -C "$root" merge-base --is-ancestor "$target" "$deployed"; then
  echo "> [!WARNING]"
  echo "> Goes **back** from \`${deployed:0:7}\` to \`${target:0:7}\`. These come off:"
  echo
  git -C "$root" log --format='%h %s (%an)' "$target..$deployed" | fence
  exit 0
fi

echo "Deployed \`${deployed:0:7}\` → \`${target:0:7}\`. A commit by github-actions[bot] is a bump that merged itself: no person has read it."
echo
echo "#### Our commits on packaging"
echo
git -C "$root" log --format='%h %s (%an)' "$deployed..$target" | fence
echo

repo=$(upstream "$target" UPSTREAM_REPO)
old=$(upstream "$deployed" UPSTREAM_REF) new=$(upstream "$target" UPSTREAM_REF)
if [ -z "$old" ] || [ -z "$new" ]; then
  echo "#### Upstream: can't tell (no UPSTREAM pin at one of the commits)"
  exit 0
fi
if [ "$old" = "$new" ]; then
  echo "#### Upstream: unchanged (\`$repo@${new:0:7}\`)"
  exit 0
fi

url="https://github.com/$repo/compare/$old...$new"
cmp=$(mktemp)
trap 'rm -f "$cmp"' EXIT
gh api "repos/$repo/compare/$old...$new" > "$cmp"
echo "#### Upstream \`$repo\` \`${old:0:7}\` → \`${new:0:7}\` ([compare]($url))"
echo
# The verdict first, so nothing in upstream's text can push it out of view.
rc=0
risk=$(jq -j '.files[].filename + "\u0000"' "$cmp" | "$root/ci/bump_risk.py") || rc=$?
case $rc in
  0) if [ -n "$risk" ]; then echo "$risk"; else echo "Nothing in upstream's files that \`ci/bump_risk.py\` flags."; fi ;;
  1) echo "$risk" ;;
  *) echo "\`ci/bump_risk.py\` failed (exit $rc): read the compare link."; exit "$rc" ;;
esac
echo
jq -r '.commits[] | "\(.sha[:7]) \(.commit.message | split("\n")[0])"' "$cmp" | fence
