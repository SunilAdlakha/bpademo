#!/usr/bin/env bash
# Stage F04: the check on every pull request to main (CodeBuild, read-only role; reported to GitHub as
# "BPADemo check"). Changes nothing in AWS.
#   0. No account IDs, keys, tokens or email addresses in any tracked file (pipeline/leak_check.py)
#   1. Every offline test (no AWS calls, no model calls)
#   2. The plan: which stages the pull request would deploy
#   3. A dry-run of each of those stages, in staging and in production
# Usage: ./pipeline/check.sh [BASE]     (BASE defaults to where the branch left main)
set -euo pipefail
cd "$(dirname "$0")/.."
export AWS_REGION="${AWS_REGION:-eu-north-1}"
say() { printf '\n%s  %s\n' "$(date -u +%H:%M:%S)" "$*"; }
FAILED=()

say "0. Nothing private in the repository"
python3 pipeline/leak_check.py || FAILED+=("leak check")

say "1. Offline tests"
python3 data_gen/generate.py --out data >/dev/null
python3 data_gen/to_parquet.py --data data --out parquet >/dev/null
python3 data_gen/evidence_gen.py --data data --out evidence >/dev/null
run_test() {
  local name=$1; shift
  if "$@" > "/tmp/t_${name}.log" 2>&1; then echo "  OK    ${name}: $(grep -E 'passed|[0-9]+/[0-9]+' "/tmp/t_${name}.log" | tail -1 | sed 's/^ *//')"
  else echo "  FAIL  ${name}"; grep -E "FAIL|Error|Traceback" "/tmp/t_${name}.log" | head -15 || tail -15 "/tmp/t_${name}.log"; FAILED+=("$name"); fi
}
D=(--data ./data --parquet ./parquet --evidence ./evidence)
run_test tenants        python3 tenants/test_tenants.py
run_test environments   python3 lib/test_environments.py
run_test pipeline       python3 pipeline/test_pipeline.py
run_test agent          python3 agent/test_offline.py "${D[@]}"
run_test tools          python3 tools/test_local.py "${D[@]}"
run_test approval       python3 approval/test_offline.py --data ./data --parquet ./parquet
run_test interceptor    python3 gateway/test_interceptor.py
run_test ui_backend     python3 ui/test_backend.py

say "2. Plan"
if [ -n "${1:-}" ]; then BASE=$1
else
  URL="${CODEBUILD_SOURCE_REPO_URL:-https://github.com/SunilAdlakha/bpademo.git}"
  git fetch --quiet --no-tags "$URL" main
  BASE=$(git merge-base HEAD FETCH_HEAD)
fi
PLAN=$(python3 pipeline/plan.py "$BASE" HEAD --env stg)
STEPS=$(python3 -c "import json,sys; print(' '.join(json.loads(sys.argv[1])['steps']))" "$PLAN")
export TENANTS; TENANTS=$(python3 -c "import json,sys; print(' '.join(json.loads(sys.argv[1])['tenants']))" "$PLAN")   # stage 17 (F08)
python3 -c "import json,sys; p=json.loads(sys.argv[1]); [print(f'  {s or \"-\":>6}  {f}') for f, s in sorted(p['files'].items())]; print('  stages:', ' '.join(p['steps']) or 'none', '| staging evaluation:', p['eval']); p['manual'] and print('  WARN  not deployed by the pipeline yet:', ' '.join(p['manual']))" "$PLAN"

say "3. Dry-runs"
for n in $STEPS; do
  f=$(ls stages/${n}_*.sh)
  for env in stg prod; do
    if BPADEMO_ENV=$env "$f" --dry-run > "/tmp/dry_${env}_${n}.log" 2>&1; then echo "  OK    stage ${n} dry-run in ${env}"
    else echo "  FAIL  stage ${n} dry-run in ${env}"; tail -10 "/tmp/dry_${env}_${n}.log"; FAILED+=("dry-run ${n} ${env}"); fi
  done
done
[ -n "$STEPS" ] || echo "  no stage to dry-run"

if [ ${#FAILED[@]} -gt 0 ]; then say "FAILED: ${FAILED[*]}"; exit 1; fi
say "All checks passed"
