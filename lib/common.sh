#!/usr/bin/env bash
# Shared helpers for every BPADemo script. Usage at the top of a stage:
#   STAGE=02; source "$(dirname "$0")/../lib/common.sh" "$@"
# Options every stage accepts:  --dry-run   show what would be created, create nothing
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY_RUN=0
for arg in "$@"; do [ "$arg" = "--dry-run" ] && DRY_RUN=1; done

# shellcheck source=names.sh
source "${ROOT_DIR}/lib/names.sh"
STAGE="${STAGE:-00}"

log()  { printf '\n== %s\n' "$*"; }
ok()   { printf '  OK      %s\n' "$*"; }
warn() { printf '  WARN    %s\n' "$*"; }
fail() { printf '  FAIL    %s\n' "$*"; }
die()  { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }

# Run a command that creates or changes something; in --dry-run, only print it.
run() {
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] %s\n' "$*" >&2; else "$@"; fi
}
# Say a resource was created, except in a dry run.
created() { [ "$DRY_RUN" = 1 ] || ok "$@"; }

# Stop unless we are in Just Ship It, in Stockholm.
require_context() {
  [ "$REGION" = "$EXPECTED_REGION" ] || die "region is ${REGION}; run with AWS_REGION=${EXPECTED_REGION}"
  [ -n "$EXPECTED_ACCOUNT" ] || die "no target account: set BPADEMO_ACCOUNT or write it in config/local.env (see config/local.env.example)"
  if [ "$ACCOUNT" != "$EXPECTED_ACCOUNT" ] && [ "${ALLOW_OTHER_ACCOUNT:-0}" != 1 ]; then
    die "account is ${ACCOUNT}, expected ${EXPECTED_ACCOUNT}. Set ALLOW_OTHER_ACCOUNT=1 to override."
  fi
  printf 'Account %s, region %s, stage %s%s\n' "$ACCOUNT" "$REGION" "$STAGE" "$([ "$DRY_RUN" = 1 ] && echo ' (dry run)')"
  if [ "$BPADEMO_ENV" = prod ]; then
    printf 'Environment: PRODUCTION (names %s..., parameters %s/)\n' "$PREFIX" "$PARAM_ROOT"
  else
    printf 'Environment: %s (names %s..., parameters %s/; production is not touched)\n' "$BPADEMO_ENV" "$PREFIX" "$PARAM_ROOT"
  fi
}

# Tags in the two shapes the AWS CLI uses.
tags_kv()   { printf 'Key=Project,Value=%s Key=Stage,Value=%s' "$TAG_PROJECT" "$STAGE"; }   # most services
tags_map()  { printf '{"Project":"%s","Stage":"%s"}' "$TAG_PROJECT" "$STAGE"; }              # map-style services

# Parameter Store: IDs that later stages need, under /BPADemo/<name>.
put_param() {  # put_param data/bucket my-bucket
  local name="${PARAM_ROOT}/$1" value="$2"
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] parameter %s = %s\n' "$name" "$value"; return; fi
  if aws ssm get-parameter --name "$name" >/dev/null 2>&1; then
    aws ssm put-parameter --name "$name" --value "$value" --type String --overwrite >/dev/null
  else
    # shellcheck disable=SC2046
    aws ssm put-parameter --name "$name" --value "$value" --type String --tags $(tags_kv) >/dev/null
  fi
  ok "parameter ${name} = ${value}"
}
get_param() { aws ssm get-parameter --name "${PARAM_ROOT}/$1" --query Parameter.Value --output text 2>/dev/null || true; }

# Read-only check: OK if the call works, DENIED if a policy blocks it, FAIL otherwise.
check() {
  local label="$1"; shift
  local out; out="$("$@" 2>&1)" && { ok "$label"; return 0; }
  if echo "$out" | grep -q 'explicit deny'; then fail "${label}: blocked by a policy"; else fail "${label}: $(echo "$out" | head -c 140)"; fi
  return 1
}

# Well-Architected fix 9: logs are kept LOG_RETENTION_DAYS, not forever.
# ensure_log_group /BPADemo/agent   creates a tagged log group with retention (or fixes retention)
ensure_log_group() {
  local g="$1"
  if ! aws logs describe-log-groups --log-group-name-prefix "$g" --query "logGroups[?logGroupName=='$g'] | length(@)" --output text | grep -q '^1$'; then
    run aws logs create-log-group --log-group-name "$g" --tags "Project=${TAG_PROJECT},Stage=${STAGE}"
  fi
  run aws logs put-retention-policy --log-group-name "$g" --retention-in-days "$LOG_RETENTION_DAYS"
  created "log group ${g} (${LOG_RETENTION_DAYS}-day retention)"
}
# Log groups that AWS creates for us (Lambda, AgentCore, CodeBuild) get the same retention.
apply_log_retention() {
  local g
  for g in $(aws logs describe-log-groups --query "logGroups[?contains(logGroupName,'${PREFIX}') && retentionInDays!=\`${LOG_RETENTION_DAYS}\`].logGroupName" --output text); do
    run aws logs put-retention-policy --log-group-name "$g" --retention-in-days "$LOG_RETENTION_DAYS"
    created "retention ${LOG_RETENTION_DAYS} days on ${g}"
  done
}
