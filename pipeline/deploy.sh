#!/usr/bin/env bash
# Stage F04: deploy what changed since the last deploy to one environment, check it, and record the commit.
# Run by the pipeline's CodeBuild projects (buildspec/deploy.yml); it runs the same stage scripts Sunil runs by hand.
#
#   1. Plan: the files changed since {PARAM_ROOT}/pipeline/deployed_commit, mapped to stages (pipeline/plan.py)
#   2. Deploy each stage: staging through scripts/build_env.sh (dry-run, a check that the dry-run names only
#      staging, then the real run); production as a dry-run that must say "Environment: PRODUCTION", then the run
#   3. Staging only: the 60-case evaluation and the gate against the last result (pipeline/eval_gate.py)
#   4. Smoke checks (pipeline/smoke.py). In production a failed stage 16 or a failed smoke check rolls the agent
#      and the chat page back to the previous version (./stages/16_verdict_rules.sh --rollback)
#   5. Record the commit as deployed (production: the staging evaluation of this commit becomes the new baseline)
#
# Usage: BPADEMO_ENV=stg|prod ./pipeline/deploy.sh [--plan]     (--plan: print the plan and stop)
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_NAME="${BPADEMO_ENV:?set BPADEMO_ENV to stg or prod}"
case "$ENV_NAME" in prod) ROOT=/BPADemo;; stg) ROOT=/BPADemo-stg;; *) echo "STOPPED: BPADEMO_ENV must be stg or prod" >&2; exit 1;; esac
export BPADEMO_PARAM_ROOT="$ROOT" AWS_REGION="${AWS_REGION:-eu-north-1}"
say() { printf '\n%s  [%s] %s\n' "$(date -u +%H:%M:%S)" "$ENV_NAME" "$*"; }
die() { say "STOPPED: $*"; exit 1; }

HEAD=$(git rev-parse HEAD)
BASE=$(aws ssm get-parameter --name "${ROOT}/pipeline/deployed_commit" --query Parameter.Value --output text 2>/dev/null || true)
[ -n "$BASE" ] && [ "$BASE" != None ] || die "${ROOT}/pipeline/deployed_commit is not set (pipeline/setup.sh sets it)"
git cat-file -e "${BASE}^{commit}" 2>/dev/null || die "the deployed commit ${BASE} is not in this clone"

say "1. Plan: ${BASE:0:7} to ${HEAD:0:7}"
PLAN=$(python3 pipeline/plan.py "$BASE" "$HEAD" --env "$ENV_NAME")
field() { python3 -c "import json,sys; p=json.loads(sys.argv[1]); v=p[sys.argv[2]]; print(' '.join(v) if isinstance(v, list) else str(v).lower())" "$PLAN" "$1"; }
STEPS=$(field steps); EVAL=$(field eval); MANUAL=$(field manual)
export TENANTS; TENANTS=$(field tenants)   # stage 17: the tenants added by this change (F08)
python3 -c "import json,sys; p=json.loads(sys.argv[1]); [print(f'  {s or \"-\":>6}  {f}') for f, s in sorted(p['files'].items())]" "$PLAN"
echo "  stages to deploy: ${STEPS:-none}; evaluation: ${EVAL}${TENANTS:+; new tenants: ${TENANTS}}"
[ -z "$MANUAL" ] || echo "  WARN  not deployed by the pipeline yet (run by hand if the change needs it): ${MANUAL}"
[ "${1:-}" = --plan ] && exit 0

record() {
  aws ssm put-parameter --name "${ROOT}/pipeline/deployed_commit" --value "$HEAD" --type String --overwrite >/dev/null
  say "5. Recorded ${HEAD:0:7} as deployed to ${ENV_NAME}"
}
if [ -z "$STEPS" ] && [ "$EVAL" != true ]; then say "Nothing to deploy"; record; exit 0; fi

if [ -n "$STEPS" ]; then   # the offline tests inside the stages need the synthetic data, made from the fixed seed
  say "Local data for the offline tests"
  python3 data_gen/generate.py --out data >/dev/null
  python3 data_gen/to_parquet.py --data data --out parquet >/dev/null
  python3 data_gen/evidence_gen.py --data data --out evidence >/dev/null
  echo "  data, parquet and evidence generated"
fi

rollback() {   # production only: the agent and the page back to the previous version
  if [[ " $STEPS " == *" 16 "* ]]; then
    say "ROLLBACK: agent and chat page to the previous version"
    ./stages/16_verdict_rules.sh --rollback || say "the rollback failed: roll back by hand (./stages/16_verdict_rules.sh --rollback)"
  fi
  [[ " $STEPS " == *" 04 "* || " $STEPS " == *" 06 "* ]] && say "stages 04/06 have no automatic rollback: revert the commit and let the pipeline deploy it"
  [[ " $STEPS " == *" 17 "* ]] && say "stage 17 added tenants ${TENANTS}: it takes nothing from the other tenants; to take a new tenant out again: TENANTS=<id> ./stages/17_tenant.sh --remove"
  return 0
}

say "2. Deploy"
for n in $STEPS; do
  f=$(ls stages/${n}_*.sh)
  if [ "$ENV_NAME" = stg ]; then
    ok=0; ./scripts/build_env.sh "$n" "$n" || ok=$?
    for l in "$HOME/build_stg_${n}_dry.log" "$HOME/build_stg_${n}.log"; do [ -f "$l" ] && { echo "---- $(basename "$l")"; cat "$l"; }; done
    [ "$ok" = 0 ] || die "stage ${n} failed in staging"
  else
    say "stage ${n}: dry-run"
    "$f" --dry-run 2>&1 | tee "/tmp/prod_${n}_dry.log"
    grep -q "^Environment: PRODUCTION" "/tmp/prod_${n}_dry.log" || die "stage ${n}'s dry-run did not report PRODUCTION"
    say "stage ${n}: running"
    if ! "$f" 2>&1 | tee "/tmp/prod_${n}.log"; then rollback; die "stage ${n} failed in production"; fi
  fi
done

if [ "$EVAL" = true ]; then
  say "3. Evaluation (60 cases, about \$1 and 8 minutes) and the gate"
  ok=0; ./scripts/build_env.sh 11 11 || ok=$?
  [ -f "$HOME/build_stg_11.log" ] && cat "$HOME/build_stg_11.log"
  [ "$ok" = 0 ] || die "the evaluation did not finish"
  python3 pipeline/eval_gate.py || die "the evaluation gate failed: the change makes the agent worse (staging keeps it for a look)"
fi

if [ -n "$STEPS" ]; then
  say "4. Smoke checks"
  sleep 20   # the new version takes traffic
  if ! python3 pipeline/smoke.py; then
    [ "$ENV_NAME" = prod ] && rollback
    die "smoke checks failed"
  fi
fi
[ "$ENV_NAME" = prod ] && python3 pipeline/eval_gate.py --promote   # production was released with the staging result
record
