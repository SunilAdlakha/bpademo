#!/usr/bin/env bash
# Stage 11 (plan 5): evaluate the agent as deployed, against the answer key. No new AWS resources.
# Runs in CloudShell: triage of a balanced sample (default 60 cases: every established counterfeiter and injection
# seller, clearance grey sellers, ordinary authorised, grey and counterfeit sellers, across Alpha and Beta), through
# the real gateway with test users' tokens; Nova Lite against Nova Pro on 20 of them; evidence search alone; the
# stage 02 rule baseline. Writes eval/results/<time>/report.md (also to s3://<data bucket>/eval/) and prints it.
# Model calls: about 80 requests (Nova Pro, Claude Haiku as the judge, Nova Lite): about $1.60. About 12 minutes.
# Usage: ./stages/11_evaluation.sh [--dry-run] [N] [COMPARE]
STAGE=11; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
NUMS=(); for x in "$@"; do [[ "$x" =~ ^[0-9]+$ ]] && NUMS+=("$x"); done
N=${NUMS[0]:-60}; COMPARE=${NUMS[1]:-20}
for p in gateway/url identity/user_pool_id guardrail/id; do
  [ -n "$(get_param "$p")" ] || die "an earlier stage has not run: /BPADemo/${p} is missing"
done
POOL_ID=$(get_param identity/user_pool_id); CLIENT_ID=$(get_param identity/client_id); GATEWAY_URL=$(get_param gateway/url)
WORK=$(mktemp -d)

log "1. Checks before the run"
KS=$(aws dynamodb get-item --table-name "$TABLE_SETTINGS" --key "{\"setting\":{\"S\":\"${KILL_SWITCH_KEY}\"}}" --query 'Item.on.BOOL' --output text 2>/dev/null || echo False)
[ "$KS" = "True" ] && die "the kill switch is on: turn it off first (./scripts/kill_switch.sh off)"
ok "kill switch off"
python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence > "$WORK/t" 2>&1 || { grep FAIL "$WORK/t"; die "agent tests failed"; }
echo "  agent offline tests: $(tail -1 "$WORK/t")"

log "2. Answer keys and the rule baseline"
aws s3 cp "s3://${DATA_BUCKET}/truth/ground_truth.json" "$WORK/truth.json" --only-show-errors
aws s3 cp "s3://${DATA_BUCKET}/truth/evidence_truth.json" "$WORK/evidence_truth.json" --only-show-errors
python3 eval/evaluate_rules.py --data ./data 2>/dev/null | python3 -c '
import json, sys; d = json.load(sys.stdin)
print(json.dumps({"recall": d["counterfeit_baseline_3plus_signals"]["recall"],
                  "established_missed": d["hard_cases"]["established_counterfeiters_missed"],
                  "clearance_wrongly_flagged": d["hard_cases"]["clearance_grey_wrongly_flagged"]}))' > "$WORK/rules.json"
ok "rules: $(cat "$WORK/rules.json")"

log "3. Evaluation: ${N} triage cases, Nova Lite on ${COMPARE}, evidence search"
if [ "$DRY_RUN" = 1 ]; then
  python3 -c "import sys, json; sys.path.insert(0, 'eval'); import run_eval as E, collections
cases = E.pick_cases(json.load(open('$WORK/truth.json')), $N); print('  [dry-run]', len(cases), 'cases:', dict(collections.Counter(c['group'] for c in cases)))"
  echo "  [dry-run] then Nova Lite on ${COMPARE} of them and evidence search alone (about \$1.60, about 12 minutes)"
else
  export AWS_REGION="$REGION" GATEWAY_URL MODEL_PRIMARY MODEL_FALLBACK MODEL_JUDGE MODEL_CHEAP TOOL_FN_PREFIX
  python3 eval/run_eval.py --truth "$WORK/truth.json" --evidence-truth "$WORK/evidence_truth.json" --pool "$POOL_ID" --client "$CLIENT_ID" \
    --gateway "$GATEWAY_URL" --region "$REGION" --rules "$WORK/rules.json" --n "$N" --compare "$COMPARE" | tee "$WORK/run.out"
  RESULTS=$(sed -n 's/^RESULTS=//p' "$WORK/run.out")
  [ -n "$RESULTS" ] && [ -f "$RESULTS/report.md" ] || die "the evaluation did not finish"
  STAMP=$(basename "$RESULTS")
  aws s3 cp "$RESULTS" "s3://${DATA_BUCKET}/eval/${STAMP}/" --recursive --only-show-errors
  put_param eval/latest "s3://${DATA_BUCKET}/eval/${STAMP}/report.md"
  ok "results in ${RESULTS} and s3://${DATA_BUCKET}/eval/${STAMP}/"
  echo; cat "$RESULTS/report.md"
fi
rm -rf "$WORK"
log "Done. The report: eval/results/<time>/report.md"
