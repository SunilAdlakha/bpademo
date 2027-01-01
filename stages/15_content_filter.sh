#!/usr/bin/env bash
# Stage 15: Nova's built-in content filter. On 1 January 2027, 4 of 8 triage requests ended with stop reason
# content_filtered before any tool call ("The generated text has been blocked by our content filters"): Amazon Nova
# Pro's own filter, not the BPADemo Guardrail. The agent returned that as an answer and never fell back.
# Changes (no new resources):
#   Runtime   new agent version on endpoint 'live': a content-filtered answer counts as a model failure and moves to
#             the fallback model (Claude Haiku); if both are filtered, a plain message (no blocked text, no <thinking>)
# Rollback: ./stages/15_content_filter.sh --rollback   moves 'live' back to the previous agent version.
# Cost: pennies (3 triage requests in the checks).
# Done when: three triages of S0016 for Kestrel in a row all return a verdict.
# Usage: ./stages/15_content_filter.sh [--dry-run] [--rollback]
ROLLBACK=0; ARGS=()
for x in "$@"; do case "$x" in --rollback) ROLLBACK=1;; *) ARGS+=("$x");; esac; done
STAGE=15; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
RUNTIME_ID=$(get_param agent/runtime_id); RUNTIME_ARN=$(get_param agent/runtime_arn)
[ -n "$RUNTIME_ID" ] || die "stage 07 has not run"

if [ "$ROLLBACK" = 1 ]; then
  PREV=$(get_param agent/previous_version); [ -n "$PREV" ] || die "no previous agent version recorded"
  log "Rollback: endpoint 'live' to version ${PREV}"
  run aws bedrock-agentcore-control update-agent-runtime-endpoint --agent-runtime-id "$RUNTIME_ID" --endpoint-name live \
    --agent-runtime-version "$PREV" >/dev/null
  created "agent on version ${PREV}"; exit 0
fi

log "1. Libraries and offline tests"
python3 -c "import strands, mcp, duckdb" 2>/dev/null || { echo "  installing the agent libraries";
  pip3 install --quiet -r agent/requirements.txt duckdb 2>&1 | grep -v -i "warning\|notice\|resolver\|requires\|incompatible" || true; }
WORK=$(mktemp -d)
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t2" 2>&1 || { grep -E "FAIL|Error" "$WORK/t2" || tail -5 "$WORK/t2"; die "agent tests failed"; }
echo "  agent $(tail -1 "$WORK/t2")"

log "2. New agent version on endpoint 'live'"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ./stages/07_runtime.sh --deploy-only"
else
  ./stages/07_runtime.sh --deploy-only > "$WORK/s07.out" 2>&1 || { tail -30 "$WORK/s07.out"; die "agent redeploy failed"; }
  grep -E "OK|Deployed" "$WORK/s07.out" | grep -v parameter | tail -3
fi

log "3. Checks: three triages of S0016 for Kestrel in a row"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] three triage requests; each must return a verdict"
else
  echo "  waiting 20 s for the new agent version to take traffic"; sleep 20
  python3 - "$RUNTIME_ARN" "$REGION" <<'PY' || die "checks failed; roll back with ./stages/15_content_filter.sh --rollback"
import sys
sys.path.insert(0, "lib"); sys.path.insert(0, "agent")
import os, boto3
from test_tokens import access_token
from stage07_checks import invoke
arn, region = sys.argv[1:3]
ssm = boto3.client("ssm", region_name=region)
p = lambda n: ssm.get_parameter(Name=f"{os.environ['BPADEMO_PARAM_ROOT']}/{n}")["Parameter"]["Value"]
tok = access_token(p("identity/user_pool_id"), p("identity/client_id"), "bpademo-alpha", region)
ok = []
for i in range(3):
    s, t, w = invoke(arn, "live", region, {"triage": {"seller_id": "S0016", "brand_id": "B_kestrel"}}, tok)
    v = (t.get("triage") or {}).get("verdict")
    ok.append(s == 200 and v is not None)
    print(f"  {'OK  ' if ok[-1] else 'FAIL'}  triage {i + 1}: {v} in {w} s, model {(t.get('model') or '').split(':')[0]}"
          f"{' (fell back: content filter)' if t.get('content_filtered') else ''}")
print(f"\n  {sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
PY
fi
rm -rf "$WORK"
log "Done. Triage falls back to Claude Haiku when Nova's content filter stops an answer."
