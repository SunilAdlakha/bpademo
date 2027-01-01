#!/usr/bin/env bash
# Stage 10 (plan 3.6): a customer's own agent calls the BPA agent over MCP.
# Creates (tagged Project=BPADemo, Stage=10):
#   Cognito     resource server "bpademo" (scope bpademo/agent) and machine client BPADemo-Customer-t_alpha
#               (client credentials); its ID and secret go to Secrets Manager BPADemo/Customer-t_alpha
#   DynamoDB    BPADemo-RateLimits (per brand owner, per minute, items expire by themselves)
#   Gateway     also accepts the machine client; the interceptor maps it to Alpha (CLIENT_TENANTS)
#   IAM role    BPADemo-McpServer-Role: the agent role's rights plus the rate-limit table
#   Runtime     BPADemo_McpServer: the BPA agent as an MCP server (protocol MCP), accepting only registered customer
#               machine clients; read-only tools ask_brand_protection, triage_seller, service_status
#   Parameters  /BPADemo/customer/*
# The customer's agent (agent/customer_agent.py: Nova Lite, its own prompt) runs in CloudShell; nothing to deploy.
# Well-Architected fix 10: per-tenant throttle of RATE_LIMIT_PER_MINUTE requests a minute.
# Model calls: about four requests (a few cents).
# Usage: ./stages/10_customer_agent.sh [--dry-run]
STAGE=10; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
for p in ui/auth_domain gateway/url agent/runtime_arn identity/user_pool_id; do
  [ -n "$(get_param "$p")" ] || die "an earlier stage has not run: /BPADemo/${p} is missing"
done
POOL_ID=$(get_param identity/user_pool_id); APP_CLIENT=$(get_param identity/client_id); DISCOVERY=$(get_param identity/discovery_url)
GATEWAY_URL=$(get_param gateway/url); GID=$(get_param guardrail/id); GVER=$(get_param guardrail/version)
L="arn:aws:lambda:${REGION}:${ACCOUNT}:function"
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)
WORK=$(mktemp -d)

log "1. Offline tests"
python3 gateway/test_interceptor.py > "$WORK/t1" 2>&1 || { cat "$WORK/t1"; die "interceptor tests failed"; }
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t2" 2>&1 || { grep FAIL "$WORK/t2"; die "agent tests failed"; }
echo "  interceptor $(tail -1 "$WORK/t1" | sed 's/^ *//'); agent $(tail -1 "$WORK/t2")"

log "2. Machine identity for Alpha's own agent"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] resource server ${RESOURCE_SERVER} (scope ${RESOURCE_SERVER}/agent); client ${CUSTOMER_CLIENT} (client credentials); secret ${CUSTOMER_SECRET}"; CUST_ID="(new)"
else
  CUST_ID=$(python3 - "$POOL_ID" "$REGION" "$RESOURCE_SERVER" "$CUSTOMER_CLIENT" "$CUSTOMER_SECRET" "$TAG_PROJECT" "$STAGE" <<'PY'
import json, sys, boto3
pool, region, rs, name, secret_name, project, stage = sys.argv[1:]
idp, sm = boto3.client("cognito-idp", region_name=region), boto3.client("secretsmanager", region_name=region)
try:
    idp.describe_resource_server(UserPoolId=pool, Identifier=rs)
except idp.exceptions.ResourceNotFoundException:
    idp.create_resource_server(UserPoolId=pool, Identifier=rs, Name="BPADemo brand-protection service",
                               Scopes=[{"ScopeName": "agent", "ScopeDescription": "Ask and triage through the BPA service"}])
    print("  OK      resource server created: scope bpademo/agent", file=sys.stderr)
c = next((c for p in idp.get_paginator("list_user_pool_clients").paginate(UserPoolId=pool, MaxResults=60)
          for c in p["UserPoolClients"] if c["ClientName"] == name), None)
if c:
    cid = c["ClientId"]; print(f"  OK      machine client exists", file=sys.stderr)
else:
    r = idp.create_user_pool_client(UserPoolId=pool, ClientName=name, GenerateSecret=True, AllowedOAuthFlows=["client_credentials"],
                                    AllowedOAuthScopes=[f"{rs}/agent"], AllowedOAuthFlowsUserPoolClient=True,
                                    AccessTokenValidity=60, TokenValidityUnits={"AccessToken": "minutes"}, EnableTokenRevocation=True)["UserPoolClient"]
    cid = r["ClientId"]
    value = json.dumps({"client_id": cid, "client_secret": r["ClientSecret"]})
    try:
        sm.create_secret(Name=secret_name, SecretString=value, Description="BPADemo: Alpha's machine client for the MCP server",
                         Tags=[{"Key": "Project", "Value": project}, {"Key": "Stage", "Value": stage}])
    except sm.exceptions.ResourceExistsException:
        sm.put_secret_value(SecretId=secret_name, SecretString=value)
    print(f"  OK      machine client created; its secret is stored in Secrets Manager ({secret_name}), not shown", file=sys.stderr)
print(cid)
PY
  ) || die "machine client setup failed"
  put_param customer/client_id "$CUST_ID"; put_param customer/secret_name "$CUSTOMER_SECRET"
fi
CLIENT_TENANTS="{\"${CUST_ID}\":\"${CUSTOMER_TENANT}\"}"

log "3. Rate-limit table ${TABLE_RATES} (${RATE_LIMIT_PER_MINUTE} requests a minute per brand owner)"
if aws dynamodb describe-table --table-name "$TABLE_RATES" >/dev/null 2>&1; then ok "table exists"
else
  # shellcheck disable=SC2046
  run aws dynamodb create-table --table-name "$TABLE_RATES" --billing-mode PAY_PER_REQUEST --key-schema AttributeName=key,KeyType=HASH \
    --attribute-definitions AttributeName=key,AttributeType=S --tags $(tags_kv) >/dev/null
  [ "$DRY_RUN" = 1 ] || { aws dynamodb wait table-exists --table-name "$TABLE_RATES"
    aws dynamodb update-time-to-live --table-name "$TABLE_RATES" --time-to-live-specification Enabled=true,AttributeName=expires_at >/dev/null; }
  created "table created; counts expire after two minutes"
fi

log "4. Gateway: accept the machine client; interceptor maps it to Alpha"
(cd gateway && zip -q "$WORK/interceptor.zip" interceptor.py)
run aws lambda update-function-code --function-name "$INTERCEPTOR_FN" --zip-file "fileb://$WORK/interceptor.zip" >/dev/null
[ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
IENV=$(python3 -c 'import json,sys; print(json.dumps({"Variables": dict(zip(sys.argv[1::2], sys.argv[2::2]))}))' APP_CLIENT_ID "$APP_CLIENT" \
  TENANT_GROUP_PREFIX "$TENANT_GROUP_PREFIX" TENANT_HEADER "$TENANT_HEADER" USER_HEADER "$USER_HEADER" CLIENT_TENANTS "$CLIENT_TENANTS" MACHINE_SCOPE "${RESOURCE_SERVER}/agent")
run aws lambda update-function-configuration --function-name "$INTERCEPTOR_FN" --environment "$IENV" >/dev/null
[ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
created "interceptor: machine client ${CUST_ID} -> ${CUSTOMER_TENANT} (scope ${RESOURCE_SERVER}/agent required)"
python3 gateway/setup_gateway.py --name "$GATEWAY_NAME" --role-arn "arn:aws:iam::${ACCOUNT}:role/${GATEWAY_ROLE}" \
  --interceptor-arn "${L}:${INTERCEPTOR_FN}" --discovery-url "$DISCOVERY" --client-id "${APP_CLIENT},${CUST_ID}" --fn-prefix "$TOOL_FN_PREFIX" \
  --account "$ACCOUNT" --region "$REGION" --header "$TENANT_HEADER" --gateway-only --tags-json "$(tags_map)" "${DRY[@]+"${DRY[@]}"}" \
  > "$WORK/gw.out" || die "gateway update failed"

log "5. Role ${MCP_ROLE}"
AGENT_POLICY='{"Version":"2012-10-17","Statement":[]}'
[ "$DRY_RUN" = 1 ] || AGENT_POLICY=$(aws iam get-role-policy --role-name "$AGENT_ROLE" --policy-name "${PREFIX}-Agent-Access" --query PolicyDocument --output json)
POLICY=$(python3 - "$AGENT_POLICY" <<PY
import json, sys
p = json.loads(sys.argv[1])
p["Statement"] += [
  {"Sid": "RateLimits", "Effect": "Allow", "Action": "dynamodb:UpdateItem", "Resource": "arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${TABLE_RATES}"},
  {"Sid": "McpRuntimeIdentity", "Effect": "Allow", "Action": ["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT"],
   "Resource": ["arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:workload-identity-directory/default",
                "arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:workload-identity-directory/default/workload-identity/${MCP_RUNTIME}-*"]}]
print(json.dumps(p))
PY
)
TRUST="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"bedrock-agentcore.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"},\"ArnLike\":{\"aws:SourceArn\":\"arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:*\"}}}]}"
NEW_ROLE=0
if ! aws iam get-role --role-name "$MCP_ROLE" >/dev/null 2>&1; then
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$MCP_ROLE" --assume-role-policy-document "$TRUST" --description "BPADemo stage 10: the MCP server" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role created"
fi
run aws iam put-role-policy --role-name "$MCP_ROLE" --policy-name "${MCP_ROLE}-Access" --policy-document "$POLICY"
created "permissions: the agent's (models, guardrail, logs, metrics, kill switch) plus the rate-limit table"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role"; sleep 15; }

log "6. MCP server ${MCP_RUNTIME} on AgentCore Runtime"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] package the agent with agent/mcp_server.py (Linux arm64), upload to s3://${DATA_BUCKET}/runtime/mcp-.../"; KEY=runtime/mcp-new/package.zip
else
  mkdir -p "$WORK/pkg/prompts"
  pip3 install --quiet --platform manylinux2014_aarch64 --python-version 3.13 --implementation cp --only-binary=:all: \
    --target "$WORK/pkg" -r agent/runtime_requirements.txt 2>&1 | grep -v -i "warning\|notice\|dependency resolver\|requires\|incompatible" || true
  cp agent/bpa_agent.py agent/runtime_app.py agent/mcp_server.py "$WORK/pkg/"; cp agent/prompts/system.md "$WORK/pkg/prompts/"
  CODE_VERSION=$(cat agent/bpa_agent.py agent/runtime_app.py agent/mcp_server.py agent/prompts/system.md agent/runtime_requirements.txt | sha256sum | cut -c1-12)
  (cd "$WORK/pkg" && find . -name "__pycache__" -prune -exec rm -rf {} + && zip -q -r -X "$WORK/package.zip" .)
  KEY="runtime/mcp-${CODE_VERSION}/package.zip"
  aws s3 cp "$WORK/package.zip" "s3://${DATA_BUCKET}/${KEY}" --only-show-errors
  ok "package ${CODE_VERSION} ($(du -m "$WORK/package.zip" | cut -f1) MB) uploaded"
fi
ENV_JSON=$(python3 -c 'import json,sys; print(json.dumps(dict(zip(sys.argv[1::2], sys.argv[2::2]))))' \
  GATEWAY_URL "$GATEWAY_URL" GUARDRAIL_ID "$GID" GUARDRAIL_VERSION "$GVER" MODEL_PRIMARY "$MODEL_PRIMARY" MODEL_FALLBACK "$MODEL_FALLBACK" \
  MODEL_JUDGE "$MODEL_JUDGE" AGENT_NAME "$MCP_RUNTIME" CODE_VERSION "${CODE_VERSION:-new}" TABLE_SETTINGS "$TABLE_SETTINGS" \
  TABLE_RATES "$TABLE_RATES" RATE_LIMIT_PER_MINUTE "$RATE_LIMIT_PER_MINUTE" CLIENT_TENANTS "$CLIENT_TENANTS")
python3 agent/setup_runtime.py --name "$MCP_RUNTIME" --role-arn "arn:aws:iam::${ACCOUNT}:role/${MCP_ROLE}" --bucket "$DATA_BUCKET" --key "$KEY" \
  --discovery-url "$DISCOVERY" --client-id "$CUST_ID" --region "$REGION" --env-json "$ENV_JSON" --tags-json "$(tags_map)" \
  --endpoint DEFAULT --entrypoint mcp_server.py --protocol MCP --description "BPADemo MCP server for customers' agents" \
  "${DRY[@]+"${DRY[@]}"}" > "$WORK/rt.out" || die "MCP server setup failed"
if [ "$DRY_RUN" = 0 ]; then
  # shellcheck disable=SC1090
  source <(grep -E '^(RUNTIME_ID|RUNTIME_ARN)=' "$WORK/rt.out")
  put_param customer/mcp_runtime_arn "$RUNTIME_ARN"; put_param customer/mcp_runtime_id "$RUNTIME_ID"
  ensure_log_group "/aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-DEFAULT"
fi

log "7. Checks: Alpha's own agent calls the BPA service over MCP (about four model requests)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] no token and a person's token refused; three read-only tools; Alpha's data only; rate limit; the customer agent end to end"
else
  sleep 20
  python3 agent/stage10_checks.py --mcp-arn "$RUNTIME_ARN" --pool "$POOL_ID" --app-client "$APP_CLIENT" --region "$REGION" \
    || die "a check failed; logs: aws logs tail /aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-DEFAULT --since 15m"
fi
apply_log_retention
rm -rf "$WORK"
log "Done. Try it:  python3 agent/customer_agent.py \"Can we restock Kestrel from seller S0011?\"   Next: ./stages/11_evaluation.sh"
