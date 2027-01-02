#!/usr/bin/env bash
# Stage 07 (plan 3.4): the agent on AgentCore Runtime, monitoring, alarms and the runbook.
# Creates (tagged Project=BPADemo, Stage=07):
#   S3 object   s3://<data bucket>/runtime/<code version>/package.zip (agent code + Linux arm64 libraries)
#   IAM role    BPADemo-Agent-Role: the three models, the guardrail, its own logs, BPADemo/Agent metrics only
#               (no Lambda, no data: tools only through the gateway, with the caller's token)
#   Runtime     BPADemo_Agent (Python 3.13, direct code deployment), Cognito sign-in (BPADemo app client only),
#               endpoint "live" pinned to the new version (rollback: point it at the previous one)
#   SNS         BPADemo-Alerts, with an email subscription that you confirm from your inbox
#   CloudWatch  dashboard BPADemo-Dashboard; alarms BPADemo-Alarm-Errors, -Throttles, -JudgeFails, -Latency
#   Parameters  /BPADemo/agent/*
# Then switches direct tool calls off (the tools answer only through the gateway) and re-checks the gateway.
# Well-Architected fixes: 3 fallback on the Runtime, 4 Runtime versions for rollback, 6 the judge, 7 dashboard
#   and alarms, 8 tokens and seconds per request. docs/runbook.md covers the alarms and rollback.
# Model calls: about six requests (Nova Pro, Claude Haiku as the judge), well under $0.25.
# Usage: ALERT_EMAIL=you@example.com ./stages/07_runtime.sh [--dry-run] [--deploy-only]
#   --deploy-only  package and deploy a new agent version only (used by stage 08); skips steps 4 and 6-8
DEPLOY_ONLY=0; ARGS=()
for x in "$@"; do case "$x" in --deploy-only) DEPLOY_ONLY=1;; *) ARGS+=("$x");; esac; done
STAGE=07; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
for p in gateway/url identity/user_pool_id identity/client_id guardrail/id; do
  [ -n "$(get_param "$p")" ] || die "an earlier stage has not run: /BPADemo/${p} is missing"
done
[ "$DEPLOY_ONLY" = 1 ] || [ -n "${ALERT_EMAIL:-}" ] || die "set ALERT_EMAIL to the address that should receive alarm emails"
GATEWAY_URL=$(get_param gateway/url); POOL_ID=$(get_param identity/user_pool_id); CLIENT_ID=$(get_param identity/client_id)
GID=$(get_param guardrail/id); GVER=$(get_param guardrail/version); DISCOVERY=$(get_param identity/discovery_url)
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)
WORK=$(mktemp -d)
ENDPOINT=live
MODELS_FM=$(for m in "$MODEL_PRIMARY" "$MODEL_FALLBACK" "$MODEL_JUDGE"; do printf '"arn:aws:bedrock:*::foundation-model/%s",' "${m#eu.}"; done)
MODELS_IP=$(for m in "$MODEL_PRIMARY" "$MODEL_FALLBACK" "$MODEL_JUDGE"; do printf '"arn:aws:bedrock:%s:%s:inference-profile/%s",' "$REGION" "$ACCOUNT" "$m"; done)

log "1. Offline tests (no AWS, no model)"
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t1" 2>&1 || { grep FAIL "$WORK/t1"; die "tool tests failed"; }
python3 gateway/test_interceptor.py > "$WORK/t2" 2>&1 || { cat "$WORK/t2"; die "interceptor tests failed"; }
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t3" 2>&1 || { grep FAIL "$WORK/t3"; die "agent tests failed"; }
echo "  tools $(tail -1 "$WORK/t1" | tr -s ' ' | sed 's/^ //'); interceptor $(tail -1 "$WORK/t2" | tr -s ' ' | sed 's/^ //'); agent $(tail -1 "$WORK/t3")"

log "2. Package the agent (code + Linux arm64 libraries) and upload it"
PV=$(sed -n 's/^PROMPT_VERSION:[[:space:]]*//p' agent/prompts/system.md | head -1)
mkdir -p "$WORK/pkg"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] pip install the arm64 libraries in agent/runtime_requirements.txt, add the agent code, zip, upload to S3"; CODE_VERSION="(new)"
else
  pip3 install --quiet --platform manylinux2014_aarch64 --python-version 3.13 --implementation cp --only-binary=:all: \
    --target "$WORK/pkg" -r agent/runtime_requirements.txt 2>&1 | grep -v -i "warning\|notice\|dependency resolver\|requires\|incompatible" || true
  cp agent/bpa_agent.py agent/runtime_app.py "$WORK/pkg/"; mkdir -p "$WORK/pkg/prompts"; cp agent/prompts/system.md "$WORK/pkg/prompts/"
  CODE_VERSION=$(cat agent/bpa_agent.py agent/runtime_app.py agent/prompts/system.md agent/runtime_requirements.txt | sha256sum | cut -c1-12)
  (cd "$WORK/pkg" && find . -name "__pycache__" -prune -exec rm -rf {} + && zip -q -r -X "$WORK/package.zip" .)
  SIZE=$(du -m "$WORK/package.zip" | cut -f1)
  [ "$SIZE" -lt 250 ] || die "package is ${SIZE} MB; the Runtime limit is 250 MB"
  KEY="runtime/${CODE_VERSION}/package.zip"
  aws s3 cp "$WORK/package.zip" "s3://${DATA_BUCKET}/${KEY}" --only-show-errors
  ok "package ${CODE_VERSION} (${SIZE} MB, prompt ${PV}) uploaded to s3://${DATA_BUCKET}/${KEY}"
fi

log "3. Agent role ${AGENT_ROLE}"
TRUST="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"bedrock-agentcore.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"},\"ArnLike\":{\"aws:SourceArn\":\"arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:*\"}}}]}"
POLICY=$(cat <<EOF
{"Version":"2012-10-17","Statement":[
 {"Sid":"TheThreeModelsOnly","Effect":"Allow","Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"],
  "Resource":[${MODELS_IP}${MODELS_FM%,}]},
 {"Sid":"TheGuardrail","Effect":"Allow","Action":"bedrock:ApplyGuardrail","Resource":"arn:aws:bedrock:${REGION}:${ACCOUNT}:guardrail/${GID}"},
 {"Sid":"ItsCode","Effect":"Allow","Action":"s3:GetObject","Resource":"arn:aws:s3:::${DATA_BUCKET}/runtime/*"},
 {"Sid":"OwnLogs","Effect":"Allow","Action":["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents","logs:DescribeLogStreams","logs:DescribeLogGroups"],
  "Resource":["arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/bedrock-agentcore/runtimes/*","arn:aws:logs:${REGION}:${ACCOUNT}:log-group:*"]},
 {"Sid":"ItsMetricsOnly","Effect":"Allow","Action":"cloudwatch:PutMetricData","Resource":"*",
  "Condition":{"StringEquals":{"cloudwatch:namespace":"BPADemo/Agent"}}},
 {"Sid":"ReadTheKillSwitch","Effect":"Allow","Action":"dynamodb:GetItem","Resource":"arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${TABLE_SETTINGS}"},
 {"Sid":"Traces","Effect":"Allow","Action":["xray:PutTraceSegments","xray:PutTelemetryRecords"],"Resource":"*"},
 {"Sid":"RuntimeIdentity","Effect":"Allow","Action":["bedrock-agentcore:GetWorkloadAccessToken","bedrock-agentcore:GetWorkloadAccessTokenForJWT","bedrock-agentcore:GetWorkloadAccessTokenForUserId"],
  "Resource":["arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:workload-identity-directory/default","arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:workload-identity-directory/default/workload-identity/${RUNTIME_NAME}-*"]}]}
EOF
)
NEW_ROLE=0
if aws iam get-role --role-name "$AGENT_ROLE" >/dev/null 2>&1; then ok "role exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$AGENT_ROLE" --assume-role-policy-document "$TRUST" \
    --description "BPADemo stage 07: the agent on AgentCore Runtime" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role created"
fi
run aws iam put-role-policy --role-name "$AGENT_ROLE" --policy-name "${PREFIX}-Agent-Access" --policy-document "$POLICY"
created "permissions: Nova Pro, Claude Haiku, guardrail ${GID}, own logs and metrics; no Lambda or data access"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role"; sleep 15; }

log "4. Alerts topic ${ALERT_TOPIC} (email to ${ALERT_EMAIL:-unchanged})"
TOPIC_ARN="arn:aws:sns:${REGION}:${ACCOUNT}:${ALERT_TOPIC}"
if [ "$DEPLOY_ONLY" = 1 ]; then echo "  skipped (--deploy-only)"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create topic ${ALERT_TOPIC}, subscribe ${ALERT_EMAIL} (you confirm from the email)"
else
  # shellcheck disable=SC2046
  aws sns create-topic --name "$ALERT_TOPIC" --tags $(tags_kv) --query TopicArn --output text >/dev/null
  if aws sns list-subscriptions-by-topic --topic-arn "$TOPIC_ARN" --query "Subscriptions[?Endpoint=='${ALERT_EMAIL}'] | length(@)" --output text | grep -q '^0$'; then
    aws sns subscribe --topic-arn "$TOPIC_ARN" --protocol email --notification-endpoint "$ALERT_EMAIL" >/dev/null
    created "subscription requested: open the email from AWS Notifications and click Confirm subscription"
  else ok "subscription for ${ALERT_EMAIL} exists"; fi
fi

log "4b. Kill switch table ${TABLE_SETTINGS} (the agent stops when it cannot read the switch)"
# Stage 08 owns this table; on a fresh environment it does not exist yet when the agent first starts, and the
# agent would answer every request with "paused". Create it here with the switch off, exactly as stage 08 does.
if aws dynamodb describe-table --table-name "$TABLE_SETTINGS" >/dev/null 2>&1; then ok "table ${TABLE_SETTINGS} exists"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create table ${TABLE_SETTINGS} (on demand, point-in-time recovery) with ${KILL_SWITCH_KEY} off"
else
  # shellcheck disable=SC2046
  aws dynamodb create-table --table-name "$TABLE_SETTINGS" --billing-mode PAY_PER_REQUEST --key-schema AttributeName=setting,KeyType=HASH \
    --attribute-definitions AttributeName=setting,AttributeType=S --tags $(tags_kv) >/dev/null
  aws dynamodb wait table-exists --table-name "$TABLE_SETTINGS"
  aws dynamodb update-continuous-backups --table-name "$TABLE_SETTINGS" --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true >/dev/null
  aws dynamodb put-item --table-name "$TABLE_SETTINGS" --condition-expression "attribute_not_exists(setting)" \
    --item "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"},\"on\":{\"BOOL\":false},\"by\":{\"S\":\"stage 07\"},\"at\":{\"S\":\"$(date -u +%FT%TZ)\"}}" >/dev/null 2>&1 || true
  created "table ${TABLE_SETTINGS} with the kill switch off (stage 08 keeps it)"
fi

log "5. Runtime ${RUNTIME_NAME} (endpoint '${ENDPOINT}')"
ENV_JSON=$(python3 -c 'import json,sys; print(json.dumps(dict(zip(sys.argv[1::2], sys.argv[2::2]))))' \
  GATEWAY_URL "$GATEWAY_URL" GUARDRAIL_ID "$GID" GUARDRAIL_VERSION "$GVER" MODEL_PRIMARY "$MODEL_PRIMARY" \
  MODEL_FALLBACK "$MODEL_FALLBACK" MODEL_JUDGE "$MODEL_JUDGE" AGENT_NAME "$RUNTIME_NAME" CODE_VERSION "${CODE_VERSION}" \
  TABLE_SETTINGS "$TABLE_SETTINGS")
python3 agent/setup_runtime.py --name "$RUNTIME_NAME" --role-arn "arn:aws:iam::${ACCOUNT}:role/${AGENT_ROLE}" \
  --bucket "$DATA_BUCKET" --key "${KEY:-runtime/new/package.zip}" --discovery-url "$DISCOVERY" --client-id "$CLIENT_ID" \
  --region "$REGION" --env-json "$ENV_JSON" --tags-json "$(tags_map)" --endpoint "$ENDPOINT" \
  --description "BPADemo agent, code ${CODE_VERSION}, prompt ${PV}" "${DRY[@]+"${DRY[@]}"}" > "$WORK/rt.out" || die "runtime setup failed (see above)"
grep -v "=" "$WORK/rt.out" || true
if [ "$DRY_RUN" = 0 ]; then
  # shellcheck disable=SC1090
  source <(grep -E '^(RUNTIME_ID|RUNTIME_ARN|RUNTIME_VERSION|PREVIOUS_VERSION)=' "$WORK/rt.out")
  put_param agent/runtime_id "$RUNTIME_ID"; put_param agent/runtime_arn "$RUNTIME_ARN"
  put_param agent/runtime_version "$RUNTIME_VERSION"; put_param agent/endpoint "$ENDPOINT"
  [ -n "$PREVIOUS_VERSION" ] && put_param agent/previous_version "$PREVIOUS_VERSION"
  put_param agent/code_version "$CODE_VERSION"; put_param "$PROMPT_VERSION_PARAM" "$PV"
  for g in "/aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-${ENDPOINT}" "/aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-DEFAULT"; do
    ensure_log_group "$g"; done
fi

if [ "$DEPLOY_ONLY" = 1 ]; then
  rm -rf "$WORK"; log "Deployed version ${RUNTIME_VERSION:-(dry run)} to endpoint '${ENDPOINT}' (checks, alarms and dashboard unchanged)"; exit 0
fi

log "6. Checks on the Runtime (real tokens over HTTPS; about six model requests)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] no token; Alpha question and triage with the judge; Alpha asks about Beta; Beta asks about Alpha; no-brand-owner user"
else
  sleep 20
  LATENCY_ANSWER_SECONDS="$LATENCY_ANSWER_SECONDS" EXPECTED_PROMPT_VERSION="$PV" python3 agent/stage07_checks.py --arn "$RUNTIME_ARN" --qualifier "$ENDPOINT" \
    --pool "$POOL_ID" --client "$CLIENT_ID" --region "$REGION" \
    || die "a Runtime check failed; logs: aws logs tail /aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-${ENDPOINT} --since 15m"
fi

log "7. Switch direct tool calls off (tools answer only through the gateway), then re-check the gateway"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ALLOW_DIRECT_CALLS=0 ./stages/04_tools.sh, then gateway/stage06_checks.py"
else
  ALLOW_DIRECT_CALLS=0 ./stages/04_tools.sh > "$WORK/s04.out" 2>&1 || { cat "$WORK/s04.out"; die "switching direct calls off failed"; }
  grep -E "switched off|STOPPED" "$WORK/s04.out" | sed 's/^ */  /'
  python3 gateway/stage06_checks.py --url "$GATEWAY_URL" --pool "$POOL_ID" --client "$CLIENT_ID" --region "$REGION" > "$WORK/g.out" 2>&1 \
    || { cat "$WORK/g.out"; die "the gateway checks failed after switching direct calls off"; }
  ok "gateway still answers: $(tail -1 "$WORK/g.out" | sed 's/^ *//')"
fi

log "8. Dashboard ${DASHBOARD} and alarms (fix 7)"
D="\"Agent\",\"${RUNTIME_NAME}\""
M() { printf '["BPADemo/Agent","%s",%s,{"stat":"%s","label":"%s"}]' "$1" "$D" "$2" "${3:-$1}"; }
L() { local out="" f; for f in SearchListings PriceHistory BuyboxHistory SellerAuthorisation SellerProfile SearchEvidence; do
  out+="[\"AWS/Lambda\",\"$1\",\"FunctionName\",\"${TOOL_FN_PREFIX}${f}\",{\"stat\":\"$2\",\"label\":\"${f}\"}],"; done; echo "${out%,}"; }
BODY=$(cat <<EOF
{"widgets":[
 {"type":"text","x":0,"y":0,"width":24,"height":2,"properties":{"markdown":"## BPADemo agent\nRuntime **${RUNTIME_NAME}**, endpoint **${ENDPOINT}**. Alarms email **${ALERT_TOPIC}**. What to do: docs/runbook.md in the BPADemo folder."}},
 {"type":"metric","x":0,"y":2,"width":8,"height":6,"properties":{"title":"Answer time (s): target ${LATENCY_ANSWER_SECONDS}","region":"${REGION}","period":300,"view":"timeSeries",
   "metrics":[$(M AnswerSeconds p50 p50),$(M AnswerSeconds p90 p90)],"annotations":{"horizontal":[{"value":${LATENCY_ANSWER_SECONDS},"label":"target"}]}}},
 {"type":"metric","x":8,"y":2,"width":8,"height":6,"properties":{"title":"Requests and problems","region":"${REGION}","period":300,"stat":"Sum","view":"timeSeries",
   "metrics":[$(M Requests Sum),$(M Errors Sum),$(M Fallbacks Sum "Fallbacks (Nova failed)"),$(M JudgeFails Sum),$(M GuardrailInterventions Sum "Guardrail"),$(M ToolErrors Sum "Tool errors or refusals")]}},
 {"type":"metric","x":16,"y":2,"width":8,"height":6,"properties":{"title":"Tokens (cost driver, fix 8)","region":"${REGION}","period":300,"view":"timeSeries",
   "metrics":[$(M InputTokens Sum "Input tokens"),$(M OutputTokens Sum "Output tokens")]}},
 {"type":"metric","x":0,"y":8,"width":12,"height":6,"properties":{"title":"Tool time (ms, p90)","region":"${REGION}","period":300,"view":"timeSeries","metrics":[$(L Duration p90)]}},
 {"type":"metric","x":12,"y":8,"width":12,"height":6,"properties":{"title":"Tool calls","region":"${REGION}","period":300,"view":"timeSeries","metrics":[$(L Invocations Sum)]}},
 {"type":"metric","x":0,"y":14,"width":12,"height":5,"properties":{"title":"Interceptor (tenant from token)","region":"${REGION}","period":300,"stat":"Sum","view":"timeSeries",
   "metrics":[["AWS/Lambda","Invocations","FunctionName","${INTERCEPTOR_FN}"],["AWS/Lambda","Errors","FunctionName","${INTERCEPTOR_FN}"]]}},
 {"type":"alarm","x":12,"y":14,"width":12,"height":5,"properties":{"title":"Alarms","alarms":[
   "arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:${ALARM_PREFIX}Errors","arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:${ALARM_PREFIX}Throttles",
   "arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:${ALARM_PREFIX}JudgeFails","arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:${ALARM_PREFIX}Latency"]}}]}
EOF
)
echo "$BODY" | python3 -c "import json,sys; json.load(sys.stdin)" || die "dashboard JSON is not valid"
run aws cloudwatch put-dashboard --dashboard-name "$DASHBOARD" --dashboard-body "$BODY" >/dev/null
created "dashboard ${DASHBOARD}"
alarm() {  # alarm <suffix> <metric> <statistic|pNN> <period> <threshold> <description>
  local stat=(--statistic "$3"); [[ "$3" == p* ]] && stat=(--extended-statistic "$3")
  # shellcheck disable=SC2046
  run aws cloudwatch put-metric-alarm --alarm-name "${ALARM_PREFIX}$1" --alarm-description "BPADemo: $6 See docs/runbook.md." \
    --namespace BPADemo/Agent --metric-name "$2" --dimensions "Name=Agent,Value=${RUNTIME_NAME}" "${stat[@]}" \
    --period "$4" --evaluation-periods 1 --threshold "$5" --comparison-operator GreaterThanOrEqualToThreshold \
    --treat-missing-data notBreaching --alarm-actions "$TOPIC_ARN" --ok-actions "$TOPIC_ARN" --tags $(tags_kv)
  created "alarm ${ALARM_PREFIX}$1"
}
alarm Errors Errors Sum 300 1 "a request failed with no answer."
alarm Throttles Fallbacks Sum 300 1 "Nova Pro failed or was throttled, so Claude Haiku answered."
alarm JudgeFails JudgeFails Sum 3600 2 "the judge disagreed with two or more triage verdicts in an hour."
alarm Latency AnswerSeconds p90 900 "$LATENCY_ANSWER_SECONDS" "the slowest 10% of answers took ${LATENCY_ANSWER_SECONDS} s or more."
apply_log_retention
rm -rf "$WORK"
log "Done. Ask the agent on the Runtime:  python3 agent/stage07_checks.py ...  or wait for the chat UI in stage 09."
echo "  Runbook: docs/runbook.md. Next: ./stages/08_approval.sh"
