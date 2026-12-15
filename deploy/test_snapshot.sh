#!/usr/bin/env bash
# Tests deploy/snapshot.sh against a fake `aws` that logs its calls.
# Run: deploy/test_snapshot.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

cat > "$tmp/aws" <<'FAKE'
#!/usr/bin/env bash
echo "$*" >> "$CALLS"
case "$1 $2" in
  "ec2 describe-volumes") printf '%s\n' "$FAKE_VOLS" ;;
  "ec2 create-snapshot") echo snap-new ;;
  "ec2 describe-snapshots") printf '%s\n' "$FAKE_SNAPS" ;;
  "ec2 delete-snapshot") ;;
  *) echo "fake aws: unexpected $*" >&2; exit 2 ;;
esac
FAKE
chmod +x "$tmp/aws"

run(){  # vols, snaps -> output and exit code; calls in $tmp/calls
  : > "$tmp/calls"
  PATH="$tmp:$PATH" CALLS="$tmp/calls" FAKE_VOLS=$1 FAKE_SNAPS=$2 GITHUB_OUTPUT="$tmp/out" \
    "$here/snapshot.sh" 0123456789abcdef0123456789abcdef01234567 42 2>&1 && echo "exit=0" || echo "exit=$?"
}
check(){  # name, got, want
  [ "$2" = "$3" ] || { printf '%s:\n%s\nwant:\n%s\n' "$1" "$2" "$3" >&2; exit 1; }
}
calls(){ grep -E "^ec2 $1" "$tmp/calls" || true; }

# Newest first, as the describe-snapshots query sorts them: keep 5, delete the rest.
out=$(run vol-1 "$(printf 'snap-7\tsnap-6\tsnap-5\tsnap-4\tsnap-3\tsnap-2\tsnap-1')")
check "exit" "$(tail -1 <<<"$out")" "exit=0"
check "snapshots the one volume, tagged" "$(calls create-snapshot | grep -o -e '--volume-id vol-1' -e 'Key=buoy-purpose,Value=hcc-console-predeploy' -e 'Key=sha,Value=0123456789abcdef0123456789abcdef01234567')" \
"--volume-id vol-1
Key=buoy-purpose,Value=hcc-console-predeploy
Key=sha,Value=0123456789abcdef0123456789abcdef01234567"
check "prunes only beyond the newest 5" "$(calls delete-snapshot)" \
"ec2 delete-snapshot --snapshot-id snap-2
ec2 delete-snapshot --snapshot-id snap-1"
check "lists only its own, completed" "$(calls describe-snapshots | grep -o -e 'Name=tag:buoy-purpose,Values=hcc-console-predeploy' -e 'Name=status,Values=completed')" \
"Name=tag:buoy-purpose,Values=hcc-console-predeploy
Name=status,Values=completed"
check "output" "$(cat "$tmp/out")" "snapshot=snap-new"

out=$(run vol-1 "$(printf 'snap-2\tsnap-1')")
check "few: exit" "$(tail -1 <<<"$out")" "exit=0"
check "few: deletes nothing" "$(calls delete-snapshot)" ""

out=$(run vol-1 "")
check "none yet: exit" "$(tail -1 <<<"$out")" "exit=0"

out=$(run "$(printf 'vol-1\tvol-2')" "")
check "two volumes: refuses" "$(tail -1 <<<"$out")" "exit=1"
check "two volumes: no snapshot" "$(calls create-snapshot)" ""

echo "snapshot.sh: all tests passed"
