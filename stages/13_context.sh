#!/usr/bin/env bash
# Stage 13: AWS Context (hybrid). The app stays in Stockholm; AWS Context and a copy of the data sit in Ireland,
# because AWS Context only reads sources in its own Region and is not offered in Stockholm.
# Creates:
#   Ireland (eu-west-1)
#     S3 bucket    bpademo-context-<account>-eu-west-1: a per-tenant Parquet copy (no answer key, no review text)
#     Glue         databases bpademo_ctx_t_alpha, bpademo_ctx_t_beta (tables with business descriptions)
#     Glue setting auto-discovery OPTED_IN (the previous mode is saved and restored on teardown)
#     IAM role     BPADemo-Context-Ingestion (only Glue may assume it; sends catalog metadata to AWS Context)
#     AWS Context  one Connection and one Agent Context per tenant
#   Stockholm (eu-north-1)
#     IAM role     BPADemo-Tool-AskContext-Role (its logs; AWS Context on the two Agent Contexts; read the Ireland copy)
#     Lambda       BPADemo-Tool-AskContext (tool ask_context; tenant from the gateway header only; packaged with
#                  boto3 >= 1.44, which has AWS Context)
#     Gateway      target AskContext on the existing gateway
#     Runtime      new agent version on endpoint 'live' (prompt v4: seven tools)
# Rollback:  ./stages/13_context.sh --rollback   moves 'live' back to the previous agent version and removes the
#            gateway target (the Ireland side stays; teardown removes everything).
# Cost: building the graph from Glue tables is free; each AWS Context answer costs agent units ($0.04 each after the
#   first 30 days' 3,750 free units). The checks use about 4 answers plus 2 agent questions.
# Done when: Alpha gets answers from its Agent Context through the gateway, Beta sees none of Alpha's data, direct
#   calls are refused, and the agent picks ask_context for a question about meaning.
# Usage: ./stages/13_context.sh [--dry-run] [--rollback] [--skip-wait]
ROLLBACK=0; SKIP_WAIT=0; ARGS=()
for x in "$@"; do case "$x" in --rollback) ROLLBACK=1;; --skip-wait) SKIP_WAIT=1;; *) ARGS+=("$x");; esac; done
STAGE=13; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
CTX_REGION="${CONTEXT_REGION:-eu-west-1}"
FN_NAME="${TOOL_FN_PREFIX}AskContext"; FN_ROLE="${PREFIX}-Tool-AskContext-Role"
RUNTIME_ID=$(get_param agent/runtime_id); RUNTIME_ARN=$(get_param agent/runtime_arn); GW_ID=$(get_param gateway/id)
GW_URL=$(get_param gateway/url); POOL_ID=$(get_param identity/user_pool_id); CLIENT_ID=$(get_param identity/client_id)
[ -n "$RUNTIME_ID" ] && [ -n "$GW_ID" ] || die "stages 06-07 have not run"
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)

if [ "$ROLLBACK" = 1 ]; then
  PREV=$(get_param agent/previous_version); [ -n "$PREV" ] || die "no previous agent version recorded"
  log "Rollback: endpoint 'live' to version ${PREV}, and remove the AskContext gateway target"
  run aws bedrock-agentcore-control update-agent-runtime-endpoint --agent-runtime-id "$RUNTIME_ID" --endpoint-name live \
    --agent-runtime-version "$PREV" >/dev/null
  TID=$(aws bedrock-agentcore-control list-gateway-targets --gateway-identifier "$GW_ID" --query "items[?name=='AskContext'].targetId | [0]" --output text)
  [ -n "$TID" ] && [ "$TID" != None ] && run aws bedrock-agentcore-control delete-gateway-target --gateway-identifier "$GW_ID" --target-id "$TID" >/dev/null
  created "agent on version ${PREV}; AskContext target removed"; exit 0
fi

log "1. Libraries, Ireland access and offline tests"
python3 -c "import strands, mcp, duckdb" 2>/dev/null || { echo "  installing the agent libraries";
  pip3 install --quiet -r agent/requirements.txt duckdb 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true; }
python3 -c "import boto3; boto3.client('context', region_name='eu-west-1')" 2>/dev/null \
  || pip3 install --quiet -U boto3 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true
python3 -c "import boto3; boto3.client('context', region_name='${CTX_REGION}').list_agent_contexts()" >/dev/null 2>&1 \
  || die "AWS Context in ${CTX_REGION} is not reachable (region policy, or the SDK); run /tmp/rc.py ${CTX_REGION}"
ok "AWS Context reachable in ${CTX_REGION}"
WORK=$(mktemp -d)
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t1" 2>&1 || { grep -E "FAIL|Error" "$WORK/t1" || tail -5 "$WORK/t1"; die "tool tests failed"; }
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t2" 2>&1 || { grep -E "FAIL|Error" "$WORK/t2" || tail -5 "$WORK/t2"; die "agent tests failed"; }
echo "  tools $(tail -1 "$WORK/t1" | tr -s ' ' | sed 's/^ //'); agent $(tail -1 "$WORK/t2")"

log "2. Ireland: data copy, Glue, AWS Context"
CTX_TENANTS=$(tenants_with context)
[ -n "$CTX_TENANTS" ] || die "no tenant has context true in tenants/"
python3 context/setup_context.py apply --tenants "${CTX_TENANTS// /,}" --region "$CTX_REGION" --home-region "$REGION" "${DRY[@]+"${DRY[@]}"}" || die "Ireland setup failed"
if [ "$DRY_RUN" = 0 ] && [ "$SKIP_WAIT" = 0 ]; then
  python3 context/setup_context.py wait --tenants "${CTX_TENANTS// /,}" --region "$CTX_REGION" --home-region "$REGION" || die "the graphs did not fill (see above)"
fi

log "3. Stockholm: the ask_context tool"
CTX_BUCKET="${CTX_BUCKET_PREFIX}-${ACCOUNT}-${CTX_REGION}"
# One Agent Context per tenant with context true in tenants/<id>/tenant.json (stage F02).
CMAP=""; ARNS=""
for t in $CTX_TENANTS; do
  if [ "$DRY_RUN" = 1 ]; then ac="(${t} agent context)"; arn="*"
  else
    ac=$(get_param "context/${t}/agent_context_id"); arn=$(get_param "context/${t}/agent_context_arn")
    [ -n "$ac" ] && [ -n "$arn" ] || die "agent context ID missing under /BPADemo/context/${t}"
  fi
  CMAP="${CMAP:+${CMAP},}\"${t}\":\"${ac}\""; ARNS="${ARNS:+${ARNS},}\"${arn}\""
done
CMAP="{${CMAP}}"
TRUST="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"lambda.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
POLICY=$(cat <<EOF
{"Version":"2012-10-17","Statement":[
 {"Sid":"OwnLogsOnly","Effect":"Allow","Action":["logs:CreateLogStream","logs:PutLogEvents"],
  "Resource":"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/${FN_NAME}:*"},
 {"Sid":"TheTenantAgentContextsOnly","Effect":"Allow","Action":["context:AgenticRetrieve","context:SearchAgentContext",
  "context:TraverseAgentContext","context:ExecuteSql","context:GetAgentContext"],"Resource":[${ARNS}]},
 {"Sid":"ReadTheIrelandCopyOnly","Effect":"Allow","Action":["glue:GetDatabase","glue:GetTable","glue:GetTables",
  "glue:GetPartition","glue:GetPartitions"],"Resource":["arn:aws:glue:${CTX_REGION}:${ACCOUNT}:catalog",
  "arn:aws:glue:${CTX_REGION}:${ACCOUNT}:database/${CTX_GLUE_PREFIX}*","arn:aws:glue:${CTX_REGION}:${ACCOUNT}:table/${CTX_GLUE_PREFIX}*/*"]},
 {"Sid":"ReadTheIrelandObjects","Effect":"Allow","Action":["s3:GetObject"],"Resource":"arn:aws:s3:::${CTX_BUCKET}/*"},
 {"Sid":"ListTheIrelandBucket","Effect":"Allow","Action":["s3:ListBucket","s3:GetBucketLocation"],"Resource":"arn:aws:s3:::${CTX_BUCKET}"}]}
EOF
)
NEW_ROLE=0
if aws iam get-role --role-name "$FN_ROLE" >/dev/null 2>&1; then ok "role ${FN_ROLE} exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$FN_ROLE" --assume-role-policy-document "$TRUST" \
    --description "BPADemo stage 13: ask_context tool" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role ${FN_ROLE} created"
fi
run aws iam put-role-policy --role-name "$FN_ROLE" --policy-name "${PREFIX}-AskContext-Access" --policy-document "$POLICY"
created "permissions: own logs; AWS Context on the two Agent Contexts; read the Ireland copy"
ensure_log_group "/aws/lambda/${FN_NAME}"
ENV="{\"Variables\":{\"TOOL\":\"ask_context\",\"ALLOW_DIRECT_CALLS\":\"0\",\"CONTEXT_REGION\":\"${CTX_REGION}\",\"CONTEXT_MAP\":$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1]))' "$CMAP"),\"CONTEXT_MAX_ITERATIONS\":\"3\"}}"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] package tools/app.py with boto3 (AWS Context) and create or update ${FN_NAME} (arm64, 256 MB, 60 s)"
else
  PKG="$WORK/askcontext.zip"; mkdir -p "$WORK/pkg"
  pip3 install --quiet --target "$WORK/pkg" "boto3>=1.44" 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true
  cp tools/app.py "$WORK/pkg/"; (cd "$WORK/pkg" && find . -name "__pycache__" -prune -exec rm -rf {} + && zip -q -r -X "$PKG" .)
  if aws lambda get-function --function-name "$FN_NAME" >/dev/null 2>&1; then
    aws lambda update-function-code --function-name "$FN_NAME" --zip-file "fileb://${PKG}" >/dev/null
    aws lambda wait function-updated-v2 --function-name "$FN_NAME"
    aws lambda update-function-configuration --function-name "$FN_NAME" --environment "$ENV" --timeout 60 >/dev/null
    aws lambda wait function-updated-v2 --function-name "$FN_NAME"; ok "${FN_NAME} updated"
  else
    [ "$NEW_ROLE" = 1 ] && { echo "  waiting 15 s for the new role"; sleep 15; }
    for try in 1 2 3 4 5; do
      aws lambda create-function --function-name "$FN_NAME" --runtime python3.12 --architectures arm64 \
        --role "arn:aws:iam::${ACCOUNT}:role/${FN_ROLE}" --handler app.handler --zip-file "fileb://${PKG}" --memory-size 256 \
        --timeout 60 --environment "$ENV" --description "BPADemo tool: ask_context (AWS Context, ${CTX_REGION})" \
        --tags "Project=${TAG_PROJECT},Stage=${STAGE}" >/dev/null 2>"$WORK/fn.err" && break
      [ "$try" = 5 ] && die "could not create ${FN_NAME}: $(cat "$WORK/fn.err")"
      echo "  role not usable yet (attempt ${try}); retrying in 10 s"; sleep 10
    done
    aws lambda wait function-active-v2 --function-name "$FN_NAME"; ok "${FN_NAME} created"
  fi
fi

log "4. Gateway target AskContext (tenant header forwarded, as for the other tools)"
python3 - "$GW_ID" "$REGION" "$ACCOUNT" "$FN_NAME" "$TENANT_HEADER" "$DRY_RUN" <<'PY' || die "gateway target failed"
import json, sys, time, boto3
gid, region, acct, fn, header, dry = sys.argv[1:7]
c = boto3.client("bedrock-agentcore-control", region_name=region)
s = json.load(open("gateway/tool_schemas.json"))["AskContext"]
tcfg = dict(description="BPADemo tool ask_context (AWS Context, Ireland)",
            targetConfiguration={"mcp": {"lambda": {"lambdaArn": f"arn:aws:lambda:{region}:{acct}:function:{fn}",
                                                    "toolSchema": {"inlinePayload": [s]}}}},
            credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}],
            metadataConfiguration={"allowedRequestHeaders": [header]})
have = {t["name"]: t["targetId"] for p in c.get_paginator("list_gateway_targets").paginate(gatewayIdentifier=gid) for t in p["items"]}
if dry == "1":
    print(f"  [dry-run] {'update' if 'AskContext' in have else 'create'} target AskContext -> Lambda {fn}, forwards {header}"); sys.exit(0)
if "AskContext" in have:
    tid = have["AskContext"]; c.update_gateway_target(gatewayIdentifier=gid, targetId=tid, name="AskContext", **tcfg); verb = "updated"
else:
    tid = c.create_gateway_target(gatewayIdentifier=gid, name="AskContext", **tcfg)["targetId"]; verb = "created"
for _ in range(60):
    st = c.get_gateway_target(gatewayIdentifier=gid, targetId=tid)["status"]
    if st == "READY": break
    if "FAIL" in st: sys.exit(f"target status {st}")
    time.sleep(5)
print(f"  OK      target AskContext {verb} (tool AskContext___ask_context)")
PY

log "5. New agent version on endpoint 'live' (prompt $(sed -n 's/^PROMPT_VERSION:[[:space:]]*//p' agent/prompts/system.md | head -1))"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ./stages/07_runtime.sh --deploy-only"
else
  ./stages/07_runtime.sh --deploy-only > "$WORK/s07.out" 2>&1 || { tail -30 "$WORK/s07.out"; die "agent redeploy failed"; }
  grep -E "OK|Deployed" "$WORK/s07.out" | grep -v parameter | tail -3
fi

log "6. Checks against the live system"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] Alpha answer via the gateway; Beta sees none of Alpha's data; direct call refused; the agent picks ask_context; pricing question unchanged"
else
  echo "  waiting 20 s for the new agent version to take traffic"; sleep 20
  python3 context/stage13_checks.py --url "$GW_URL" --pool "$POOL_ID" --client "$CLIENT_ID" --runtime-arn "$RUNTIME_ARN" \
    --region "$REGION" --data ./data || die "checks failed; roll back with ./stages/13_context.sh --rollback"
fi
rm -rf "$WORK"
log "Done. AWS Context is in the demo: ask the agent what a MAP breach is, or how a seller's listings and authorisations relate."
