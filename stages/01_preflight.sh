#!/usr/bin/env bash
# Stage 01 (plan 0.1-0.2): read-only checks that everything the demo needs is available.
# Creates nothing. Done when: every line shows OK.
# Usage: ./stages/01_preflight.sh [--test-models]
#   --test-models  also sends a 10-token "Reply with OK" prompt to Nova Pro and Claude Haiku 4.5
#                  (fractions of a cent; both models already have their agreements in this account)
STAGE=01; source "$(dirname "$0")/../lib/common.sh" "$@"
TEST_MODELS=0; for a in "$@"; do [ "$a" = "--test-models" ] && TEST_MODELS=1; done
require_context
FAILS=0; c() { check "$@" || FAILS=$((FAILS+1)); }

log "Services (stages 02-11)"
c "S3"                        aws s3api list-buckets
c "Glue Data Catalog"         aws glue get-databases
c "Athena"                    aws athena list-work-groups
c "S3 Vectors"                aws s3vectors list-vector-buckets
c "Bedrock Knowledge Bases"   aws bedrock-agent list-knowledge-bases
c "Bedrock Guardrails"        aws bedrock list-guardrails
c "Lambda"                    aws lambda list-functions --max-items 1
c "IAM"                       aws iam list-roles --max-items 1
c "Cognito"                   aws cognito-idp list-user-pools --max-results 1
c "AgentCore Gateway"         aws bedrock-agentcore-control list-gateways
c "AgentCore Runtime"         aws bedrock-agentcore-control list-agent-runtimes
c "ECR"                       aws ecr describe-repositories
c "CodeBuild"                 aws codebuild list-projects
c "DynamoDB"                  aws dynamodb list-tables
c "Step Functions"            aws stepfunctions list-state-machines
c "API Gateway (HTTP APIs)"   aws apigatewayv2 get-apis
c "CloudFront"                aws cloudfront list-distributions
c "CloudWatch Logs"           aws logs describe-log-groups --limit 1
c "CloudWatch alarms"         aws cloudwatch describe-alarms --max-records 1
c "CloudWatch dashboards"     aws cloudwatch list-dashboards
c "SNS (alarm emails)"        aws sns list-topics
c "Parameter Store"           aws ssm describe-parameters --max-results 1
c "Resource tagging API"      aws resourcegroupstaggingapi get-resources --tag-filters "Key=Project,Values=${TAG_PROJECT}"

log "Model access (needs agreement AVAILABLE and AUTHORIZED)"
for m in amazon.nova-pro-v1:0 anthropic.claude-haiku-4-5-20251001-v1:0 amazon.titan-embed-text-v2:0; do
  st="$(aws bedrock get-foundation-model-availability --model-id "$m" \
        --query '[agreementAvailability.status,authorizationStatus]' --output text 2>&1 || true)"
  if [ "$st" = "$(printf 'AVAILABLE\tAUTHORIZED')" ]; then ok "$m"; else fail "$m: $st"; FAILS=$((FAILS+1)); fi
done
st="$(aws bedrock get-foundation-model-availability --model-id anthropic.claude-sonnet-4-5-20250929-v1:0 \
      --query 'agreementAvailability.status' --output text 2>&1 || true)"
[ "$st" = "AVAILABLE" ] && ok "Claude Sonnet 4.5 (optional)" \
  || warn "Claude Sonnet 4.5 (optional): agreement ${st}. Accept it on the Bedrock Model access page if you want it for stage 11."

log "Quotas (0 means AWS Support has to raise it)"
q() {  # q <label> <quota code>
  local v; v="$(aws service-quotas get-service-quota --service-code bedrock --quota-code "$2" --query Quota.Value --output text 2>&1 || true)"
  if [[ "$v" =~ ^[0-9.]+$ ]] && [ "${v%.*}" -gt 0 ]; then ok "$1 = $v"; else fail "$1 = $v"; FAILS=$((FAILS+1)); fi
}
q "Nova Pro cross-region tokens per minute" L-C0326783
q "Nova Pro cross-region requests per minute" L-ED46B8C5
q "Nova Pro tokens per day" L-D690997B

if [ "$TEST_MODELS" = 1 ]; then
  log "Model test calls (10 tokens each)"
  for m in eu.amazon.nova-pro-v1:0 eu.anthropic.claude-haiku-4-5-20251001-v1:0; do
    out="$(aws bedrock-runtime converse --model-id "$m" \
            --messages '[{"role":"user","content":[{"text":"Reply with the single word OK"}]}]' \
            --inference-config maxTokens=10 --query 'output.message.content[0].text' --output text 2>&1 || true)"
    if echo "$out" | grep -qi '^ *ok'; then ok "$m replied: $out"; else fail "$m: $(echo "$out" | head -c 140)"; FAILS=$((FAILS+1)); fi
  done
fi

log "Result"
if [ "$FAILS" = 0 ]; then echo "  Everything needed is available. Next: ./stages/02_data.sh"
else echo "  ${FAILS} check(s) failed. Fix these before stage 02."; exit 1; fi
