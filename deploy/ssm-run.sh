#!/usr/bin/env bash
# Runs on the GitHub runner: sends one action of the buoy-hcc-console-deploy
# SSM document to the console box, waits, prints its output, and exits with
# its result.  Usage: deploy/ssm-run.sh ACTION SHA RUN_ID
set -euo pipefail
action=$1 sha=$2 run_id=$3
instance=i-05302e39b861f3275

id=$(aws ssm send-command --document-name buoy-hcc-console-deploy --instance-ids "$instance" \
  --parameters "action=$action,sha=$sha,runId=$run_id" \
  --comment "hcc-console $action ${sha:0:7} run $run_id" \
  --query Command.CommandId --output text)
echo "ssm command $id ($action)"

status=Pending
while :; do
  sleep 15
  status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
    --query Status --output text 2>/dev/null || echo Pending)
  case $status in Pending|InProgress|Delayed) continue ;; esac
  break
done
# SSM keeps the first 24,000 characters; the full logs stay in the run dir on the box.
aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text
echo "ssm $action: $status"
[ "$status" = Success ]
