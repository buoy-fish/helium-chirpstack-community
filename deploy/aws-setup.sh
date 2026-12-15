#!/usr/bin/env bash
# One-time AWS setup for the console deploy job (ADR-0024 §4). Tier 2: a person
# runs it in AWS CloudShell as an IAM admin (it creates IAM objects). Idempotent:
# re-run it after changing deploy/ssm-document.yaml.
#
#   curl -fsSLO https://raw.githubusercontent.com/buoy-fish/helium-chirpstack-community/<sha>/deploy/aws-setup.sh
#   curl -fsSLO https://raw.githubusercontent.com/buoy-fish/helium-chirpstack-community/<sha>/deploy/ssm-document.yaml
#   cat ssm-document.yaml aws-setup.sh    # read both first (no pager: paste lines one at a time)
#   bash aws-setup.sh
#
# Creates, if missing:
#   - the GitHub Actions OIDC identity provider;
#   - SSM document buoy-hcc-console-deploy, from ssm-document.yaml next to this file;
#   - role hcc-console-deploy, assumable only by this repo's `production`
#     environment, allowed only to send that document to the console box, read
#     the result, and read the document (the job checks it matches the repo);
#     and snapshot the box's one disk, deleting only the snapshots it made
#     (deploy/snapshot.sh). No other EC2 or IAM rights: it can't stop or start
#     the box, or touch any other volume or snapshot.
# Then prints the role ARN for the repo's production environment variable
# AWS_DEPLOY_ROLE_ARN.
set -euo pipefail
region=us-east-1
account=$(aws sts get-caller-identity --query Account --output text)
instance=i-05302e39b861f3275
doc=buoy-hcc-console-deploy
role=hcc-console-deploy
repo=buoy-fish/helium-chirpstack-community
here=$(cd "$(dirname "$0")" && pwd)
[ "$account" = 637423282281 ] || { echo "wrong account $account" >&2; exit 1; }

provider=arn:aws:iam::$account:oidc-provider/token.actions.githubusercontent.com
if ! aws iam get-open-id-connect-provider --open-id-connect-provider-arn "$provider" >/dev/null 2>&1; then
  aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
    --client-id-list sts.amazonaws.com >/dev/null
  echo "created OIDC provider"
fi

if aws ssm describe-document --region "$region" --name "$doc" >/dev/null 2>&1; then
  if v=$(aws ssm update-document --region "$region" --name "$doc" --document-format YAML \
           --content "file://$here/ssm-document.yaml" --document-version '$LATEST' \
           --query DocumentDescription.DocumentVersion --output text 2>&1); then
    aws ssm update-document-default-version --region "$region" --name "$doc" --document-version "$v" >/dev/null
    echo "updated $doc to version $v"
  elif grep -q DuplicateDocumentContent <<<"$v"; then
    echo "$doc unchanged"
  else
    echo "update-document failed: $v" >&2; exit 1
  fi
else
  aws ssm create-document --region "$region" --name "$doc" --document-type Command \
    --document-format YAML --content "file://$here/ssm-document.yaml" >/dev/null
  echo "created $doc"
fi

trust=$(cat <<JSON
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Principal":{"Federated":"$provider"},
 "Action":"sts:AssumeRoleWithWebIdentity",
 "Condition":{"StringEquals":{
   "token.actions.githubusercontent.com:aud":"sts.amazonaws.com",
   "token.actions.githubusercontent.com:sub":"repo:$repo:environment:production"}}}]}
JSON
)
policy=$(cat <<JSON
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":"ssm:SendCommand","Resource":[
   "arn:aws:ssm:$region:$account:document/$doc",
   "arn:aws:ec2:$region:$account:instance/$instance"]},
 {"Effect":"Allow","Action":"ssm:GetDocument","Resource":"arn:aws:ssm:$region:$account:document/$doc"},
 {"Effect":"Allow","Action":["ssm:GetCommandInvocation","ssm:ListCommandInvocations"],"Resource":"*"}]}
JSON
)
if aws iam get-role --role-name "$role" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$role" --policy-document "$trust"
  aws iam update-role --role-name "$role" --max-session-duration 7200
else
  aws iam create-role --role-name "$role" --assume-role-policy-document "$trust" --max-session-duration 7200 \
    --description "GitHub $repo production: run $doc on the console box (ADR-0024)" >/dev/null
  echo "created role $role"
fi
aws iam put-role-policy --role-name "$role" --policy-name send-deploy-document --policy-document "$policy"

# The box's one disk, looked up now: a new or second volume needs this re-run.
volume=$(aws ec2 describe-volumes --region "$region" --filters "Name=attachment.instance-id,Values=$instance" \
  --query 'Volumes[].VolumeId' --output text)
[ "$(wc -w <<<"$volume")" -eq 1 ] || { echo "expected one volume on $instance, found: $volume" >&2; exit 1; }
purpose=hcc-console-predeploy  # the tag deploy/snapshot.sh sets
snapshots=$(cat <<JSON
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["ec2:DescribeVolumes","ec2:DescribeSnapshots"],"Resource":"*"},
 {"Effect":"Allow","Action":"ec2:CreateSnapshot","Resource":"arn:aws:ec2:$region:$account:volume/$volume"},
 {"Effect":"Allow","Action":"ec2:CreateSnapshot","Resource":"arn:aws:ec2:$region::snapshot/*",
  "Condition":{"StringEquals":{"aws:RequestTag/buoy-purpose":"$purpose"}}},
 {"Effect":"Allow","Action":"ec2:CreateTags","Resource":"arn:aws:ec2:$region::snapshot/*",
  "Condition":{"StringEquals":{"ec2:CreateAction":"CreateSnapshot"}}},
 {"Effect":"Allow","Action":"ec2:DeleteSnapshot","Resource":"arn:aws:ec2:$region::snapshot/*",
  "Condition":{"StringEquals":{"aws:ResourceTag/buoy-purpose":"$purpose"}}}]}
JSON
)
aws iam put-role-policy --role-name "$role" --policy-name snapshot-box-disk --policy-document "$snapshots"
echo "snapshots: $volume"
echo "AWS_DEPLOY_ROLE_ARN=arn:aws:iam::$account:role/$role"
