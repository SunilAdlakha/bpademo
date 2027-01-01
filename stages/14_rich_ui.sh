#!/usr/bin/env bash
# Stage 14: richer answers in the chat page. Under an answer, the page shows a card for each listing the agent's tools
# returned: an original illustration of the product family in the brand's colour (not a photo), product and listing
# title, seller and rating, marketplace, lowest price against MAP, and how many days it was below MAP.
# Changes (no new resources):
#   Lambda x6    BPADemo-Tool-* code only: search_listings and price_history also return category, listing title and
#                link (BPADemo-Tool-AskContext keeps its own package from stage 13)
#   Runtime      new agent version on endpoint 'live': each answer carries "cards", built from the tool results
#                (never from the model's text); the raw tool text is still not returned
#   S3           ui/index.html in the UI bucket (the current page is kept under backup/ first)
# Rollback: ./stages/14_rich_ui.sh --rollback   moves 'live' back to the previous agent version and restores the
#   previous page (the tools stay: the extra columns are harmless to older versions).
# Cost: pennies (2 agent questions in the checks).
# Done when: the demo's pricing question returns cards with product, category, seller and MAP, in under 85 s, and
#   the site serves the new page.
# Usage: ./stages/14_rich_ui.sh [--dry-run] [--rollback]
ROLLBACK=0; ARGS=()
for x in "$@"; do case "$x" in --rollback) ROLLBACK=1;; *) ARGS+=("$x");; esac; done
STAGE=14; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
RUNTIME_ID=$(get_param agent/runtime_id); RUNTIME_ARN=$(get_param agent/runtime_arn); SITE=$(get_param ui/site_url)
[ -n "$RUNTIME_ID" ] && [ -n "$SITE" ] || die "stages 07 and 09 have not run"

if [ "$ROLLBACK" = 1 ]; then
  PREV=$(get_param agent/previous_version); [ -n "$PREV" ] || die "no previous agent version recorded"
  LAST=$(aws s3api list-objects-v2 --bucket "$UI_BUCKET" --prefix backup/index- --query 'sort_by(Contents,&LastModified)[-1].Key' --output text)
  log "Rollback: endpoint 'live' to version ${PREV}; page from ${LAST}"
  run aws bedrock-agentcore-control update-agent-runtime-endpoint --agent-runtime-id "$RUNTIME_ID" --endpoint-name live \
    --agent-runtime-version "$PREV" >/dev/null
  [ -n "$LAST" ] && [ "$LAST" != None ] && run aws s3 cp "s3://${UI_BUCKET}/${LAST}" "s3://${UI_BUCKET}/index.html" \
    --content-type "text/html; charset=utf-8" --cache-control "no-cache" --only-show-errors
  created "agent on version ${PREV}; previous page restored"; exit 0
fi

log "1. Libraries and offline tests"
python3 -c "import strands, mcp, duckdb" 2>/dev/null || { echo "  installing the agent libraries";
  pip3 install --quiet -r agent/requirements.txt duckdb 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true; }
python3 -c "import moto, joserfc" 2>/dev/null || pip3 install --quiet moto joserfc 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true
WORK=$(mktemp -d)
python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t1" 2>&1 || { grep -E "FAIL|Error" "$WORK/t1" || tail -5 "$WORK/t1"; die "tool tests failed"; }
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t2" 2>&1 || { grep -E "FAIL|Error" "$WORK/t2" || tail -5 "$WORK/t2"; die "agent tests failed"; }
python3 ui/test_backend.py > "$WORK/t3" 2>&1 || { tail -5 "$WORK/t3"; die "UI backend tests failed"; }
grep -q "BEGIN cards" ui/index.html || die "ui/index.html has no result cards"
echo "  tools $(tail -1 "$WORK/t1" | tr -s ' ' | sed 's/^ //'); agent $(tail -1 "$WORK/t2"); UI backend $(tail -1 "$WORK/t3" | tr -s ' ' | sed 's/^ //')"

log "2. Tool code (six functions, code only; settings unchanged)"
PKG="$WORK/tools.zip"
[ "$DRY_RUN" = 1 ] || (cd tools && zip -q "$PKG" app.py)
for f in SearchListings PriceHistory BuyboxHistory SellerAuthorisation SellerProfile SearchEvidence; do
  name="${TOOL_FN_PREFIX}${f}"
  run aws lambda update-function-code --function-name "$name" --zip-file "fileb://${PKG}" >/dev/null
  [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$name"
  created "${name} code updated"
done

log "3. New agent version on endpoint 'live' (answers carry result cards)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ./stages/07_runtime.sh --deploy-only"
else
  ./stages/07_runtime.sh --deploy-only > "$WORK/s07.out" 2>&1 || { tail -30 "$WORK/s07.out"; die "agent redeploy failed"; }
  grep -E "OK|Deployed" "$WORK/s07.out" | grep -v parameter | tail -3
fi

log "4. The chat page"
TS=$(date -u +%Y%m%dT%H%M%SZ)
if aws s3api head-object --bucket "$UI_BUCKET" --key index.html >/dev/null 2>&1; then
  run aws s3 cp "s3://${UI_BUCKET}/index.html" "s3://${UI_BUCKET}/backup/index-${TS}.html" --only-show-errors
  created "current page kept as backup/index-${TS}.html"
fi
run aws s3 cp ui/index.html "s3://${UI_BUCKET}/index.html" --content-type "text/html; charset=utf-8" --cache-control "no-cache" --only-show-errors
created "new page uploaded (served without caching, so it is live at once)"

log "5. Checks"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] the pricing question returns cards; the site serves the new page"
else
  echo "  waiting 20 s for the new agent version to take traffic"; sleep 20
  python3 - "$RUNTIME_ARN" "$REGION" "$SITE" <<'PY' || die "checks failed; roll back with ./stages/14_rich_ui.sh --rollback"
import sys, urllib.request
sys.path.insert(0, "lib"); sys.path.insert(0, "agent")
import os, boto3
from test_tokens import access_token
from stage07_checks import invoke
arn, region, site = sys.argv[1:4]
ssm = boto3.client("ssm", region_name=region)
p = lambda n: ssm.get_parameter(Name=f"{os.environ['BPADEMO_PARAM_ROOT']}/{n}")["Parameter"]["Value"]
tok = access_token(p("identity/user_pool_id"), p("identity/client_id"), "bpademo-alpha", region)
ok = []
s, t, w = invoke(arn, "live", region, {"prompt": "Which Kestrel listings were below MAP last week, and who sold them?"}, tok)
cards = t.get("cards") or []
c0 = cards[0] if cards else {}
good = s == 200 and w < 85 and cards and all(c0.get(k) for k in ("product_title", "category", "seller_name", "map_price"))
ok.append(good)
print(f"  {'OK  ' if good else 'FAIL'}  the pricing question returns result cards: {w} s, {len(cards)} cards; first "
      f"{c0.get('listing_id')} {c0.get('product_title')} ({c0.get('category')}), {c0.get('seller_name')}, "
      f"lowest {c0.get('lowest_price')} vs MAP {c0.get('map_price')}, {c0.get('days_below_floor')} days below")
leak = [c for c in cards if str(c.get("brand_id", "B_kestrel")) not in ("B_kestrel", "B_lumen", "B_otterly")]
ok.append(not leak)
print(f"  {'OK  ' if not leak else 'FAIL'}  every card is one of Alpha's own brands")
html = urllib.request.urlopen(site.rstrip("/") + "/index.html", timeout=20).read().decode()
ok.append("BEGIN cards" in html)
print(f"  {'OK  ' if ok[-1] else 'FAIL'}  the site serves the new page ({site})")
print(f"\n  {sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
PY
fi
rm -rf "$WORK"
log "Done. In the chat page, ask: Which Kestrel listings were below MAP last week, and who sold them?"
