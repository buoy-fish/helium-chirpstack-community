#!/usr/bin/env bash
# Runs on the GitHub runner, before the deploy: snapshots the console box's
# disk (EBS), off the box.  Usage: deploy/snapshot.sh SHA RUN_ID
#
# The snapshot is the disk as of the create call; AWS copies it in the
# background, so the deploy needn't wait. Crash-consistent: Postgres recovers
# from it as from a power cut, and it also holds the box's last pg_dumps
# (deploy.sh keeps 3 runs). Restoring means a new volume from it: a person's
# call, never automatic.
#
# Keeps the newest KEEP completed snapshots it made (tag buoy-purpose) and
# deletes older ones; the deploy role can delete no other snapshot.
set -euo pipefail
sha=${1:?usage: snapshot.sh SHA RUN_ID}
run=${2:?usage: snapshot.sh SHA RUN_ID}
instance=i-05302e39b861f3275  # as in ssm-run.sh
purpose=hcc-console-predeploy
keep=${KEEP:-5}

vols=$(aws ec2 describe-volumes --filters "Name=attachment.instance-id,Values=$instance" \
  --query 'Volumes[].VolumeId' --output text)
# One disk holds Postgres, configs and dumps. More means the box changed:
# decide what to snapshot first.
[ "$(wc -w <<<"$vols")" -eq 1 ] || { echo "::error::expected one volume on $instance, found: ${vols:-none}"; exit 1; }

snap=$(aws ec2 create-snapshot --volume-id "$vols" \
  --description "hcc-console before deploying ${sha:0:7} (run $run)" \
  --tag-specifications "ResourceType=snapshot,Tags=[{Key=buoy-purpose,Value=$purpose},{Key=sha,Value=$sha},{Key=run,Value=$run}]" \
  --query SnapshotId --output text)
echo "snapshot $snap of $vols"
echo "snapshot=$snap" >> "$GITHUB_OUTPUT"

# The one just made is still pending, so it isn't counted or touched here.
old=$(aws ec2 describe-snapshots --owner-ids self \
  --filters "Name=tag:buoy-purpose,Values=$purpose" Name=status,Values=completed \
  --query 'reverse(sort_by(Snapshots, &StartTime))[].SnapshotId' --output text)
for s in $(tr '\t' '\n' <<<"$old" | tail -n +$(( keep + 1 ))); do
  aws ec2 delete-snapshot --snapshot-id "$s"
  echo "deleted $s (keeping the newest $keep)"
done
