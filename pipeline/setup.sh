#!/usr/bin/env bash
# Stage F04: create or update the release pipeline (CloudFormation stack BPADemo-Pipeline, pipeline/template.yaml).
# Creates (tagged Project=BPADemo-Pipeline, Stage=F04):
#   S3          bpademo-pipeline-<account>-<region>   (pipeline artifacts, 30 days)
#   IAM roles   BPADemo-Pipeline-CheckRole   (pull request checks: read-only, no data reads)
#               BPADemo-Pipeline-StagingRole (staging deploys: denied everything of production's)
#               BPADemo-Pipeline-ProdRole    (production deploys, after approval; cannot change the pipeline)
#               BPADemo-Pipeline-Role        (CodePipeline)
#   CodeBuild   BPADemo-Check (GitHub webhook on pull requests to main), BPADemo-Deploy-stg, BPADemo-Deploy-prod
#   Pipeline    BPADemo-Release: merge to main -> Staging -> Approve (email to BPADemo-Alerts) -> Production
#   Logs        /aws/codebuild/BPADemo-* (14 days)
#   Parameters  /BPADemo/pipeline/deployed_commit and /BPADemo-stg/pipeline/deployed_commit (only if missing):
#               what each environment runs today, so the first release deploys only what changed since
# The pipeline starts once by itself when it is created; this script stops that run (nothing to release yet).
# Cost: CodePipeline V2 $0.002 per action minute; CodeBuild about $0.01 per build minute; S3 pennies.
# Usage: ./pipeline/setup.sh [--dry-run] [PROD_RUNS_COMMIT] [STAGING_RUNS_COMMIT]
#        defaults: a2a63ef (the production baseline) and the newest commit on main
# Teardown: aws cloudformation delete-stack --stack-name BPADemo-Pipeline (empty the artifact bucket first)
set -euo pipefail
cd "$(dirname "$0")/.."
DRY=0; ARGS=()
for x in "$@"; do case "$x" in --dry-run) DRY=1;; *) ARGS+=("$x");; esac; done
[ "${BPADEMO_ENV:-prod}" = prod ] || { echo "STOPPED: there is one pipeline; run without BPADEMO_ENV" >&2; exit 1; }
export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
STACK=BPADemo-Pipeline
say() { printf '\n== %s\n' "$*"; }
ACCT=$(aws sts get-caller-identity --query Account --output text)
[ -f config/local.env ] && source config/local.env
[ "${BPADEMO_ACCOUNT:-}" = "$ACCT" ] || { echo "STOPPED: account ${ACCT} is not BPADEMO_ACCOUNT (${BPADEMO_ACCOUNT:-unset})" >&2; exit 1; }
echo "Account ${ACCT}, region ${AWS_REGION}, stage F04$([ $DRY = 1 ] && echo ' (dry run)')"

say "1. Inputs"
CONN=$(aws codeconnections list-connections --query "Connections[?ConnectionName=='BPADemo-GitHub' && ConnectionStatus=='AVAILABLE'].ConnectionArn | [0]" --output text)
[ -n "$CONN" ] && [ "$CONN" != None ] || { echo "STOPPED: connection BPADemo-GitHub is not AVAILABLE (stage F01)"; exit 1; }
TOPIC="arn:aws:sns:${AWS_REGION}:${ACCT}:BPADemo-Alerts"
aws sns get-topic-attributes --topic-arn "$TOPIC" >/dev/null || { echo "STOPPED: topic BPADemo-Alerts is missing (stage 07)"; exit 1; }
prod_param() { aws ssm get-parameter --name "/BPADemo/$1" --query Parameter.Value --output text 2>/dev/null; }
ALERT_EMAIL="${ALERT_EMAIL:-$(aws sns list-subscriptions-by-topic --topic-arn "$TOPIC" --query "Subscriptions[?Protocol=='email'].Endpoint | [0]" --output text)}"
UI_USER="${UI_USER:-$(prod_param ui/user)}"
UI_EMAIL="${UI_EMAIL:-$(aws cognito-idp admin-get-user --user-pool-id "$(prod_param identity/user_pool_id)" --username "$UI_USER" --query "UserAttributes[?Name=='email'].Value | [0]" --output text)}"
for v in ALERT_EMAIL UI_USER UI_EMAIL; do [ -n "${!v}" ] && [ "${!v}" != None ] || { echo "STOPPED: ${v} unknown"; exit 1; }; done
PROD_RUNS="${ARGS[0]:-a2a63ef}"
git fetch --quiet origin main 2>/dev/null || true
STG_RUNS="${ARGS[1]:-$(git rev-parse origin/main)}"
PROD_RUNS=$(git rev-parse "${PROD_RUNS}^{commit}"); STG_RUNS=$(git rev-parse "${STG_RUNS}^{commit}")
echo "  connection   ${CONN##*/}"
echo "  approvals    emailed through BPADemo-Alerts (${ALERT_EMAIL%%@*}@...)"
echo "  staging      alarm email and UI user as production's (${UI_USER})"
echo "  production runs ${PROD_RUNS:0:7}; staging runs ${STG_RUNS:0:7} (used only if not recorded yet)"

say "2. Offline checks of the template and the plan"
python3 pipeline/test_pipeline.py | tail -1
aws cloudformation validate-template --template-body file://pipeline/template.yaml >/dev/null && echo "  template valid"

if [ "$DRY" = 1 ]; then
  say "3. [dry-run] stack ${STACK}: these resources, then the deployed-commit parameters, then stop the first run"
  python3 -c "
import yaml,sys
class L(yaml.SafeLoader): pass
for t in ('!Sub','!Ref','!GetAtt'): L.add_constructor(t, lambda l,n: None)
r=yaml.load(open('pipeline/template.yaml'),Loader=L)['Resources']
for k,v in r.items(): print(f'  [dry-run] {v[\"Type\"]:<32} {(v.get(\"Properties\") or {}).get(\"Name\") or (v.get(\"Properties\") or {}).get(\"RoleName\") or (v.get(\"Properties\") or {}).get(\"LogGroupName\") or k}')"
  exists=$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo none)
  echo "  stack now: ${exists}"
  exit 0
fi

say "3. Stack ${STACK}"
aws cloudformation deploy --stack-name "$STACK" --template-file pipeline/template.yaml --capabilities CAPABILITY_NAMED_IAM \
  --no-fail-on-empty-changeset --tags Project=BPADemo-Pipeline Stage=F04 \
  --parameter-overrides ConnectionArn="$CONN" AlertTopicArn="$TOPIC" StagingAlertEmail="$ALERT_EMAIL" \
    StagingUiUser="$UI_USER" StagingUiEmail="$UI_EMAIL"
aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].Outputs' --output table

say "4. What each environment runs today"
for p in "/BPADemo/pipeline/deployed_commit=$PROD_RUNS" "/BPADemo-stg/pipeline/deployed_commit=$STG_RUNS"; do
  n=${p%%=*}; v=${p#*=}
  if cur=$(aws ssm get-parameter --name "$n" --query Parameter.Value --output text 2>/dev/null); then echo "  OK    ${n} = ${cur:0:7} (kept)"
  else aws ssm put-parameter --name "$n" --value "$v" --type String --tags Key=Project,Value=BPADemo-Pipeline Key=Stage,Value=F04 >/dev/null
       echo "  NEW   ${n} = ${v:0:7}"; fi
done

say "5. The first run"
sleep 10
for id in $(aws codepipeline list-pipeline-executions --pipeline-name BPADemo-Release --query "pipelineExecutionSummaries[?status=='InProgress'].pipelineExecutionId" --output text); do
  if [ "$(aws codepipeline list-pipeline-executions --pipeline-name BPADemo-Release --query 'length(pipelineExecutionSummaries)' --output text)" = 1 ]; then
    aws codepipeline stop-pipeline-execution --pipeline-name BPADemo-Release --pipeline-execution-id "$id" --abandon \
      --reason "created by pipeline/setup.sh: nothing to release yet" >/dev/null && echo "  stopped the automatic first run ${id}"
  fi
done
echo "  the next merge to main starts a release"
say "Done. Pull request checks report to GitHub as 'BPADemo check'; make it a required check on main."
