#!/usr/bin/env bash
# What a deploy ships, for the person approving it: our packaging commits and
# disk91's upstream commits between the deployed commit and the one about to
# go out, plus what ci/bump_risk.py flags in upstream's files. deploy.yml runs
# it in a job before the production approval. Clean upstream bumps merge
# themselves (bump.yml), so this is where a person sees that code first.
#
# Upstream is compared both ways (old...new and, if the pin goes back or
# diverges, new...old), renames by both names. GitHub's compare lists at most
# 250 commits and 300 files: a capped list says so, and then no "nothing
# flagged" is printed. DEPLOYED comes from the deployed-console tag, which a
# rollback outside deploy.yml doesn't move.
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
  echo "No deployed commit on record (tag \`deployed-console\`), so this can't list what changes. Read packaging's history before approving."
  exit 0
fi
if [ "$deployed" = "$target" ]; then
  echo "Redeploys \`${target:0:7}\`, the commit already deployed. Nothing new."
  exit 0
fi

echo "Deployed \`${deployed:0:7}\` → \`${target:0:7}\`. A commit by github-actions[bot] is a bump that merged itself: no person has read it."
echo
if git -C "$root" merge-base --is-ancestor "$target" "$deployed"; then
  echo "> [!WARNING]"
  echo "> Goes **back**. Our commits that come off:"
  echo
  git -C "$root" log --format='%h %s (%an)' "$target..$deployed" | fence
else
  echo "#### Our commits on packaging"
  echo
  git -C "$root" log --format='%h %s (%an)' "$deployed..$target" | fence
fi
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
fwd=$(mktemp) rev=$(mktemp)
trap 'rm -f "$fwd" "$rev"' EXIT
gh api "repos/$repo/compare/$old...$new" > "$fwd"
# Behind or diverged: the forward compare lists only what comes in. What comes
# off is the reverse compare.
if [ "$(jq -r .behind_by "$fwd")" -gt 0 ]; then
  gh api "repos/$repo/compare/$new...$old" > "$rev"
else
  echo '{"commits":[],"files":[],"total_commits":0}' > "$rev"
fi
capped=$(jq -s 'any(.[]; (.files | length) >= 300 or (.commits | length) < .total_commits)' "$fwd" "$rev")

echo "#### Upstream \`$repo\` \`${old:0:7}\` → \`${new:0:7}\` ($(jq -r .status "$fwd"), [compare]($url))"
echo
if [ "$(jq -r .behind_by "$fwd")" -gt 0 ]; then
  echo "> [!WARNING]"
  echo "> The upstream pin goes back or diverges: $(jq -r .behind_by "$fwd") upstream commit(s) come off. Schema changes they made (JPA \`ddl-auto=update\`, migrations) do **not** come off with them."
  echo
fi
if [ "$capped" = true ]; then
  echo "> [!CAUTION]"
  echo "> GitHub's compare lists at most 300 files and 250 commits, and this one is capped: the files below are not all of them. Read the compare link before approving."
  echo
fi
# The verdict first, so nothing in upstream's text can push it out of view.
rc=0
risk=$(jq -s -j '[.[].files[] | .filename, (.previous_filename // empty)] | map(. + "\u0000") | add // ""' "$fwd" "$rev" \
  | "$root/ci/bump_risk.py") || rc=$?
case $rc in
  0) if [ -n "$risk" ]; then echo "$risk"
     elif [ "$capped" != true ]; then echo "Nothing in upstream's files that \`ci/bump_risk.py\` flags."; fi ;;
  1) echo "$risk" ;;
  *) echo "\`ci/bump_risk.py\` failed (exit $rc): read the compare link."; exit "$rc" ;;
esac
if [ "$(jq '.commits | length' "$fwd")" -gt 0 ]; then
  echo
  echo "Upstream commits that come in:"
  echo
  jq -r '.commits[] | "\(.sha[:7]) \(.commit.message | split("\n")[0])"' "$fwd" | fence
fi
if [ "$(jq '.commits | length' "$rev")" -gt 0 ]; then
  echo
  echo "Upstream commits that come off:"
  echo
  jq -r '.commits[] | "\(.sha[:7]) \(.commit.message | split("\n")[0])"' "$rev" | fence
fi
