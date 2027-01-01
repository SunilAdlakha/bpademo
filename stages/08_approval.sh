#!/usr/bin/env bash
# Stage 08 (plan 4): draft notices, human approval, audit log and kill switch.
# Creates (tagged Project=BPADemo, Stage=08):
#   DynamoDB    BPADemo-Drafts, BPADemo-Approvals, BPADemo-Settings (holds the kill switch, off)
#   S3          audit bucket bpademo-audit-<account>-<region>: versioned, Object Lock in governance mode for
#               AUDIT_RETENTION_DAYS, public access blocked, HTTPS only
#   Lambda      BPADemo-Tool-DraftNotice (behind the gateway, hidden from the model), BPADemo-ApprovalSteps,
#               BPADemo-ApproveNotice (the chat UI's API calls it in stage 09), each with its own role
#   Workflow    Step Functions BPADemo-ApprovalFlow + role BPADemo-Approval-Role (errors logged)
#   Gateway     target DraftNotice (forwards tenant and requester); interceptor updated to pass the requester
#   Cognito     test approvers bpademo-approver-alpha and -beta (no MFA: they can reject, not approve)
#   Agent       a new Runtime version (kill switch; drafts made by code after triage), via stage 07 --deploy-only
#   Parameters  /BPADemo/approval/*
# Well-Architected fixes: 5 audit log with Object Lock, 6 idempotent drafts, Catch on every step, judge confidence
#   on the draft; 10 MFA required to approve. scripts/kill_switch.sh turns the switch on and off.
# Model calls: one triage with the judge (a few cents). Nothing is ever sent to a seller or marketplace.
# Usage: ./stages/08_approval.sh [--dry-run]
STAGE=08; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
for p in agent/runtime_arn gateway/url identity/user_pool_id tools/role_arn; do
  [ -n "$(get_param "$p")" ] || die "an earlier stage has not run: /BPADemo/${p} is missing"
done
POOL_ID=$(get_param identity/user_pool_id); CLIENT_ID=$(get_param identity/client_id); GATEWAY_URL=$(get_param gateway/url)
RUNTIME_ARN=$(get_param agent/runtime_arn); KB_ID=$(get_param rag/kb_id); DISCOVERY=$(get_param identity/discovery_url)
SM_ARN="arn:aws:states:${REGION}:${ACCOUNT}:stateMachine:${STATE_MACHINE}"
L="arn:aws:lambda:${REGION}:${ACCOUNT}:function"
T="arn:aws:dynamodb:${REGION}:${ACCOUNT}:table"
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)
WORK=$(mktemp -d)

log "1. Offline tests (no AWS, no model)"
python3 -c "import moto, joserfc" 2>/dev/null || pip3 install --quiet moto joserfc 2>&1 | grep -v -i "warning\|notice\|dependency resolver\|requires\|incompatible" || true
python3 approval/test_offline.py --data ./data --parquet ./parquet > "$WORK/t1" 2>&1 || { grep -E "FAIL|Error" "$WORK/t1"; die "approval tests failed"; }
python3 gateway/test_interceptor.py > "$WORK/t2" 2>&1 || { cat "$WORK/t2"; die "interceptor tests failed"; }
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t3" 2>&1 || { grep FAIL "$WORK/t3"; die "tool tests failed"; }
echo "  approval $(tail -1 "$WORK/t1" | sed 's/^ *//'); interceptor $(tail -1 "$WORK/t2" | sed 's/^ *//'); tools $(tail -1 "$WORK/t3" | sed 's/^ *//')"

log "2. Tables"
table() {  # table <name> <hash key> [range key]
  if aws dynamodb describe-table --table-name "$1" >/dev/null 2>&1; then ok "table $1 exists"; return; fi
  local keys="AttributeName=$2,KeyType=HASH" attrs="AttributeName=$2,AttributeType=S"
  [ -n "${3:-}" ] && keys+=" AttributeName=$3,KeyType=RANGE" && attrs+=" AttributeName=$3,AttributeType=S"
  # shellcheck disable=SC2086,SC2046
  run aws dynamodb create-table --table-name "$1" --billing-mode PAY_PER_REQUEST --key-schema $keys \
    --attribute-definitions $attrs --tags $(tags_kv) >/dev/null
  [ "$DRY_RUN" = 1 ] || { aws dynamodb wait table-exists --table-name "$1"
    aws dynamodb update-continuous-backups --table-name "$1" --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true >/dev/null; }
  created "table $1 (on demand, point-in-time recovery)"
}
table "$TABLE_DRAFTS" tenant_id draft_id
table "$TABLE_APPROVALS" draft_key
table "$TABLE_SETTINGS" setting
if [ "$DRY_RUN" = 0 ]; then
  aws dynamodb put-item --table-name "$TABLE_SETTINGS" --condition-expression "attribute_not_exists(setting)" \
    --item "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"},\"on\":{\"BOOL\":false},\"by\":{\"S\":\"stage 08\"},\"at\":{\"S\":\"$(date -u +%FT%TZ)\"}}" 2>/dev/null \
    && ok "kill switch created: off" || ok "kill switch exists: $(aws dynamodb get-item --table-name "$TABLE_SETTINGS" --key "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"}}" --query 'Item.on.BOOL' --output text | sed 's/True/ON/;s/False/off/')"
fi

log "3. Audit bucket ${AUDIT_BUCKET} (Object Lock, governance mode, ${AUDIT_RETENTION_DAYS} days)"
if aws s3api head-bucket --bucket "$AUDIT_BUCKET" 2>/dev/null; then ok "bucket exists"
else
  run aws s3api create-bucket --bucket "$AUDIT_BUCKET" --region "$REGION" --create-bucket-configuration "LocationConstraint=${REGION}" \
    --object-lock-enabled-for-bucket >/dev/null
  created "bucket created with Object Lock (versioning on)"
fi
run aws s3api put-public-access-block --bucket "$AUDIT_BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
run aws s3api put-object-lock-configuration --bucket "$AUDIT_BUCKET" --object-lock-configuration \
  "{\"ObjectLockEnabled\":\"Enabled\",\"Rule\":{\"DefaultRetention\":{\"Mode\":\"GOVERNANCE\",\"Days\":${AUDIT_RETENTION_DAYS}}}}"
run aws s3api put-bucket-policy --bucket "$AUDIT_BUCKET" --policy \
  "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"HttpsOnly\",\"Effect\":\"Deny\",\"Principal\":\"*\",\"Action\":\"s3:*\",\"Resource\":[\"arn:aws:s3:::${AUDIT_BUCKET}\",\"arn:aws:s3:::${AUDIT_BUCKET}/*\"],\"Condition\":{\"Bool\":{\"aws:SecureTransport\":\"false\"}}}]}"
# shellcheck disable=SC2046
run aws s3api put-bucket-tagging --bucket "$AUDIT_BUCKET" --tagging "TagSet=[{Key=Project,Value=${TAG_PROJECT}},{Key=Stage,Value=${STAGE}}]"
created "public access blocked, HTTPS only, every new record locked for ${AUDIT_RETENTION_DAYS} days"

log "4. Roles (one per function, least privilege)"
TRUST_L="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"lambda.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
TRUST_S="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"states.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
logs_for() { printf '{"Effect":"Allow","Action":["logs:CreateLogStream","logs:PutLogEvents"],"Resource":"arn:aws:logs:%s:%s:log-group:/aws/lambda/%s:*"}' "$REGION" "$ACCOUNT" "$1"; }
NEW_ROLES=0
role() {  # role <name> <trust> <policy json> <description>
  if ! aws iam get-role --role-name "$1" >/dev/null 2>&1; then
    # shellcheck disable=SC2046
    run aws iam create-role --role-name "$1" --assume-role-policy-document "$2" --description "BPADemo stage 08: $4" --tags $(tags_kv) >/dev/null
    NEW_ROLES=1; created "role $1 created"
  fi
  run aws iam put-role-policy --role-name "$1" --policy-name "${1}-Access" --policy-document "$3"
  created "role $1: $4"
}
# draft_notice: the tools' read access (to check the seller's listings) plus its own writes
TOOLS_POLICY='{"Version":"2012-10-17","Statement":[]}'
[ "$DRY_RUN" = 1 ] || TOOLS_POLICY=$(aws iam get-role-policy --role-name "$TOOLS_ROLE" --policy-name "${PREFIX}-Tools-Access" --query PolicyDocument --output json)
NOTICES_POLICY=$(python3 - "$TOOLS_POLICY" <<PY
import json, sys
p = json.loads(sys.argv[1])
keep = [s for s in p["Statement"] if s.get("Sid") not in ("OwnLogsOnly", "SearchTheEvidenceKBOnly", "EmbedTheSearchQuery")]
keep += [json.loads('$(logs_for "$DRAFT_FN")'),
  {"Sid": "OwnDrafts", "Effect": "Allow", "Action": ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"], "Resource": "${T}/${TABLE_DRAFTS}"},
  {"Sid": "ReadTheKillSwitch", "Effect": "Allow", "Action": "dynamodb:GetItem", "Resource": "${T}/${TABLE_SETTINGS}"},
  {"Sid": "StartTheApprovalFlow", "Effect": "Allow", "Action": "states:StartExecution", "Resource": "${SM_ARN}"}]
print(json.dumps({"Version": "2012-10-17", "Statement": keep}))
PY
)
role "$NOTICES_ROLE" "$TRUST_L" "$NOTICES_POLICY" "draft notices: read listings, write drafts, start the approval flow"
role "$STEPS_ROLE" "$TRUST_L" "{\"Version\":\"2012-10-17\",\"Statement\":[$(logs_for "$STEPS_FN"),
 {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:GetItem\",\"dynamodb:UpdateItem\"],\"Resource\":\"${T}/${TABLE_DRAFTS}\"},
 {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:PutItem\",\"dynamodb:UpdateItem\"],\"Resource\":\"${T}/${TABLE_APPROVALS}\"},
 {\"Effect\":\"Allow\",\"Action\":\"dynamodb:GetItem\",\"Resource\":\"${T}/${TABLE_SETTINGS}\"},
 {\"Effect\":\"Allow\",\"Action\":\"s3:PutObject\",\"Resource\":\"arn:aws:s3:::${AUDIT_BUCKET}/audit/*\"}]}" "workflow steps: drafts, approval tasks, audit records (write only)"
role "$APPROVE_ROLE" "$TRUST_L" "{\"Version\":\"2012-10-17\",\"Statement\":[$(logs_for "$APPROVE_FN"),
 {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:GetItem\",\"dynamodb:UpdateItem\"],\"Resource\":\"${T}/${TABLE_APPROVALS}\"},
 {\"Effect\":\"Allow\",\"Action\":\"dynamodb:GetItem\",\"Resource\":[\"${T}/${TABLE_DRAFTS}\",\"${T}/${TABLE_SETTINGS}\"]},
 {\"Effect\":\"Allow\",\"Action\":[\"states:SendTaskSuccess\",\"states:SendTaskFailure\"],\"Resource\":\"${SM_ARN}\"},
 {\"Effect\":\"Allow\",\"Action\":\"cognito-idp:AdminGetUser\",\"Resource\":\"arn:aws:cognito-idp:${REGION}:${ACCOUNT}:userpool/${POOL_ID}\"}]}" "decisions: check the approver, resume the flow"
role "$APPROVAL_ROLE" "$TRUST_S" "{\"Version\":\"2012-10-17\",\"Statement\":[
 {\"Effect\":\"Allow\",\"Action\":\"lambda:InvokeFunction\",\"Resource\":[\"${L}:${STEPS_FN}\",\"${L}:${STEPS_FN}:*\"]},
 {\"Effect\":\"Allow\",\"Action\":[\"logs:CreateLogDelivery\",\"logs:GetLogDelivery\",\"logs:UpdateLogDelivery\",\"logs:DeleteLogDelivery\",\"logs:ListLogDeliveries\",\"logs:PutResourcePolicy\",\"logs:DescribeResourcePolicies\",\"logs:DescribeLogGroups\"],\"Resource\":\"*\"}]}" "the workflow: call its step function, log errors"
[ "$NEW_ROLES" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new roles"; sleep 15; }

log "5. Functions"
deploy() {  # deploy <name> <role> <handler> <zip> <timeout> <env>
  local name="$1"
  ensure_log_group "/aws/lambda/${name}"
  if aws lambda get-function --function-name "$name" >/dev/null 2>&1; then
    run aws lambda update-function-code --function-name "$name" --zip-file "fileb://$4" >/dev/null
    [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
    run aws lambda update-function-configuration --function-name "$name" --environment "$6" --timeout "$5" >/dev/null
    [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
    created "${name} updated"
  elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create ${name} (python3.12, arm64, handler $3)"
  else
    for try in 1 2 3 4 5; do
      aws lambda create-function --function-name "$name" --runtime python3.12 --architectures arm64 --role "arn:aws:iam::${ACCOUNT}:role/$2" \
        --handler "$3" --zip-file "fileb://$4" --memory-size 256 --timeout "$5" --environment "$6" \
        --description "BPADemo stage 08" --tags "Project=${TAG_PROJECT},Stage=${STAGE}" >/dev/null 2>"$WORK/err" && break
      [ "$try" = 5 ] && die "could not create ${name}: $(cat "$WORK/err")"
      echo "  role not usable yet (attempt ${try}); retrying in 10 s"; sleep 10
    done
    aws lambda wait function-active-v2 --function-name "$name"; ok "${name} created"
  fi
}
tenant_cfg names-json > "$WORK/tenant_names.json"   # the name each tenant signs its notices with (stage F02)
(cd tools && zip -q "$WORK/notices.zip" app.py notices.py) && (cd "$WORK" && zip -q notices.zip tenant_names.json)
(cd approval && zip -q "$WORK/steps.zip" steps.py && zip -q "$WORK/approve.zip" approve.py)
TABLES="TABLE_DRAFTS=${TABLE_DRAFTS},TABLE_APPROVALS=${TABLE_APPROVALS},TABLE_SETTINGS=${TABLE_SETTINGS}"
deploy "$DRAFT_FN" "$NOTICES_ROLE" notices.handler "$WORK/notices.zip" 30 \
  "Variables={${TABLES},STATE_MACHINE_ARN=${SM_ARN},GLUE_DB=${GLUE_DB},ATHENA_WG=${ATHENA_WG},TOOL_MAX_ROWS=${TOOL_MAX_ROWS},TOOL_TIMEOUT_SECONDS=${TOOL_TIMEOUT_SECONDS},TOOL_MAX_RETRIES=${TOOL_MAX_RETRIES},ALLOW_DIRECT_CALLS=0}"
deploy "$STEPS_FN" "$STEPS_ROLE" steps.handler "$WORK/steps.zip" 30 "Variables={${TABLES},AUDIT_BUCKET=${AUDIT_BUCKET}}"
deploy "$APPROVE_FN" "$APPROVE_ROLE" approve.handler "$WORK/approve.zip" 15 \
  "Variables={${TABLES},USER_POOL_ID=${POOL_ID},APPROVER_GROUP=${APPROVER_GROUP},TENANT_GROUP_PREFIX=${TENANT_GROUP_PREFIX}}"

log "6. Approval workflow ${STATE_MACHINE}"
sed "s#\${STEPS_FN}#${L}:${STEPS_FN}#g" approval/flow.asl.json > "$WORK/flow.json"
ensure_log_group "/aws/vendedlogs/states/${STATE_MACHINE}"
LOGCFG="{\"level\":\"ERROR\",\"includeExecutionData\":false,\"destinations\":[{\"cloudWatchLogsLogGroup\":{\"logGroupArn\":\"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/vendedlogs/states/${STATE_MACHINE}:*\"}}]}"
if aws stepfunctions describe-state-machine --state-machine-arn "$SM_ARN" >/dev/null 2>&1; then
  run aws stepfunctions update-state-machine --state-machine-arn "$SM_ARN" --definition "file://$WORK/flow.json" \
    --role-arn "arn:aws:iam::${ACCOUNT}:role/${APPROVAL_ROLE}" --logging-configuration "$LOGCFG" >/dev/null
  created "workflow updated"
else
  # shellcheck disable=SC2046
  run aws stepfunctions create-state-machine --name "$STATE_MACHINE" --type STANDARD --definition "file://$WORK/flow.json" \
    --role-arn "arn:aws:iam::${ACCOUNT}:role/${APPROVAL_ROLE}" --logging-configuration "$LOGCFG" \
    --tags "key=Project,value=${TAG_PROJECT}" "key=Stage,value=${STAGE}" >/dev/null
  created "workflow created: kill switch -> wait for a person (up to 7 days) -> kill switch again -> approved or rejected; every step audited"
fi

log "7. Gateway: interceptor passes the requester; new target DraftNotice"
(cd gateway && zip -q "$WORK/interceptor.zip" interceptor.py)
run aws lambda update-function-code --function-name "$INTERCEPTOR_FN" --zip-file "fileb://$WORK/interceptor.zip" >/dev/null
[ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
run aws lambda update-function-configuration --function-name "$INTERCEPTOR_FN" \
  --environment "Variables={APP_CLIENT_ID=${CLIENT_ID},TENANT_GROUP_PREFIX=${TENANT_GROUP_PREFIX},TENANT_HEADER=${TENANT_HEADER},USER_HEADER=${USER_HEADER}}" >/dev/null
[ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
created "interceptor updated: sets ${TENANT_HEADER} and ${USER_HEADER} from the token"
python3 gateway/setup_gateway.py --name "$GATEWAY_NAME" --role-arn "arn:aws:iam::${ACCOUNT}:role/${GATEWAY_ROLE}" \
  --interceptor-arn "${L}:${INTERCEPTOR_FN}" --discovery-url "$DISCOVERY" --client-id "$CLIENT_ID" --fn-prefix "$TOOL_FN_PREFIX" \
  --account "$ACCOUNT" --region "$REGION" --header "$TENANT_HEADER" --user-header "$USER_HEADER" --only DraftNotice \
  --tags-json "$(tags_map)" "${DRY[@]+"${DRY[@]}"}" > "$WORK/gw.out" || die "gateway update failed"
grep -v "=" "$WORK/gw.out" || true

log "8. Test approvers (BPADemo-Approvers, no MFA: they can reject but not approve)"
for t in $TENANT_IDS; do
  u=$(tenant_value "$t" users.approver_test); [ -n "$u" ] || continue   # a tenant may have no test approver
  grp="${TENANT_GROUP_PREFIX}${t}"
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] test user ${u} in ${APPROVER_GROUP} and ${grp}"; continue; fi
  aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$u" >/dev/null 2>&1 \
    || { aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$u" --message-action SUPPRESS >/dev/null; created "test user ${u}"; }
  aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$u" --group-name "$APPROVER_GROUP"
  aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$u" --group-name "$grp"
done

log "9. Agent: new Runtime version (kill switch; drafts made by code after a triage)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ./stages/07_runtime.sh --deploy-only"
else
  ./stages/07_runtime.sh --deploy-only > "$WORK/s07.out" 2>&1 || { tail -30 "$WORK/s07.out"; die "agent redeploy failed"; }
  grep -E "runtime .* updated|endpoint|Deployed" "$WORK/s07.out" | sed 's/^ */  /'
fi
if [ "$DRY_RUN" = 0 ]; then
  put_param approval/state_machine_arn "$SM_ARN"; put_param approval/audit_bucket "$AUDIT_BUCKET"
  put_param approval/approve_fn "$APPROVE_FN"; put_param approval/drafts_table "$TABLE_DRAFTS"
fi

log "10. Checks (real AWS; one agent triage with the judge)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] drafts and idempotency, approver rules, a rejection end to end, locked audit records, kill switch, agent triage to draft"
else
  sleep 15
  python3 approval/stage08_checks.py --gateway "$GATEWAY_URL" --runtime-arn "$RUNTIME_ARN" --pool "$POOL_ID" --client "$CLIENT_ID" \
    --approve-fn "$APPROVE_FN" --audit-bucket "$AUDIT_BUCKET" --settings "$TABLE_SETTINGS" --drafts "$TABLE_DRAFTS" --region "$REGION" \
    || { ./scripts/kill_switch.sh off >/dev/null 2>&1; die "a check failed (the kill switch was left off)"; }
fi
apply_log_retention
rm -rf "$WORK"
log "Done. Kill switch: ./scripts/kill_switch.sh on \"reason\" | off | status. Next: ./stages/09_ui.sh"
