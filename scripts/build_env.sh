#!/usr/bin/env bash
# Build a non-production environment stage by stage: for each stage, a dry-run, a check that the dry-run
# names only that environment's resources, then the real run. Stops at the first problem; run it again
# with the stage it stopped at to carry on.
#
# Usage: BPADEMO_ENV=stg ./scripts/build_env.sh [FIRST] [LAST]      e.g. 03 16 (the default)
#
# Stage 07 needs ALERT_EMAIL and stage 09 UI_USER and UI_EMAIL. When they are not set, they are read from
# production (the alarm topic's email subscription, and the UI user and their email), so the same person
# gets staging's emails. Nothing is read from or written to production apart from those three values.
# Logs: ~/build_<env>_<NN>_dry.log and ~/build_<env>_<NN>.log; progress: ~/build_<env>.progress
set -uo pipefail
cd "$(dirname "$0")/.."
ENV_NAME="${BPADEMO_ENV:-prod}"
[ "$ENV_NAME" != prod ] || { echo "STOPPED: this script builds a non-production environment; set BPADEMO_ENV=stg" >&2; exit 1; }
FIRST="${1:-03}"; LAST="${2:-16}"
PROGRESS="$HOME/build_${ENV_NAME}.progress"
say() { printf '%s  %s\n' "$(date -u +%H:%M:%S)" "$*" | tee -a "$PROGRESS"; }

# Values from production, read only.
prod_param() { aws ssm get-parameter --name "/BPADemo/$1" --query Parameter.Value --output text 2>/dev/null; }
ACCT=$(aws sts get-caller-identity --query Account --output text)
if [ -z "${ALERT_EMAIL:-}" ]; then
  ALERT_EMAIL=$(aws sns list-subscriptions-by-topic --topic-arn "arn:aws:sns:eu-north-1:${ACCT}:BPADemo-Alerts" \
    --query "Subscriptions[?Protocol=='email'].Endpoint | [0]" --output text 2>/dev/null)
fi
if [ -z "${UI_USER:-}" ]; then UI_USER=$(prod_param ui/user); fi
if [ -z "${UI_EMAIL:-}" ] && [ -n "$UI_USER" ]; then
  UI_EMAIL=$(aws cognito-idp admin-get-user --user-pool-id "$(prod_param identity/user_pool_id)" --username "$UI_USER" \
    --query "UserAttributes[?Name=='email'].Value | [0]" --output text 2>/dev/null)
fi
export ALERT_EMAIL UI_USER UI_EMAIL
for v in ALERT_EMAIL UI_USER UI_EMAIL; do
  [ -n "${!v}" ] && [ "${!v}" != None ] || { echo "STOPPED: ${v} is not set and could not be read from production" >&2; exit 1; }
done

# A dry-run may mention production-style names only in these harmless forms: Cognito group names and test
# users (they live inside the environment's own user pool), header names, the OAuth scope, the metric
# namespace, and the word BPADemo in a description.
check_dry_run() {
  python3 - "$1" "$ENV_NAME" "$(python3 tenants/tenants.py users | awk '{print $1}' | tr '\n' ' ')" <<'PY'
import re, sys
log, env = sys.argv[1], sys.argv[2]
users = "|".join(re.escape(u[len("bpademo-"):]) for u in sys.argv[3].split() if u.startswith("bpademo-"))  # test users (F08)
allowed = re.compile(r"BPADemo-Tenant-|BPADemo-Approvers|x-bpademo-(tenant|user)|bpademo/agent|BPADemo/Agent|"
                     r"bpademo-(alpha|beta|nogroup|approver-\w+" + (f"|{users}" if users else "") + r")\b|"
                     r"BPADemo[ :]|bpademo-ui-|bpademo-api-|bpademo-url")
name = re.compile(r"(/?)(BPADemo|bpademo)(?=[-_/])(?![-_]" + re.escape(env) + r")")
bad = []
for n, line in enumerate(open(log, errors="replace"), 1):
    if "[dry-run]" not in line:
        continue
    rest = allowed.sub("", line)
    for m in name.finditer(rest):
        bad.append(f"  line {n}: ...{rest[max(0, m.start() - 40):m.end() + 40].strip()}...")
if bad:
    print("  the dry-run names something outside the environment:")
    print("\n".join(bad[:10]))
    sys.exit(1)
PY
}

say "building ${ENV_NAME}: stages ${FIRST} to ${LAST}"
for f in stages/[0-9][0-9]_*.sh; do
  n=$(basename "$f" | cut -c1-2)
  [[ "$n" < "$FIRST" || "$n" > "$LAST" ]] && continue
  say "stage ${n}: dry-run"
  if ! "$f" --dry-run > "$HOME/build_${ENV_NAME}_${n}_dry.log" 2>&1; then
    say "STOPPED at stage ${n}: the dry-run failed (see ~/build_${ENV_NAME}_${n}_dry.log)"; tail -5 "$HOME/build_${ENV_NAME}_${n}_dry.log"; exit 1
  fi
  grep -q "^Environment: ${ENV_NAME} " "$HOME/build_${ENV_NAME}_${n}_dry.log" \
    || { say "STOPPED at stage ${n}: the dry-run did not report environment ${ENV_NAME}"; exit 1; }
  if ! check_dry_run "$HOME/build_${ENV_NAME}_${n}_dry.log" | tee -a "$PROGRESS"; then
    say "STOPPED at stage ${n}: nothing was run for real"; exit 1
  fi
  say "stage ${n}: dry-run clean; running for real"
  if ! "$f" > "$HOME/build_${ENV_NAME}_${n}.log" 2>&1; then
    say "STOPPED at stage ${n}: the run failed (see ~/build_${ENV_NAME}_${n}.log)"; tail -8 "$HOME/build_${ENV_NAME}_${n}.log" | tee -a "$PROGRESS"; exit 1
  fi
  say "stage ${n}: done ($(grep -cE '^\s+OK' "$HOME/build_${ENV_NAME}_${n}.log") OK lines, $(grep -cE '^\s+WARN' "$HOME/build_${ENV_NAME}_${n}.log") warnings)"
done
say "finished: stages ${FIRST} to ${LAST} built in ${ENV_NAME}"
