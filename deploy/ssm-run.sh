#!/usr/bin/env bash
# Runs on the GitHub runner: sends one action of the buoy-hcc-console-deploy
# SSM document to the console box, waits at most MAX_WAIT seconds, prints its
# output, and exits with its result.  Usage: deploy/ssm-run.sh ACTION SHA RUN_ID MAX_WAIT
# The command keeps running on the box if this runner stops: watch.sh rolls
# back by itself, so a cancelled job can't skip that.
set -euo pipefail
action=$1 sha=$2 run_id=$3 max_wait=$4
instance=i-05302e39b861f3275

id=$(aws ssm send-command --document-name buoy-hcc-console-deploy --instance-ids "$instance" \
  --parameters "action=$action,sha=$sha,runId=$run_id" \
  --comment "hcc-console $action ${sha:0:7} run $run_id" \
  --query Command.CommandId --output text)
echo "ssm command $id ($action)"

deadline=$(( $(date +%s) + max_wait ))
while :; do
  sleep 15
  if out=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
             --query Status --output text 2>&1); then
    case $out in Pending|InProgress|Delayed) ;; *) status=$out; break ;; esac
  elif ! grep -q InvocationDoesNotExist <<<"$out"; then
    echo "::error::can't read the SSM command's status: $out"   # creds, permissions: fail, don't spin
    exit 1
  fi  # InvocationDoesNotExist: SSM hasn't registered it yet
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "::error::$action still running after ${max_wait}s; it continues on the box (ssm command $id)"
    exit 1
  fi
done
# SSM keeps the first 24,000 characters; the full logs stay in the run dir on the box.
aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text
echo "ssm $action: $status"
[ "$status" = Success ]
