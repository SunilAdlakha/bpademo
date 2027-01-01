#!/usr/bin/env bash
# Stage 06 (plan 3.4): sign-in (Cognito) and the AgentCore Gateway that serves the six tools over MCP.
# Creates (tagged Project=BPADemo, Stage=06):
#   Cognito     user pool BPADemo-UserPool (admins create users; no self sign-up; MFA by authenticator app available,
#               required for approvers in stage 08), app client BPADemo-AppClient (no secret),
#               groups BPADemo-Tenant-t_alpha, BPADemo-Tenant-t_beta, BPADemo-Approvers,
#               3 machine test users: bpademo-alpha, bpademo-beta, bpademo-nogroup (no email; passwords random,
#               set fresh on each test run, never shown or stored)
#   Lambda      BPADemo-GatewayInterceptor + role BPADemo-Interceptor-Role (its own logs only)
#   IAM role    BPADemo-Gateway-Role (call the six tools and the interceptor, nothing else)
#   Gateway     BPADemo-Gateway: MCP, accepts only access tokens from BPADemo-AppClient; REQUEST interceptor;
#               six Lambda targets that forward only the x-bpademo-tenant header
#   Parameters  /BPADemo/identity/*, /BPADemo/gateway/*
# Also redeploys the six tools with the stage 06 code (tenant from the gateway header; _trusted refused through
#   the gateway) by re-running stage 04, whose direct-call tests must still pass.
# Well-Architected fix 1: the tenant comes from the token's group, set by the interceptor, never from the agent.
# Cost: Cognito free at this size; gateway and Lambda per call, pennies. No model calls.
# Usage: ./stages/06_identity_gateway.sh [--dry-run]
STAGE=06; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
[ -n "$(get_param tools/functions)" ] || die "stage 04 has not run"
[ -n "$(get_param guardrail/id)" ] || die "stage 05 has not run"
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)
WORK=$(mktemp -d)

log "1. Tools: redeploy with the stage 06 tenant rules (re-runs stage 04 and its tests)"
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/tl.out" 2>&1 \
  || { grep FAIL "$WORK/tl.out"; die "local tool tests failed"; }
echo "  local tool tests: $(tail -1 "$WORK/tl.out" | sed 's/^ *//')"
if ./stages/04_tools.sh "${DRY[@]+"${DRY[@]}"}" > "$WORK/s04.out" 2>&1; then
  grep -E "updated|created|answers|refused|nothing|dry-run\] (create|invoke)" "$WORK/s04.out" | sed 's/^ */  /' || true
else cat "$WORK/s04.out"; die "stage 04 redeploy failed"; fi

log "2. Cognito user pool ${USER_POOL}"
POOL_ID=$(aws cognito-idp list-user-pools --max-results 60 --query "UserPools[?Name=='${USER_POOL}'].Id | [0]" --output text 2>/dev/null || true)
[ "$POOL_ID" = "None" ] && POOL_ID=""
if [ -n "$POOL_ID" ]; then ok "user pool exists: ${POOL_ID}"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create user pool ${USER_POOL} (admin-created users only, password policy 12+ mixed)"; POOL_ID="(new)"
else
  POOL_ID=$(aws cognito-idp create-user-pool --pool-name "$USER_POOL" \
    --policies 'PasswordPolicy={MinimumLength=12,RequireUppercase=true,RequireLowercase=true,RequireNumbers=true,RequireSymbols=true,TemporaryPasswordValidityDays=3}' \
    --admin-create-user-config AllowAdminCreateUserOnly=true --deletion-protection INACTIVE \
    --user-pool-tags "Project=${TAG_PROJECT},Stage=${STAGE}" --query UserPool.Id --output text)
  created "user pool created: ${POOL_ID}"
fi
if [ "$DRY_RUN" = 0 ]; then
  aws cognito-idp set-user-pool-mfa-config --user-pool-id "$POOL_ID" --software-token-mfa-configuration Enabled=true \
    --mfa-configuration OPTIONAL >/dev/null
  ok "MFA by authenticator app available (stage 08 requires it for ${APPROVER_GROUP})"
fi

CLIENT_ID=""
[ "$DRY_RUN" = 0 ] && CLIENT_ID=$(aws cognito-idp list-user-pool-clients --user-pool-id "$POOL_ID" --max-results 60 \
  --query "UserPoolClients[?ClientName=='${APP_CLIENT}'].ClientId | [0]" --output text)
[ "$CLIENT_ID" = "None" ] && CLIENT_ID=""
if [ -n "$CLIENT_ID" ]; then ok "app client exists: ${CLIENT_ID}"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create app client ${APP_CLIENT} (no secret; 60-minute access tokens)"
else
  CLIENT_ID=$(aws cognito-idp create-user-pool-client --user-pool-id "$POOL_ID" --client-name "$APP_CLIENT" --no-generate-secret \
    --explicit-auth-flows ALLOW_USER_SRP_AUTH ALLOW_ADMIN_USER_PASSWORD_AUTH ALLOW_REFRESH_TOKEN_AUTH \
    --access-token-validity 60 --id-token-validity 60 --refresh-token-validity 1 \
    --token-validity-units AccessToken=minutes,IdToken=minutes,RefreshToken=days \
    --prevent-user-existence-errors ENABLED --enable-token-revocation --query UserPoolClient.ClientId --output text)
  created "app client created: ${CLIENT_ID}"
fi

TENANT_GROUPS=(); for t in $TENANT_IDS; do TENANT_GROUPS+=("${TENANT_GROUP_PREFIX}${t}"); done   # from tenants/ (F02)
for g in "${TENANT_GROUPS[@]}" "$APPROVER_GROUP"; do
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] group ${g}"; continue; fi
  aws cognito-idp get-group --user-pool-id "$POOL_ID" --group-name "$g" >/dev/null 2>&1 \
    || { aws cognito-idp create-group --user-pool-id "$POOL_ID" --group-name "$g" --description "BPADemo" >/dev/null; created "group ${g}"; }
done
for u in $TEST_USERS; do
  t=$(tenant_of_user "$u"); grp="${t:+${TENANT_GROUP_PREFIX}${t}}"
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] test user ${u}${grp:+ in ${grp}} (no email, password random and never stored)"; continue; fi
  if ! aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$u" >/dev/null 2>&1; then
    aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$u" --message-action SUPPRESS >/dev/null
    created "test user ${u}"
  fi
  [ -n "$grp" ] && aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$u" --group-name "$grp"
done
DISCOVERY="https://cognito-idp.${REGION}.amazonaws.com/${POOL_ID}/.well-known/openid-configuration"
if [ "$DRY_RUN" = 0 ]; then
  put_param identity/user_pool_id "$POOL_ID"
  put_param identity/client_id "$CLIENT_ID"
  put_param identity/discovery_url "$DISCOVERY"
fi

log "3. Interceptor ${INTERCEPTOR_FN} (reads the tenant from the token)"
python3 gateway/test_interceptor.py | tail -1 | sed 's/^ */  offline tests: /'
TRUST_LAMBDA="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"lambda.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
NEW_ROLE=0
if aws iam get-role --role-name "$INTERCEPTOR_ROLE" >/dev/null 2>&1; then ok "role ${INTERCEPTOR_ROLE} exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$INTERCEPTOR_ROLE" --assume-role-policy-document "$TRUST_LAMBDA" \
    --description "BPADemo stage 06: gateway interceptor" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role ${INTERCEPTOR_ROLE} created"
fi
run aws iam put-role-policy --role-name "$INTERCEPTOR_ROLE" --policy-name "${PREFIX}-Interceptor-Logs" --policy-document \
  "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"logs:CreateLogStream\",\"logs:PutLogEvents\"],\"Resource\":\"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/${INTERCEPTOR_FN}:*\"}]}"
ensure_log_group "/aws/lambda/${INTERCEPTOR_FN}"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role to reach Lambda"; sleep 15; }
PKG="$WORK/interceptor.zip"; (cd gateway && zip -q "$PKG" interceptor.py)
IENV="Variables={APP_CLIENT_ID=${CLIENT_ID},TENANT_GROUP_PREFIX=${TENANT_GROUP_PREFIX},TENANT_HEADER=${TENANT_HEADER}}"
if aws lambda get-function --function-name "$INTERCEPTOR_FN" >/dev/null 2>&1; then
  run aws lambda update-function-code --function-name "$INTERCEPTOR_FN" --zip-file "fileb://${PKG}" >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
  run aws lambda update-function-configuration --function-name "$INTERCEPTOR_FN" --environment "$IENV" >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$INTERCEPTOR_FN"
  created "${INTERCEPTOR_FN} updated"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create ${INTERCEPTOR_FN} (python3.12, arm64, 128 MB, 10 s)"
else
  for try in 1 2 3 4 5; do
    aws lambda create-function --function-name "$INTERCEPTOR_FN" --runtime python3.12 --architectures arm64 \
      --role "arn:aws:iam::${ACCOUNT}:role/${INTERCEPTOR_ROLE}" --handler interceptor.handler --zip-file "fileb://${PKG}" \
      --memory-size 128 --timeout 10 --environment "$IENV" --description "BPADemo gateway request interceptor: tenant from the token" \
      --tags "Project=${TAG_PROJECT},Stage=${STAGE}" >/dev/null 2>"$WORK/err" && break
    [ "$try" = 5 ] && die "could not create ${INTERCEPTOR_FN}: $(cat "$WORK/err")"
    echo "  role not usable yet (attempt ${try}); retrying in 10 s"; sleep 10
  done
  aws lambda wait function-active-v2 --function-name "$INTERCEPTOR_FN"
  ok "${INTERCEPTOR_FN} created"
fi

log "4. Gateway role ${GATEWAY_ROLE} (call the six tools and the interceptor, nothing else)"
TRUST_GW="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"bedrock-agentcore.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"},\"ArnLike\":{\"aws:SourceArn\":\"arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:gateway/*\"}}}]}"
FNS="\"arn:aws:lambda:${REGION}:${ACCOUNT}:function:${TOOL_FN_PREFIX}*\",\"arn:aws:lambda:${REGION}:${ACCOUNT}:function:${INTERCEPTOR_FN}\""
NEW_GW_ROLE=0
if aws iam get-role --role-name "$GATEWAY_ROLE" >/dev/null 2>&1; then ok "role exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$GATEWAY_ROLE" --assume-role-policy-document "$TRUST_GW" \
    --description "BPADemo stage 06: AgentCore Gateway" --tags $(tags_kv) >/dev/null
  NEW_GW_ROLE=1; created "role created"
fi
run aws iam put-role-policy --role-name "$GATEWAY_ROLE" --policy-name "${PREFIX}-Gateway-Invoke" --policy-document \
  "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":\"lambda:InvokeFunction\",\"Resource\":[${FNS}]}]}"
created "permission: invoke ${TOOL_FN_PREFIX}* and ${INTERCEPTOR_FN} only"
[ "$NEW_GW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role"; sleep 15; }

log "5. Gateway ${GATEWAY_NAME} and six tool targets"
[ "$DRY_RUN" = 1 ] || pip3 install --quiet -U boto3 2>&1 | grep -v -i "warning\|notice\|error: pip's\|requires" || true
python3 gateway/setup_gateway.py --name "$GATEWAY_NAME" --role-arn "arn:aws:iam::${ACCOUNT}:role/${GATEWAY_ROLE}" \
  --interceptor-arn "arn:aws:lambda:${REGION}:${ACCOUNT}:function:${INTERCEPTOR_FN}" --discovery-url "$DISCOVERY" \
  --client-id "${CLIENT_ID:-new}" --fn-prefix "$TOOL_FN_PREFIX" --account "$ACCOUNT" --region "$REGION" --header "$TENANT_HEADER" \
  --tags-json "$(tags_map)" "${DRY[@]+"${DRY[@]}"}" > "$WORK/gw.out" || die "gateway setup failed (see above)"
grep -v "=" "$WORK/gw.out" || true
if [ "$DRY_RUN" = 0 ]; then
  # shellcheck disable=SC1090
  source <(grep -E '^GATEWAY_(ID|URL|ARN)=' "$WORK/gw.out")
  put_param gateway/id "$GATEWAY_ID"; put_param gateway/url "$GATEWAY_URL"; put_param gateway/arn "$GATEWAY_ARN"
fi

log "6. Checks through the gateway (real tokens, MCP over HTTPS; no model)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] 12 checks: no token, Alpha, Beta, no-brand-owner user, forged arguments and header, evidence"
else
  sleep 10   # let the new targets settle
  python3 gateway/stage06_checks.py --url "$GATEWAY_URL" --pool "$POOL_ID" --client "$CLIENT_ID" --region "$REGION" \
    || die "a gateway check failed; logs: aws logs tail /aws/lambda/${INTERCEPTOR_FN} --since 10m"
fi
apply_log_retention
rm -rf "$WORK"
log "Done. Next: ./stages/07_runtime.sh"
