#!/usr/bin/env bash
# Deletes BPADemo resources stage by stage, newest first. Asks before deleting anything.
# Usage: ./teardown.sh          remove every stage built so far
#        ./teardown.sh 09       remove stages 09 and later only (keep the data and earlier stages)
#        ./teardown.sh --dry-run   show what would be deleted
# Each stage script adds its own teardown_<NN> function here when it is built.
STAGE=00; source "$(dirname "$0")/lib/common.sh" "$@"
set +e   # keep going if something is already gone
require_context
FROM="02"; for a in "$@"; do [[ "$a" =~ ^[0-9]{2}$ ]] && FROM="$a"; done

teardown_02() {
  echo "  Stage 02: Glue database ${GLUE_DB}, Athena workgroup ${ATHENA_WG}, bucket ${DATA_BUCKET} (all objects), /BPADemo/data/*"
  [ "$DRY_RUN" = 1 ] && return
  aws glue delete-database --name "$GLUE_DB" 2>/dev/null && ok "database ${GLUE_DB} deleted" || warn "no database ${GLUE_DB}"
  aws athena delete-work-group --work-group "$ATHENA_WG" --recursive-delete-option 2>/dev/null \
    && ok "workgroup ${ATHENA_WG} deleted" || warn "no workgroup ${ATHENA_WG}"
  aws s3 rb "s3://${DATA_BUCKET}" --force >/dev/null 2>&1 && ok "bucket ${DATA_BUCKET} deleted" || warn "no bucket ${DATA_BUCKET}"
  for p in bucket glue_db athena_wg; do aws ssm delete-parameter --name "${PARAM_ROOT}/data/${p}" 2>/dev/null; done
  ok "parameters /BPADemo/data/* deleted"
}

teardown_03() {
  echo "  Stage 03: Knowledge Base ${KB_NAME} and its data source, S3 Vectors index ${VECTOR_INDEX} and bucket ${VECTOR_BUCKET},"
  echo "            role ${KB_ROLE}, evidence/ in ${DATA_BUCKET}, /BPADemo/rag/*"
  [ "$DRY_RUN" = 1 ] && return
  local kb ds
  kb=$(aws bedrock-agent list-knowledge-bases --query "knowledgeBaseSummaries[?name=='${KB_NAME}'].knowledgeBaseId | [0]" --output text)
  if [ -n "$kb" ] && [ "$kb" != "None" ]; then
    for ds in $(aws bedrock-agent list-data-sources --knowledge-base-id "$kb" --query 'dataSourceSummaries[].dataSourceId' --output text); do
      aws bedrock-agent delete-data-source --knowledge-base-id "$kb" --data-source-id "$ds" >/dev/null && ok "data source ${ds} deleted"
    done
    aws bedrock-agent delete-knowledge-base --knowledge-base-id "$kb" >/dev/null && ok "knowledge base ${kb} deleted"
    while aws bedrock-agent get-knowledge-base --knowledge-base-id "$kb" >/dev/null 2>&1; do sleep 5; done
  else warn "no knowledge base ${KB_NAME}"; fi
  aws s3vectors delete-index --vector-bucket-name "$VECTOR_BUCKET" --index-name "$VECTOR_INDEX" 2>/dev/null && ok "index deleted" || warn "no index"
  aws s3vectors delete-vector-bucket --vector-bucket-name "$VECTOR_BUCKET" 2>/dev/null && ok "vector bucket deleted" || warn "no vector bucket"
  aws iam delete-role-policy --role-name "$KB_ROLE" --policy-name "${PREFIX}-KB-Access" 2>/dev/null
  aws iam delete-role --role-name "$KB_ROLE" 2>/dev/null && ok "role ${KB_ROLE} deleted" || warn "no role ${KB_ROLE}"
  aws s3 rm "s3://${DATA_BUCKET}/evidence/" --recursive --only-show-errors 2>/dev/null
  aws s3 rm "s3://${DATA_BUCKET}/truth/evidence_truth.json" --only-show-errors 2>/dev/null
  for p in kb_id data_source_id vector_bucket index_arn; do aws ssm delete-parameter --name "${PARAM_ROOT}/rag/${p}" 2>/dev/null; done
  ok "evidence/ objects and /BPADemo/rag/* removed"
}

teardown_04() {
  echo "  Stage 04: six Lambda tools ${TOOL_FN_PREFIX}*, their log groups, role ${TOOLS_ROLE}, /BPADemo/tools/*"
  [ "$DRY_RUN" = 1 ] && return
  local f
  for f in SearchListings PriceHistory BuyboxHistory SellerAuthorisation SellerProfile SearchEvidence; do
    aws lambda delete-function --function-name "${TOOL_FN_PREFIX}${f}" 2>/dev/null && ok "${TOOL_FN_PREFIX}${f} deleted"
    aws logs delete-log-group --log-group-name "/aws/lambda/${TOOL_FN_PREFIX}${f}" 2>/dev/null
  done
  aws iam delete-role-policy --role-name "$TOOLS_ROLE" --policy-name "${PREFIX}-Tools-Access" 2>/dev/null
  aws iam delete-role --role-name "$TOOLS_ROLE" 2>/dev/null && ok "role ${TOOLS_ROLE} deleted" || warn "no role ${TOOLS_ROLE}"
  for p in role_arn functions; do aws ssm delete-parameter --name "${PARAM_ROOT}/tools/${p}" 2>/dev/null; done
  ok "log groups and /BPADemo/tools/* removed"
}

teardown_05() {
  echo "  Stage 05: guardrail ${GUARDRAIL_NAME} (all versions), /BPADemo/guardrail/*, /BPADemo/${PROMPT_VERSION_PARAM}"
  [ "$DRY_RUN" = 1 ] && return
  local gid; gid=$(aws bedrock list-guardrails --query "guardrails[?name=='${GUARDRAIL_NAME}'].id | [0]" --output text 2>/dev/null || true)
  if [ -n "$gid" ] && [ "$gid" != "None" ]; then aws bedrock delete-guardrail --guardrail-identifier "$gid" && ok "guardrail ${gid} deleted"
  else warn "no guardrail ${GUARDRAIL_NAME}"; fi
  for p in guardrail/id guardrail/arn guardrail/version guardrail/config_sha "$PROMPT_VERSION_PARAM"; do
    aws ssm delete-parameter --name "${PARAM_ROOT}/${p}" 2>/dev/null; done
  ok "parameters removed (the agent's Python packages in CloudShell go when the session ends)"
}

teardown_06() {
  echo "  Stage 06: gateway ${GATEWAY_NAME} and its targets, ${INTERCEPTOR_FN}, roles ${GATEWAY_ROLE} and ${INTERCEPTOR_ROLE},"
  echo "            user pool ${USER_POOL} (its users and groups), /BPADemo/identity/*, /BPADemo/gateway/*"
  [ "$DRY_RUN" = 1 ] && return
  python3 - "$GATEWAY_NAME" "$REGION" <<'PY' || warn "gateway delete reported a problem"
import sys, time, boto3
name, region = sys.argv[1], sys.argv[2]
c = boto3.client("bedrock-agentcore-control", region_name=region)
for g in [g for p in c.get_paginator("list_gateways").paginate() for g in p["items"] if g["name"] == name]:
    gid = g["gatewayId"]
    for t in [t for p in c.get_paginator("list_gateway_targets").paginate(gatewayIdentifier=gid) for t in p["items"]]:
        c.delete_gateway_target(gatewayIdentifier=gid, targetId=t["targetId"])
    for _ in range(60):
        if not c.list_gateway_targets(gatewayIdentifier=gid)["items"]:
            break
        time.sleep(5)
    c.delete_gateway(gatewayIdentifier=gid)
    print(f"  OK      gateway {gid} and its targets deleted")
PY
  aws lambda delete-function --function-name "$INTERCEPTOR_FN" 2>/dev/null && ok "${INTERCEPTOR_FN} deleted"
  aws logs delete-log-group --log-group-name "/aws/lambda/${INTERCEPTOR_FN}" 2>/dev/null
  aws iam delete-role-policy --role-name "$INTERCEPTOR_ROLE" --policy-name "${PREFIX}-Interceptor-Logs" 2>/dev/null
  aws iam delete-role --role-name "$INTERCEPTOR_ROLE" 2>/dev/null && ok "role ${INTERCEPTOR_ROLE} deleted"
  aws iam delete-role-policy --role-name "$GATEWAY_ROLE" --policy-name "${PREFIX}-Gateway-Invoke" 2>/dev/null
  aws iam delete-role --role-name "$GATEWAY_ROLE" 2>/dev/null && ok "role ${GATEWAY_ROLE} deleted"
  local pool; pool=$(aws cognito-idp list-user-pools --max-results 60 --query "UserPools[?Name=='${USER_POOL}'].Id | [0]" --output text 2>/dev/null || true)
  if [ -n "$pool" ] && [ "$pool" != "None" ]; then
    aws cognito-idp delete-user-pool --user-pool-id "$pool" && ok "user pool ${pool} deleted (with its users and groups)"
  fi
  for p in identity/user_pool_id identity/client_id identity/discovery_url gateway/id gateway/url gateway/arn; do
    aws ssm delete-parameter --name "${PARAM_ROOT}/${p}" 2>/dev/null; done
  ok "parameters removed"
}

teardown_07() {
  echo "  Stage 07: runtime ${RUNTIME_NAME} (all versions and endpoints), role ${AGENT_ROLE}, dashboard ${DASHBOARD},"
  echo "            alarms ${ALARM_PREFIX}*, topic ${ALERT_TOPIC} and its subscriptions, runtime/ packages in S3, /BPADemo/agent/*"
  [ "$DRY_RUN" = 1 ] && return
  python3 - "$RUNTIME_NAME" "$REGION" <<'PY' || warn "runtime delete reported a problem"
import sys, time, boto3
name, region = sys.argv[1], sys.argv[2]
c = boto3.client("bedrock-agentcore-control", region_name=region)
for r in [r for p in c.get_paginator("list_agent_runtimes").paginate() for r in p["agentRuntimes"] if r["agentRuntimeName"] == name]:
    rid = r["agentRuntimeId"]
    for e in [e for p in c.get_paginator("list_agent_runtime_endpoints").paginate(agentRuntimeId=rid) for e in p["runtimeEndpoints"]]:
        if e["name"] != "DEFAULT":
            c.delete_agent_runtime_endpoint(agentRuntimeId=rid, endpointName=e["name"])
    for _ in range(30):
        if all(e["name"] == "DEFAULT" for e in c.list_agent_runtime_endpoints(agentRuntimeId=rid)["runtimeEndpoints"]):
            break
        time.sleep(5)
    c.delete_agent_runtime(agentRuntimeId=rid)
    print(f"  OK      runtime {rid} deleted")
PY
  aws cloudwatch delete-alarms --alarm-names "${ALARM_PREFIX}Errors" "${ALARM_PREFIX}Throttles" "${ALARM_PREFIX}JudgeFails" "${ALARM_PREFIX}Latency" 2>/dev/null && ok "alarms deleted"
  aws cloudwatch delete-dashboards --dashboard-names "$DASHBOARD" 2>/dev/null && ok "dashboard deleted"
  local topic="arn:aws:sns:${REGION}:${ACCOUNT}:${ALERT_TOPIC}"
  aws sns delete-topic --topic-arn "$topic" 2>/dev/null && ok "topic ${ALERT_TOPIC} deleted (with its subscriptions)"
  aws s3 rm "s3://${DATA_BUCKET}/runtime/" --recursive --only-show-errors 2>/dev/null
  local g
  for g in $(aws logs describe-log-groups --log-group-name-prefix "/aws/bedrock-agentcore/runtimes/${RUNTIME_NAME}" --query "logGroups[].logGroupName" --output text 2>/dev/null); do
    aws logs delete-log-group --log-group-name "$g"; done
  aws iam delete-role-policy --role-name "$AGENT_ROLE" --policy-name "${PREFIX}-Agent-Access" 2>/dev/null
  aws iam delete-role --role-name "$AGENT_ROLE" 2>/dev/null && ok "role ${AGENT_ROLE} deleted"
  for p in runtime_id runtime_arn runtime_version previous_version endpoint code_version; do
    aws ssm delete-parameter --name "${PARAM_ROOT}/agent/${p}" 2>/dev/null; done
  ok "runtime packages, log groups and /BPADemo/agent/* removed"
}

teardown_08() {
  echo "  Stage 08: workflow ${STATE_MACHINE}, functions ${DRAFT_FN} ${STEPS_FN} ${APPROVE_FN}, their roles, tables"
  echo "            ${TABLE_DRAFTS} ${TABLE_APPROVALS} ${TABLE_SETTINGS}, audit bucket ${AUDIT_BUCKET} (locked records are"
  echo "            removed with an administrator's governance bypass), gateway target DraftNotice, test approvers, /BPADemo/approval/*"
  [ "$DRY_RUN" = 1 ] && return
  local sm="arn:aws:states:${REGION}:${ACCOUNT}:stateMachine:${STATE_MACHINE}" f r t u
  for e in $(aws stepfunctions list-executions --state-machine-arn "$sm" --status-filter RUNNING --query 'executions[].executionArn' --output text 2>/dev/null); do
    aws stepfunctions stop-execution --execution-arn "$e" >/dev/null; done
  aws stepfunctions delete-state-machine --state-machine-arn "$sm" 2>/dev/null && ok "workflow deleted"
  python3 - "$GATEWAY_NAME" "$REGION" <<'PY' || true
import sys, boto3
c = boto3.client("bedrock-agentcore-control", region_name=sys.argv[2])
for g in [g for p in c.get_paginator("list_gateways").paginate() for g in p["items"] if g["name"] == sys.argv[1]]:
    for t in c.list_gateway_targets(gatewayIdentifier=g["gatewayId"])["items"]:
        if t["name"] == "DraftNotice":
            c.delete_gateway_target(gatewayIdentifier=g["gatewayId"], targetId=t["targetId"]); print("  OK      gateway target DraftNotice deleted")
PY
  for f in "$DRAFT_FN" "$STEPS_FN" "$APPROVE_FN"; do
    aws lambda delete-function --function-name "$f" 2>/dev/null && ok "${f} deleted"
    aws logs delete-log-group --log-group-name "/aws/lambda/${f}" 2>/dev/null; done
  aws logs delete-log-group --log-group-name "/aws/vendedlogs/states/${STATE_MACHINE}" 2>/dev/null
  for r in "$NOTICES_ROLE" "$STEPS_ROLE" "$APPROVE_ROLE" "$APPROVAL_ROLE"; do
    aws iam delete-role-policy --role-name "$r" --policy-name "${r}-Access" 2>/dev/null
    aws iam delete-role --role-name "$r" 2>/dev/null && ok "role ${r} deleted"; done
  for t in "$TABLE_DRAFTS" "$TABLE_APPROVALS" "$TABLE_SETTINGS"; do
    aws dynamodb delete-table --table-name "$t" >/dev/null 2>&1 && ok "table ${t} deleted"; done
  if aws s3api head-bucket --bucket "$AUDIT_BUCKET" 2>/dev/null; then
    python3 - "$AUDIT_BUCKET" "$REGION" <<'PY'
import sys, boto3
s3 = boto3.client("s3", region_name=sys.argv[2]); b = sys.argv[1]; n = 0
for page in s3.get_paginator("list_object_versions").paginate(Bucket=b):
    objs = [{"Key": v["Key"], "VersionId": v["VersionId"]} for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
    if objs:
        s3.delete_objects(Bucket=b, Delete={"Objects": objs}, BypassGovernanceRetention=True); n += len(objs)
s3.delete_bucket(Bucket=b); print(f"  OK      audit bucket deleted ({n} locked record versions removed with the governance bypass)")
PY
  fi
  local pool; pool=$(get_param identity/user_pool_id)
  for u in $APPROVER_TEST_USERS; do [ -n "$pool" ] && aws cognito-idp admin-delete-user --user-pool-id "$pool" --username "$u" 2>/dev/null; done
  for p in state_machine_arn audit_bucket approve_fn drafts_table; do aws ssm delete-parameter --name "${PARAM_ROOT}/approval/${p}" 2>/dev/null; done
  ok "test approvers and /BPADemo/approval/* removed"
}

teardown_09() {
  echo "  Stage 09: CloudFront distribution BPADemo (disabled, then deleted: several minutes), UI bucket ${UI_BUCKET},"
  echo "            API ${CHAT_API}, function ${CHAT_FN} and role ${UI_ROLE}, sign-in domain ${COGNITO_DOMAIN}, your UI user, /BPADemo/ui/*"
  [ "$DRY_RUN" = 1 ] && return
  python3 - "$REGION" "$CHAT_API" <<'PY' || warn "API or CloudFront delete reported a problem"
import os, sys, time, boto3
region, api_name = sys.argv[1], sys.argv[2]
g = boto3.client("apigatewayv2", region_name=region)
for a in g.get_apis()["Items"]:
    if a["Name"] == api_name:
        g.delete_api(ApiId=a["ApiId"]); print(f"  OK      API {a['ApiId']} deleted")
cf = boto3.client("cloudfront")
for d in [d for p in cf.get_paginator("list_distributions").paginate() for d in (p["DistributionList"].get("Items") or []) if d.get("Comment") == os.environ.get("BPADEMO_PREFIX", "BPADemo")]:
    r = cf.get_distribution_config(Id=d["Id"]); cfg, etag = r["DistributionConfig"], r["ETag"]
    if cfg["Enabled"]:
        cfg["Enabled"] = False; etag = cf.update_distribution(Id=d["Id"], IfMatch=etag, DistributionConfig=cfg)["ETag"]
        print(f"  ...     distribution {d['Id']} disabled; waiting for it to deploy (several minutes)")
    cf.get_waiter("distribution_deployed").wait(Id=d["Id"], WaiterConfig={"Delay": 30, "MaxAttempts": 40})
    cf.delete_distribution(Id=d["Id"], IfMatch=cf.get_distribution(Id=d["Id"])["ETag"]); print(f"  OK      distribution {d['Id']} deleted")
for o in cf.list_origin_access_controls()["OriginAccessControlList"].get("Items", []):
    if o["Name"] == os.environ.get("BPADEMO_PREFIX", "BPADemo") + "-UI-OAC":
        cf.delete_origin_access_control(Id=o["Id"], IfMatch=cf.get_origin_access_control(Id=o["Id"])["ETag"]); print("  OK      origin access control deleted")
PY
  aws lambda delete-function --function-name "$CHAT_FN" 2>/dev/null && ok "${CHAT_FN} deleted"
  aws logs delete-log-group --log-group-name "/aws/lambda/${CHAT_FN}" 2>/dev/null
  aws iam delete-role-policy --role-name "$UI_ROLE" --policy-name "${UI_ROLE}-Access" 2>/dev/null
  aws iam delete-role --role-name "$UI_ROLE" 2>/dev/null && ok "role ${UI_ROLE} deleted"
  aws s3 rm "s3://${UI_BUCKET}" --recursive --only-show-errors 2>/dev/null; aws s3api delete-bucket --bucket "$UI_BUCKET" 2>/dev/null && ok "UI bucket deleted"
  local pool user; pool=$(get_param identity/user_pool_id); user=$(get_param ui/user)
  if [ -n "$pool" ]; then
    aws cognito-idp delete-user-pool-domain --domain "$COGNITO_DOMAIN" --user-pool-id "$pool" 2>/dev/null && ok "sign-in domain deleted"
    [ -n "$user" ] && aws cognito-idp admin-delete-user --user-pool-id "$pool" --username "$user" 2>/dev/null && ok "user ${user} deleted"
  fi
  for p in cdn_id site_url api_url chat_url auth_domain user; do aws ssm delete-parameter --name "${PARAM_ROOT}/ui/${p}" 2>/dev/null; done
}

teardown_10() {
  echo "  Stage 10: MCP server ${MCP_RUNTIME}, role ${MCP_ROLE}, table ${TABLE_RATES}, machine client ${CUSTOMER_CLIENT} and its"
  echo "            secret ${CUSTOMER_SECRET} (deleted at once, no recovery window), resource server ${RESOURCE_SERVER}, /BPADemo/customer/*"
  [ "$DRY_RUN" = 1 ] && return
  python3 - "$MCP_RUNTIME" "$REGION" "$(get_param identity/user_pool_id)" "$CUSTOMER_CLIENT" "$RESOURCE_SERVER" "$CUSTOMER_SECRET" <<'PY' || warn "a stage 10 delete reported a problem"
import sys, boto3
name, region, pool, client, rs, secret = sys.argv[1:]
c = boto3.client("bedrock-agentcore-control", region_name=region)
for r in [r for p in c.get_paginator("list_agent_runtimes").paginate() for r in p["agentRuntimes"] if r["agentRuntimeName"] == name]:
    c.delete_agent_runtime(agentRuntimeId=r["agentRuntimeId"]); print(f"  OK      runtime {r['agentRuntimeId']} deleted")
if pool:
    idp = boto3.client("cognito-idp", region_name=region)
    for p in idp.get_paginator("list_user_pool_clients").paginate(UserPoolId=pool, MaxResults=60):
        for cl in p["UserPoolClients"]:
            if cl["ClientName"] == client:
                idp.delete_user_pool_client(UserPoolId=pool, ClientId=cl["ClientId"]); print("  OK      machine client deleted")
    try:
        idp.delete_resource_server(UserPoolId=pool, Identifier=rs); print("  OK      resource server deleted")
    except idp.exceptions.ResourceNotFoundException:
        pass
sm = boto3.client("secretsmanager", region_name=region)
try:
    sm.delete_secret(SecretId=secret, ForceDeleteWithoutRecovery=True); print("  OK      secret deleted")
except sm.exceptions.ResourceNotFoundException:
    pass
PY
  aws dynamodb delete-table --table-name "$TABLE_RATES" >/dev/null 2>&1 && ok "table ${TABLE_RATES} deleted"
  aws iam delete-role-policy --role-name "$MCP_ROLE" --policy-name "${MCP_ROLE}-Access" 2>/dev/null
  aws iam delete-role --role-name "$MCP_ROLE" 2>/dev/null && ok "role ${MCP_ROLE} deleted"
  local g
  for g in $(aws logs describe-log-groups --log-group-name-prefix "/aws/bedrock-agentcore/runtimes/${MCP_RUNTIME}" --query "logGroups[].logGroupName" --output text 2>/dev/null); do
    aws logs delete-log-group --log-group-name "$g"; done
  for p in client_id secret_name mcp_runtime_arn mcp_runtime_id; do aws ssm delete-parameter --name "${PARAM_ROOT}/customer/${p}" 2>/dev/null; done
}

teardown_11() {
  echo "  Stage 11: evaluation results in s3://${DATA_BUCKET}/eval/ (the local copies in eval/results/ stay), /BPADemo/eval/latest"
  [ "$DRY_RUN" = 1 ] && return
  aws s3 rm "s3://${DATA_BUCKET}/eval/" --recursive --only-show-errors 2>/dev/null
  aws ssm delete-parameter --name "${PARAM_ROOT}/eval/latest" 2>/dev/null; ok "evaluation results removed from S3"
}

teardown_13() {
  echo "  Stage 13: tool ${TOOL_FN_PREFIX}AskContext, its role and log group, gateway target AskContext; in eu-west-1: the"
  echo "            Agent Contexts and Connections, Glue databases bpademo_ctx_*, bucket bpademo-context-*, role"
  echo "            BPADemo-Context-Ingestion, and Glue auto-discovery restored; /BPADemo/context/*"
  [ "$DRY_RUN" = 1 ] && return
  local gid tid fn="${TOOL_FN_PREFIX}AskContext" role="${PREFIX}-Tool-AskContext-Role"
  gid=$(get_param gateway/id)
  if [ -n "$gid" ]; then
    tid=$(aws bedrock-agentcore-control list-gateway-targets --gateway-identifier "$gid" --query "items[?name=='AskContext'].targetId | [0]" --output text 2>/dev/null)
    [ -n "$tid" ] && [ "$tid" != None ] && aws bedrock-agentcore-control delete-gateway-target --gateway-identifier "$gid" --target-id "$tid" >/dev/null && ok "target AskContext deleted"
  fi
  aws lambda delete-function --function-name "$fn" 2>/dev/null && ok "${fn} deleted"
  aws logs delete-log-group --log-group-name "/aws/lambda/${fn}" 2>/dev/null
  aws iam delete-role-policy --role-name "$role" --policy-name "${PREFIX}-AskContext-Access" 2>/dev/null
  aws iam delete-role --role-name "$role" 2>/dev/null && ok "role ${role} deleted"
  python3 "$(dirname "$0")/context/setup_context.py" teardown --region "${CONTEXT_REGION:-eu-west-1}" --home-region "$REGION" \
    || warn "the Ireland teardown reported a problem: rerun python3 context/setup_context.py teardown"
}

# Stages that have a teardown, newest first. Later stages are added here as they are built.
STAGES=(13 11 10 09 08 07 06 05 04 03 02)

log "This will delete, in this order:"
TODO=(); for s in "${STAGES[@]}"; do [ "$s" \> "$FROM" ] || [ "$s" = "$FROM" ] && TODO+=("$s"); done
[ ${#TODO[@]} -eq 0 ] && { echo "  Nothing to delete from stage ${FROM}."; exit 0; }
DRY_SAVE=$DRY_RUN; DRY_RUN=1; for s in "${TODO[@]}"; do "teardown_${s}"; done; DRY_RUN=$DRY_SAVE
[ "$DRY_RUN" = 1 ] && exit 0
read -r -p "Type yes to delete: " answer
[ "$answer" = "yes" ] || { echo "Nothing deleted."; exit 0; }
for s in "${TODO[@]}"; do log "Stage ${s}"; "teardown_${s}"; done

log "Anything still left:"
"$(dirname "$0")/list_resources.sh" | sed -n '/== Tagged/,$p'
