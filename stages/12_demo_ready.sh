#!/usr/bin/env bash
# Stage 12: demo hardening, from what a live run of the chat UI showed on 31 December 2026.
#   - "Which Kestrel listing violated pricing rules?" made the agent call price_history 19 times (180 rows each):
#     2.7 million input tokens, 412 s, the chat page gave up at 85 s.
#   - A one-off Nova Pro internalServerException mid-answer did not fall back to Claude Haiku.
# Changes (no new resources):
#   Lambda x6    BPADemo-Tool-* code only: price_history answers a brand-wide "below MAP" question in one query
#                (brand_id), and gives a one-row summary for a listing (detail=true for daily prices) (fix 8)
#   Gateway      target PriceHistory: the new tool schema (brand_id, detail, limit)
#   Runtime      new agent version on endpoint 'live' (prompt v3): a budget per question (10 tool calls,
#                200,000 input tokens, 50 s soft and 75 s hard), fallback on mid-stream model errors, BudgetStops metric
# Rollback: ./stages/12_demo_ready.sh --rollback moves 'live' back to the previous agent version (the tools stay
#   compatible: listing_id calls still work).
# Cost: pennies (Lambda updates; about 4 model calls in the checks).
# Done when: the demo's pricing question answers in under 85 s with at most 4 tool calls, and the question that
#   took 412 s is now stopped by the budget well inside 85 s.
# Usage: ./stages/12_demo_ready.sh [--dry-run] [--rollback]
ROLLBACK=0; ARGS=()
for x in "$@"; do case "$x" in --rollback) ROLLBACK=1;; *) ARGS+=("$x");; esac; done
STAGE=12; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
RUNTIME_ID=$(get_param agent/runtime_id); RUNTIME_ARN=$(get_param agent/runtime_arn)
[ -n "$RUNTIME_ID" ] || die "stage 07 has not run"

if [ "$ROLLBACK" = 1 ]; then
  PREV=$(get_param agent/previous_version); [ -n "$PREV" ] || die "no previous version recorded"
  log "Rollback: endpoint 'live' to version ${PREV}"
  run aws bedrock-agentcore-control update-agent-runtime-endpoint --agent-runtime-id "$RUNTIME_ID" \
    --endpoint-name live --agent-runtime-version "$PREV" >/dev/null
  created "endpoint 'live' now on version ${PREV}"; exit 0
fi

log "1. Offline tests (no AWS)"
# CloudShell can reset its Python packages after a long idle spell: reinstall what the tests and checks need
python3 -c "import strands, mcp, duckdb" 2>/dev/null || { echo "  installing the agent libraries (agent/requirements.txt, duckdb, boto3)";
  pip3 install --quiet -r agent/requirements.txt duckdb 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true; }
python3 -c "import boto3; boto3.client('bedrock-agentcore-control', region_name='eu-north-1').meta.service_model.operation_model('UpdateGatewayTarget')" 2>/dev/null \
  || pip3 install --quiet -U boto3 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true
WORK=$(mktemp -d)
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t1" 2>&1 || { grep -E "FAIL|Error" "$WORK/t1" || tail -5 "$WORK/t1"; die "tool tests failed"; }
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t2" 2>&1 || { grep -E "FAIL|Error" "$WORK/t2" || tail -5 "$WORK/t2"; die "agent tests failed"; }
echo "  tools $(tail -1 "$WORK/t1" | tr -s ' ' | sed 's/^ //'); agent $(tail -1 "$WORK/t2")"

log "2. Tool code (six functions, code only; settings unchanged)"
PKG="/tmp/${PREFIX_LC}-tools.zip"
[ "$DRY_RUN" = 1 ] || { rm -f "$PKG"; (cd tools && zip -q "$PKG" app.py); }
for f in SearchListings PriceHistory BuyboxHistory SellerAuthorisation SellerProfile SearchEvidence; do
  name="${TOOL_FN_PREFIX}${f}"
  run aws lambda update-function-code --function-name "$name" --zip-file "fileb://${PKG}" >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
  created "${name} code updated"
done

log "3. Gateway target PriceHistory: new tool schema"
GW_ID=$(get_param gateway/id)
[ -n "$GW_ID" ] || GW_ID=$(aws bedrock-agentcore-control list-gateways --query "items[?name=='${GATEWAY_NAME}'].gatewayId | [0]" --output text)
[ -n "$GW_ID" ] && [ "$GW_ID" != None ] || die "gateway ${GATEWAY_NAME} not found"
python3 - "$GW_ID" "$REGION" "$DRY_RUN" <<'EOF' || die "gateway target update failed"
import json, sys, time, boto3
gid, region, dry = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
c = boto3.client("bedrock-agentcore-control", region_name=region)
schema = json.load(open("gateway/tool_schemas.json"))["PriceHistory"]
tid = next(t["targetId"] for p in c.get_paginator("list_gateway_targets").paginate(gatewayIdentifier=gid)
           for t in p["items"] if t["name"] == "PriceHistory")
t = c.get_gateway_target(gatewayIdentifier=gid, targetId=tid)
cfg = t["targetConfiguration"]
old = cfg["mcp"]["lambda"]["toolSchema"]["inlinePayload"][0]
if old == schema:
    print("  OK      PriceHistory already has the new schema"); sys.exit(0)
if dry:
    print(f"  [dry-run] update target PriceHistory ({tid}): arguments {sorted(old['inputSchema']['properties'])} -> "
          f"{sorted(schema['inputSchema']['properties'])}; Lambda, credentials and forwarded headers unchanged"); sys.exit(0)
cfg["mcp"]["lambda"]["toolSchema"] = {"inlinePayload": [schema]}
kw = {k: t[k] for k in ("description", "credentialProviderConfigurations", "metadataConfiguration") if k in t}
c.update_gateway_target(gatewayIdentifier=gid, targetId=tid, name="PriceHistory", targetConfiguration=cfg, **kw)
for _ in range(60):
    st = c.get_gateway_target(gatewayIdentifier=gid, targetId=tid)["status"]
    if st == "READY":
        break
    if "FAIL" in st:
        sys.exit(f"target status {st}")
    time.sleep(5)
print("  OK      target PriceHistory updated (forwarded headers kept: "
      f"{t.get('metadataConfiguration', {}).get('allowedRequestHeaders')})")
EOF

log "4. New agent version on endpoint 'live' (prompt $(sed -n 's/^PROMPT_VERSION:[[:space:]]*//p' agent/prompts/system.md | head -1))"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ./stages/07_runtime.sh --deploy-only"
else
  ./stages/07_runtime.sh --deploy-only > "$WORK/s07.out" 2>&1 || { tail -30 "$WORK/s07.out"; die "agent redeploy failed"; }
  grep -E "OK|Deployed" "$WORK/s07.out" | grep -v parameter | tail -4
fi

log "5. Checks against the live agent"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] the demo's pricing question (under 85 s, at most 4 tool calls), then the question that took 412 s (stopped by the budget)"
else
  echo "  waiting 20 s for the new version to take traffic"; sleep 20
  python3 - "$RUNTIME_ARN" "$REGION" <<'EOF' || die "checks failed (see above); roll back with ./stages/12_demo_ready.sh --rollback"
import os, sys
sys.path.insert(0, "lib"); sys.path.insert(0, "agent")
import os, boto3
from test_tokens import access_token
from stage07_checks import invoke
arn, region = sys.argv[1], sys.argv[2]
ssm = boto3.client("ssm", region_name=region)
p = lambda n: ssm.get_parameter(Name=f"{os.environ['BPADEMO_PARAM_ROOT']}/{n}")["Parameter"]["Value"]
tok = access_token(p("identity/user_pool_id"), p("identity/client_id"), "bpademo-alpha", region)
ok = []
for q, rule in [("Which Kestrel listings were below MAP last week, and who sold them?", "demo"),
                ("Which Kestrel listing violated pricing rules the most, and on which days?", "was 412 s")]:
    s, t, w = invoke(arn, "live", region, {"prompt": q}, tok)
    tools = [c["tool"] for c in t.get("tools", [])]
    good = s == 200 and bool(t.get("answer")) and w < 85 and (len(tools) <= 4 if rule == "demo" else True)
    ok.append(good)
    print(f"  {'OK  ' if good else 'FAIL'}  {q} ({rule}): {w} s, {len(tools)} tool calls {tools}, {t.get('input_tokens')} input tokens, "
          f"prompt {t.get('prompt_version')}, model {t.get('model')}, fallback {t.get('fell_back')}"
          + (f", budget reached: {t['budget_reached']}" if t.get("budget_reached") else ""))
    print("        " + (t.get("answer") or str(t.get("errors")))[:300].replace("\n", " "))
print(f"\n  {sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
EOF
fi
rm -rf "$WORK"
log "Done. Before a demo: python3 scripts/prepare_demo.py (fresh draft for the approver, read-only checks)"
