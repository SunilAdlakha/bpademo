#!/usr/bin/env bash
# Stage 04 (plan 2.1-2.4): the agent's six read-only tools as Lambda functions.
# Creates (tagged Project=BPADemo, Stage=04):
#   IAM role     BPADemo-Tools-Role   (read the demo tables and evidence, run queries in BPADemo-Workgroup, search the KB)
#   Lambda x6    BPADemo-Tool-SearchListings, -PriceHistory, -BuyboxHistory, -SellerAuthorisation, -SellerProfile, -SearchEvidence
#   Log groups   /aws/lambda/BPADemo-Tool-*   (14-day retention)
#   Parameters   /BPADemo/tools/{role_arn,functions}
# Well-Architected fixes built in: 1 tenant only from the verified token (_trusted, set by the stage 06 gateway
#   interceptor), 2 fixed parameterised queries, input patterns and a row cap, 3 retries and timeouts, 9 log retention.
# Cost: Lambda and Athena per call, pennies for the tests.
# Done when: each tool answers a test call, and every cross-tenant or malformed call is refused (plan 2.4).
#   The tests call the functions directly, standing in for the gateway; stage 06 repeats them through it.
# Usage: ./stages/04_tools.sh [--dry-run]
STAGE=04; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
KB_ID="$(get_param rag/kb_id)"
[ -n "$(get_param data/bucket)" ] || die "stage 02 has not run"
[ -n "$KB_ID" ] || die "stage 03 has not run: /BPADemo/rag/kb_id is missing"
declare -A FN=([search_listings]=SearchListings [price_history]=PriceHistory [buybox_history]=BuyboxHistory
               [seller_authorisation]=SellerAuthorisation [seller_profile]=SellerProfile [search_evidence]=SearchEvidence)
ORDER=(search_listings price_history buybox_history seller_authorisation seller_profile search_evidence)

log "1. IAM role ${TOOLS_ROLE} (least privilege)"
TRUST="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Principal\":{\"Service\":\"lambda.amazonaws.com\"},\"Action\":\"sts:AssumeRole\",\"Condition\":{\"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
B="arn:aws:s3:::${DATA_BUCKET}"
POLICY=$(cat <<EOF
{"Version":"2012-10-17","Statement":[
 {"Sid":"OwnLogsOnly","Effect":"Allow","Action":["logs:CreateLogStream","logs:PutLogEvents"],
  "Resource":"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/lambda/${TOOL_FN_PREFIX}*:*"},
 {"Sid":"QueriesInTheDemoWorkgroupOnly","Effect":"Allow","Action":["athena:StartQueryExecution","athena:GetQueryExecution",
  "athena:GetQueryResults","athena:StopQueryExecution","athena:GetWorkGroup"],
  "Resource":"arn:aws:athena:${REGION}:${ACCOUNT}:workgroup/${ATHENA_WG}"},
 {"Sid":"ReadTheDemoCatalogOnly","Effect":"Allow","Action":["glue:GetDatabase","glue:GetTable","glue:GetTables",
  "glue:GetPartition","glue:GetPartitions","glue:BatchGetPartition"],
  "Resource":["arn:aws:glue:${REGION}:${ACCOUNT}:catalog","arn:aws:glue:${REGION}:${ACCOUNT}:database/${GLUE_DB}",
              "arn:aws:glue:${REGION}:${ACCOUNT}:table/${GLUE_DB}/*"]},
 {"Sid":"ReadDemoDataOnly","Effect":"Allow","Action":["s3:GetBucketLocation","s3:ListBucket"],"Resource":"${B}"},
 {"Sid":"ReadTablesNotTheAnswerKey","Effect":"Allow","Action":"s3:GetObject","Resource":["${B}/data/*","${B}/parquet/*"]},
 {"Sid":"AthenaResults","Effect":"Allow","Action":["s3:PutObject","s3:GetObject","s3:AbortMultipartUpload"],"Resource":"${B}/athena-results/*"},
 {"Sid":"SearchTheEvidenceKBOnly","Effect":"Allow","Action":"bedrock:Retrieve",
  "Resource":"arn:aws:bedrock:${REGION}:${ACCOUNT}:knowledge-base/${KB_ID}"},
 {"Sid":"EmbedTheSearchQuery","Effect":"Allow","Action":"bedrock:InvokeModel",
  "Resource":"arn:aws:bedrock:${REGION}::foundation-model/${EMBED_MODEL}"}]}
EOF
)
NEW_ROLE=0
if aws iam get-role --role-name "$TOOLS_ROLE" >/dev/null 2>&1; then ok "role exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$TOOLS_ROLE" --assume-role-policy-document "$TRUST" \
    --description "BPADemo stage 04: read-only tools" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role created"
fi
run aws iam put-role-policy --role-name "$TOOLS_ROLE" --policy-name "${PREFIX}-Tools-Access" --policy-document "$POLICY"
created "permissions set: demo workgroup, demo tables (not the answer key), evidence KB, own logs"
ROLE_ARN="arn:aws:iam::${ACCOUNT}:role/${TOOLS_ROLE}"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role to reach Lambda"; sleep 15; }

log "2. Log groups (14-day retention, fix 9)"
for t in "${ORDER[@]}"; do ensure_log_group "/aws/lambda/${TOOL_FN_PREFIX}${FN[$t]}"; done

log "3. Package and deploy six functions"
PKG="/tmp/${PREFIX_LC}-tools.zip"
[ "$DRY_RUN" = 1 ] || { rm -f "$PKG"; (cd tools && zip -q "$PKG" app.py); }
ENV="Variables={TOOL=__TOOL__,GLUE_DB=${GLUE_DB},ATHENA_WG=${ATHENA_WG},KB_ID=${KB_ID},TOOL_MAX_ROWS=${TOOL_MAX_ROWS},TOOL_TIMEOUT_SECONDS=${TOOL_TIMEOUT_SECONDS},TOOL_MAX_RETRIES=${TOOL_MAX_RETRIES},ALLOW_DIRECT_CALLS=${ALLOW_DIRECT_CALLS:-1}}"
for t in "${ORDER[@]}"; do
  name="${TOOL_FN_PREFIX}${FN[$t]}"; env="${ENV/__TOOL__/$t}"
  if aws lambda get-function --function-name "$name" >/dev/null 2>&1; then
    run aws lambda update-function-code --function-name "$name" --zip-file "fileb://${PKG}" >/dev/null
    [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
    run aws lambda update-function-configuration --function-name "$name" --environment "$env" \
      --timeout $((TOOL_TIMEOUT_SECONDS + 10)) >/dev/null
    [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
    created "${name} updated"
  elif [ "$DRY_RUN" = 1 ]; then
    echo "  [dry-run] create ${name} (python3.12, arm64, 256 MB, $((TOOL_TIMEOUT_SECONDS + 10)) s, TOOL=${t})"
  else
    for try in 1 2 3 4 5; do   # a new role can take a little longer to be usable by Lambda
      aws lambda create-function --function-name "$name" --runtime python3.12 --architectures arm64 \
        --role "$ROLE_ARN" --handler app.handler --zip-file "fileb://${PKG}" --memory-size 256 \
        --timeout $((TOOL_TIMEOUT_SECONDS + 10)) --environment "$env" \
        --description "BPADemo read-only tool: ${t}" --tags "Project=${TAG_PROJECT},Stage=${STAGE}" \
        >/dev/null 2>/tmp/bpademo_fn.err && break
      [ "$try" = 5 ] && die "could not create ${name}: $(cat /tmp/bpademo_fn.err)"
      echo "  role not usable yet (attempt ${try}); retrying in 10 s"; sleep 10
    done
    aws lambda wait function-active-v2 --function-name "$name"
    ok "${name} created"
  fi
done

log "4. Save IDs for later stages"
put_param tools/role_arn  "$ROLE_ARN"
put_param tools/functions "$(for t in "${ORDER[@]}"; do printf '%s=%s%s,' "$t" "$TOOL_FN_PREFIX" "${FN[$t]}"; done | sed 's/,$//')"

log "5. Test calls (plan 2.1-2.4; direct calls stand in for the stage 06 gateway)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] invoke each tool as Alpha, then the cross-tenant and bad-input checks"
elif [ "${ALLOW_DIRECT_CALLS:-1}" = 0 ]; then   # stage 07 onwards: only the gateway may call the tools
  F=$(mktemp)
  aws lambda invoke --function-name "${TOOL_FN_PREFIX}SearchListings" --cli-binary-format raw-in-base64-out \
    --payload '{"_trusted":{"tenant_id":"t_alpha"},"brand_id":"B_kestrel"}' "$F" >/dev/null
  if grep -q "direct calls are switched off" "$F"; then ok "direct calls are switched off: the tools answer only through the gateway"
  else die "a direct call was not refused: $(head -c 200 "$F")"; fi
  rm -f "$F"
else
  T=$(mktemp -d)
  inv() {  # inv <tool> <json payload> -> path of the response file
    local f="${T}/$1-$RANDOM.json"
    aws lambda invoke --function-name "${TOOL_FN_PREFIX}${FN[$1]}" --cli-binary-format raw-in-base64-out \
      --payload "$2" "$f" >/dev/null && echo "$f"
  }
  A='"_trusted":{"tenant_id":"t_alpha"}'; BT='"_trusted":{"tenant_id":"t_beta"}'
  F1=$(inv search_listings "{${A},\"brand_id\":\"B_kestrel\",\"limit\":5}")
  read -r LID SID PID < <(python3 -c "import json,sys; r=json.load(open('$F1'))['rows'][0]; print(r['listing_id'], r['seller_id'], r['product_id'])")
  BLID=$(python3 -c "import json; print(json.load(open('$(inv search_listings "{${BT},\"limit\":1}")'))['rows'][0]['listing_id'])")
  F2=$(inv price_history "{${A},\"listing_id\":\"${LID}\"}")
  F3=$(inv buybox_history "{${A},\"product_id\":\"${PID}\"}")
  F4=$(inv seller_authorisation "{${A},\"seller_id\":\"${SID}\",\"brand_id\":\"B_kestrel\"}")
  F5=$(inv seller_profile "{${A},\"seller_id\":\"${SID}\"}")
  F6=$(inv search_evidence "{${A},\"query\":\"serial number not recognised\",\"brand_id\":\"B_lumen\"}")
  X1=$(inv search_listings "{${A},\"brand_id\":\"B_voltaro\"}")
  X2=$(inv price_history "{${A},\"listing_id\":\"${BLID}\"}")
  X3=$(inv search_listings "{${A},\"tenant_id\":\"t_beta\"}")
  X4=$(inv search_listings "{\"brand_id\":\"B_kestrel\"}")
  X5=$(inv seller_profile "{${A},\"seller_id\":\"S0001' OR '1'='1\"}")
  if ! python3 - "$F1" "$F2" "$F3" "$F4" "$F5" "$F6" "$X1" "$X2" "$X3" "$X4" "$X5" <<'PY'
import json, sys
f = [json.load(open(p)) for p in sys.argv[1:]]
checks = [
 ("search_listings answers",               f[0].get("row_count", 0) > 0 and all(r["brand_id"] == "B_kestrel" for r in f[0]["rows"])),
 ("price_history answers with a summary", f[1].get("row_count", 0) > 0 and "days_below_floor" in f[1]["rows"][0]),
 ("buybox_history states its sampling",    f[2].get("row_count", 0) > 0 and "6 hours" in f[2]["notes"][0]),
 ("seller_authorisation answers",          "rows" in f[3]),
 ("seller_profile answers",                f[4].get("row_count") == 1),
 ("search_evidence: Alpha Lumen only",     f[5].get("row_count", 0) > 0 and all(h["metadata"].get("tenant_id") == "t_alpha" and h["metadata"].get("brand_id") == "B_lumen" for h in f[5]["rows"])),
 ("Alpha asks for a Beta brand: nothing",  f[6].get("row_count") == 0),
 ("Alpha asks for a Beta listing: nothing", f[7].get("row_count") == 0),
 ("tenant_id argument refused",            "error" in f[8]),
 ("no verified tenant refused",            "error" in f[9]),
 ("injection in an ID refused",            "error" in f[10]),
]
for name, ok in checks:
    print(f"  {'OK     ' if ok else 'FAIL   '} {name}")
bad = [n for n, ok in checks if not ok]
for i, r in enumerate(f):
    if "error" in r and i < 6:
        print(f"  error from test {i + 1}: {r['error']}")
sys.exit(1 if bad else 0)
PY
  then die "some tool checks failed (see above); logs: aws logs tail /aws/lambda/${TOOL_FN_PREFIX}SearchListings"; fi
fi
apply_log_retention

log "Done. Next: ./stages/05_agent_local.sh   (see everything so far: ./list_resources.sh)"
