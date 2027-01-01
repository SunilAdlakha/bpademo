#!/usr/bin/env bash
# Read-only. Lists every BPADemo resource in this account and region: by tag (Project=BPADemo)
# and by name prefix, so anything created without the tag still shows.
# Usage: ./list_resources.sh
STAGE=00; source "$(dirname "$0")/lib/common.sh" "$@"
set +e   # keep listing even if one service call fails
require_context
show() { sed '/^$/d;/^None$/d' | tr '\t' '\n' | sed '/^$/d;s/^/  '"$1"': /'; }

log "Tagged Project=${TAG_PROJECT} (regional, plus CloudFront and IAM where tagged)"
aws resourcegroupstaggingapi get-resources --tag-filters "Key=Project,Values=${TAG_PROJECT}" \
  --query 'ResourceTagMappingList[].[ResourceARN, Tags[?Key==`Stage`].Value | [0]]' --output text \
  | awk '{printf "  stage %s  %s\n", $2, $1}'

log "Named ${PREFIX} / ${PREFIX_LC}"
aws s3api list-buckets --query "Buckets[?starts_with(Name,'${PREFIX_LC}')].Name" --output text | show "s3 bucket"
aws glue get-databases --query "DatabaseList[?starts_with(Name,'${PREFIX_LC}')].Name" --output text | show "glue database"
aws athena list-work-groups --query "WorkGroups[?starts_with(Name,'${PREFIX}')].Name" --output text | show "athena workgroup"
aws s3vectors list-vector-buckets --query "vectorBuckets[?starts_with(vectorBucketName,'${PREFIX_LC}')].vectorBucketName" --output text 2>/dev/null | show "s3 vector bucket"
aws bedrock-agent list-knowledge-bases --query "knowledgeBaseSummaries[?starts_with(name,'${PREFIX}')].name" --output text | show "knowledge base"
aws bedrock list-guardrails --query "guardrails[?starts_with(name,'${PREFIX}')].name" --output text | show "guardrail"
aws lambda list-functions --query "Functions[?starts_with(FunctionName,'${PREFIX}')].FunctionName" --output text | show "lambda"
aws cognito-idp list-user-pools --max-results 60 --query "UserPools[?starts_with(Name,'${PREFIX}')].Name" --output text | show "cognito user pool"
aws bedrock-agentcore-control list-gateways --query "items[?starts_with(name,'${PREFIX}')].name" --output text 2>/dev/null | show "agentcore gateway"
aws bedrock-agentcore-control list-agent-runtimes --query "agentRuntimes[?starts_with(agentRuntimeName,'${PREFIX}')].agentRuntimeName" --output text 2>/dev/null | show "agentcore runtime"
aws ecr describe-repositories --query "repositories[?starts_with(repositoryName,'${PREFIX_LC}')].repositoryName" --output text | show "ecr repository"
aws codebuild list-projects --query "projects[?starts_with(@,'${PREFIX_LC}') || starts_with(@,'${PREFIX}')]" --output text | show "codebuild project"
aws dynamodb list-tables --query "TableNames[?starts_with(@,'${PREFIX}')]" --output text | show "dynamodb table"
aws stepfunctions list-state-machines --query "stateMachines[?starts_with(name,'${PREFIX}')].name" --output text | show "step functions"
aws apigatewayv2 get-apis --query "Items[?starts_with(Name,'${PREFIX}')].Name" --output text | show "http api"
aws cloudfront list-distributions --query "DistributionList.Items[?Comment=='${PREFIX}'].Id" --output text | show "cloudfront distribution"
aws cloudwatch list-dashboards --query "DashboardEntries[?starts_with(DashboardName,'${PREFIX}')].DashboardName" --output text | show "dashboard"
aws cloudwatch describe-alarms --alarm-name-prefix "${PREFIX}" --query 'MetricAlarms[].AlarmName' --output text | show "alarm"
aws sns list-topics --query "Topics[?contains(TopicArn,':${PREFIX}')].TopicArn" --output text | show "sns topic"
aws logs describe-log-groups --query "logGroups[?contains(logGroupName,'${PREFIX}')].logGroupName" --output text | show "log group"
aws ssm get-parameters-by-path --path "${PARAM_ROOT}" --recursive --query 'Parameters[].Name' --output text | show "parameter"
aws iam list-roles --query "Roles[?starts_with(RoleName,'${PREFIX}')].RoleName" --output text | show "iam role (global)"
log "End of list"
