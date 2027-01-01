#!/usr/bin/env bash
# Stage 09 (plan 3.5): the chat UI.
# Creates (tagged Project=BPADemo, Stage=09):
#   S3          private UI bucket bpademo-ui-<account>-<region> (index.html, config.json)
#   CloudFront  distribution "BPADemo" with origin access control: only it can read the bucket; HTTPS only
#   Cognito     sign-in domain bpademo-<account>.auth.<region>.amazoncognito.com; the app client gets the code flow
#               with PKCE, back to the site only. Your own account (UI_USER, UI_EMAIL): Cognito emails you a
#               temporary password; you choose your own password at first sign-in and set up MFA in the page.
#   Lambda      BPADemo-ChatBackend + role BPADemo-UI-Role: the chat URL (passes your token to the agent, which
#               checks it) and the drafts list; reserved concurrency 5
#   API         HTTP API BPADemo-ChatAPI: GET /drafts, POST /decision (BPADemo-ApproveNotice), Cognito JWT
#               authorizer, CORS for the site only, 10 requests a second
#   Parameters  /BPADemo/ui/*
# Model calls: one chat question (about a cent).
# Usage: UI_USER=sunil UI_EMAIL=you@example.com ./stages/09_ui.sh [--dry-run]
STAGE=09; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
for p in agent/runtime_arn identity/user_pool_id approval/approve_fn; do
  [ -n "$(get_param "$p")" ] || die "an earlier stage has not run: /BPADemo/${p} is missing"
done
[ -n "${UI_USER:-}" ] && [ -n "${UI_EMAIL:-}" ] || die "set UI_USER (your sign-in name) and UI_EMAIL (where Cognito sends your temporary password)"
[[ "$UI_USER" =~ ^[a-z][a-z0-9._-]{2,30}$ ]] || die "UI_USER must be 3 to 31 lower-case letters, digits, dots, dashes or underscores"
POOL_ID=$(get_param identity/user_pool_id); CLIENT_ID=$(get_param identity/client_id); RUNTIME_ARN=$(get_param agent/runtime_arn)
L="arn:aws:lambda:${REGION}:${ACCOUNT}:function"
DRY=(); [ "$DRY_RUN" = 1 ] && DRY=(--dry-run)
COMMON=(--region "$REGION" --account "$ACCOUNT" --prefix "$PREFIX" --tag-project "$TAG_PROJECT" --stage "$STAGE")
WORK=$(mktemp -d)
python3 -c "import moto" 2>/dev/null || pip3 install --quiet moto joserfc 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true

log "1. UI bucket ${UI_BUCKET} (private)"
if aws s3api head-bucket --bucket "$UI_BUCKET" 2>/dev/null; then ok "bucket exists"
else
  run aws s3api create-bucket --bucket "$UI_BUCKET" --region "$REGION" --create-bucket-configuration "LocationConstraint=${REGION}" >/dev/null
  created "bucket created"
fi
run aws s3api put-public-access-block --bucket "$UI_BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
run aws s3api put-bucket-tagging --bucket "$UI_BUCKET" --tagging "TagSet=[{Key=Project,Value=${TAG_PROJECT}},{Key=Stage,Value=${STAGE}}]"
created "public access blocked"

log "2. CloudFront (only it can read the bucket)"
python3 ui/setup_ui.py cdn "${COMMON[@]}" --bucket "$UI_BUCKET" "${DRY[@]+"${DRY[@]}"}" > "$WORK/cdn.out" || die "CloudFront setup failed"
SITE="https://(new).cloudfront.net"
if [ "$DRY_RUN" = 0 ]; then
  # shellcheck disable=SC1090
  source <(grep -E '^CDN_(ID|DOMAIN|ARN)=' "$WORK/cdn.out"); SITE="https://${CDN_DOMAIN}"
  put_param ui/cdn_id "$CDN_ID"; put_param ui/site_url "$SITE"
fi

log "3. Sign-in: Cognito domain ${COGNITO_DOMAIN} and the app client"
AUTH_DOMAIN="https://${COGNITO_DOMAIN}.auth.${REGION}.amazoncognito.com"
if [ "$(aws cognito-idp describe-user-pool --user-pool-id "$POOL_ID" --query 'UserPool.Domain' --output text 2>/dev/null)" = "$COGNITO_DOMAIN" ]; then
  ok "sign-in domain exists"
else
  run aws cognito-idp create-user-pool-domain --domain "$COGNITO_DOMAIN" --user-pool-id "$POOL_ID" --managed-login-version 1 >/dev/null
  created "sign-in domain ${AUTH_DOMAIN}"
fi
python3 ui/setup_ui.py client "${COMMON[@]}" --pool "$POOL_ID" --client-id "$CLIENT_ID" --origin "$SITE" "${DRY[@]+"${DRY[@]}"}" || die "app client update failed"

log "4. Chat backend ${CHAT_FN}"
python3 ui/test_backend.py > "$WORK/tb" 2>&1 || { cat "$WORK/tb"; die "chat backend tests failed"; }
echo "  offline tests: $(tail -1 "$WORK/tb" | sed 's/^ *//')"
TRUST="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"lambda.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
NEW_ROLE=0
if ! aws iam get-role --role-name "$UI_ROLE" >/dev/null 2>&1; then
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$UI_ROLE" --assume-role-policy-document "$TRUST" --description "BPADemo stage 09: chat UI backend" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role ${UI_ROLE} created"
fi
run aws iam put-role-policy --role-name "$UI_ROLE" --policy-name "${UI_ROLE}-Access" --policy-document \
  "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"logs:CreateLogStream\",\"logs:PutLogEvents\"],\"Resource\":\"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/${CHAT_FN}:*\"},
  {\"Effect\":\"Allow\",\"Action\":\"dynamodb:Query\",\"Resource\":\"arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${TABLE_DRAFTS}\"}]}"
created "role ${UI_ROLE}: read drafts, own logs (no AWS rights for chat: your token does that)"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role"; sleep 15; }
ensure_log_group "/aws/lambda/${CHAT_FN}"
(cd ui && zip -q "$WORK/backend.zip" backend.py)
ENV="Variables={RUNTIME_ARN=${RUNTIME_ARN},RUNTIME_QUALIFIER=live,TABLE_DRAFTS=${TABLE_DRAFTS},TENANT_GROUP_PREFIX=${TENANT_GROUP_PREFIX},ALLOWED_ORIGIN=${SITE}}"
if aws lambda get-function --function-name "$CHAT_FN" >/dev/null 2>&1; then
  run aws lambda update-function-code --function-name "$CHAT_FN" --zip-file "fileb://$WORK/backend.zip" >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$CHAT_FN"
  run aws lambda update-function-configuration --function-name "$CHAT_FN" --environment "$ENV" --timeout 90 >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$CHAT_FN"
  created "${CHAT_FN} updated"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create ${CHAT_FN} (python3.12, arm64, 90 s, reserved concurrency 5)"
else
  for try in 1 2 3 4 5; do
    aws lambda create-function --function-name "$CHAT_FN" --runtime python3.12 --architectures arm64 --role "arn:aws:iam::${ACCOUNT}:role/${UI_ROLE}" \
      --handler backend.handler --zip-file "fileb://$WORK/backend.zip" --memory-size 256 --timeout 90 --environment "$ENV" \
      --description "BPADemo chat UI backend" --tags "Project=${TAG_PROJECT},Stage=${STAGE}" >/dev/null 2>"$WORK/err" && break
    [ "$try" = 5 ] && die "could not create ${CHAT_FN}: $(cat "$WORK/err")"
    echo "  role not usable yet (attempt ${try}); retrying in 10 s"; sleep 10
  done
  aws lambda wait function-active-v2 --function-name "$CHAT_FN"; ok "${CHAT_FN} created"
fi
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] reserve 5 concurrent runs for ${CHAT_FN} if the account allows it"
elif aws lambda put-function-concurrency --function-name "$CHAT_FN" --reserved-concurrent-executions 5 >/dev/null 2>"$WORK/conc"; then
  ok "at most 5 chats at once (a cost guard)"
else   # new accounts can have a concurrency limit too low to reserve any
  warn "could not cap chats at 5 ($(grep -o 'UnreservedConcurrentExecution[^.]*' "$WORK/conc" | head -1)); the API throttle and the budget still guard cost"
fi
python3 ui/setup_ui.py url "${COMMON[@]}" --function "$CHAT_FN" --origin "$SITE" "${DRY[@]+"${DRY[@]}"}" > "$WORK/url.out" || die "chat URL setup failed"
[ "$DRY_RUN" = 1 ] || source <(grep -E '^CHAT_URL=' "$WORK/url.out")

log "5. HTTP API ${CHAT_API}"
python3 ui/setup_ui.py api "${COMMON[@]}" --name "$CHAT_API" --origin "$SITE" --pool "$POOL_ID" --client-id "$CLIENT_ID" \
  --backend-arn "${L}:${CHAT_FN}" --approve-arn "${L}:$(get_param approval/approve_fn)" "${DRY[@]+"${DRY[@]}"}" > "$WORK/api.out" || die "API setup failed"
[ "$DRY_RUN" = 1 ] || source <(grep -E '^API_(ID|URL)=' "$WORK/api.out")

log "6. Publish the page"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] upload ui/index.html and config.json to s3://${UI_BUCKET}/"
else
  python3 -c 'import json,sys; print(json.dumps(dict(zip(["region","clientId","authDomain","apiUrl","chatUrl"], sys.argv[1:]))))' \
    "$REGION" "$CLIENT_ID" "$AUTH_DOMAIN" "$API_URL" "$CHAT_URL" > "$WORK/config.json"
  aws s3 cp ui/index.html "s3://${UI_BUCKET}/index.html" --content-type "text/html; charset=utf-8" --cache-control "no-cache" --only-show-errors
  aws s3 cp "$WORK/config.json" "s3://${UI_BUCKET}/config.json" --content-type application/json --cache-control "no-cache" --only-show-errors
  put_param ui/api_url "$API_URL"; put_param ui/chat_url "$CHAT_URL"; put_param ui/auth_domain "$AUTH_DOMAIN"
  ok "page published"
  echo "  waiting for CloudFront to finish deploying (usually 3 to 8 minutes)"
  aws cloudfront wait distribution-deployed --id "$CDN_ID" && ok "CloudFront deployed"
fi

log "7. Your account: ${UI_USER} (approver for Alpha)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create ${UI_USER} with email ${UI_EMAIL}; Cognito emails a temporary password; groups ${APPROVER_GROUP}, ${TENANT_GROUP_PREFIX}t_alpha"
else
  if aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$UI_USER" >/dev/null 2>&1; then ok "user ${UI_USER} exists"
  else
    aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$UI_USER" --desired-delivery-mediums EMAIL \
      --user-attributes "Name=email,Value=${UI_EMAIL}" Name=email_verified,Value=true >/dev/null
    created "user ${UI_USER} created: Cognito has emailed ${UI_EMAIL} a temporary password (valid 3 days)"
  fi
  aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$UI_USER" --group-name "$APPROVER_GROUP"
  aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$UI_USER" --group-name "${TENANT_GROUP_PREFIX}t_alpha"
  put_param ui/user "$UI_USER"
fi

log "8. Checks (real site, API and chat URL; one chat question)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] site, private bucket, sign-in page, drafts per brand owner, MFA rule through the API, CORS, chat"
else
  python3 ui/stage09_checks.py --site "$SITE" --bucket "$UI_BUCKET" --auth-domain "$AUTH_DOMAIN" --client "$CLIENT_ID" \
    --api "$API_URL" --chat "$CHAT_URL" --pool "$POOL_ID" --region "$REGION" || die "a check failed"
fi
apply_log_retention
rm -rf "$WORK"
log "Done. Open ${SITE} and sign in as ${UI_USER} (see docs/demo_ui.md). Next: ./stages/10_customer_agent.sh"
