#!/usr/bin/env bash
# The tenant list for the stage scripts, read from tenants/<tenant_id>/tenant.json (stage F02).
# Sourced by lib/names.sh. Stops the stage if the tenant config is invalid.
_TENANTS_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tenants/tenants.py"
tenant_cfg() { python3 "$_TENANTS_PY" "$@"; }
TENANT_IDS="$(tenant_cfg ids | tr '\n' ' ' | sed 's/ $//')" \
  || { echo "STOPPED: tenant config is invalid; run: python3 tenants/tenants.py validate" >&2; exit 1; }
[ -n "$TENANT_IDS" ] || { echo "STOPPED: no tenants in tenants/" >&2; exit 1; }
# The analyst test user of each tenant, and its tenant: "bpademo-alpha t_alpha" lines.
TENANT_USERS="$(tenant_cfg users)"
# The tenant whose own agent calls BPADemo over MCP (stage 10).
CUSTOMER_TENANT=""
for _t in $TENANT_IDS; do
  if [ "$(tenant_cfg get "$_t" customer_agent 2>/dev/null || true)" = true ]; then CUSTOMER_TENANT="$_t"; break; fi
done
# tenants_with <flag>: the tenants whose tenant.json sets that flag to true, space-separated.
tenants_with() {
  local out="" t
  for t in $TENANT_IDS; do
    if [ "$(tenant_cfg get "$t" "$1" 2>/dev/null || true)" = true ]; then out="${out:+${out} }${t}"; fi
  done
  echo "$out"
}
# tenant_value <tenant> <field>: one field, or nothing when the tenant does not set it.
tenant_value() { tenant_cfg get "$1" "$2" 2>/dev/null || true; }
# tenant_of_user <user>: the tenant of an analyst test user, or nothing.
tenant_of_user() { awk -v u="$1" '$1 == u {print $2}' <<<"$TENANT_USERS" || true; }
