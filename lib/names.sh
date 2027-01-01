#!/usr/bin/env bash
# Every BPADemo resource name, in one place. Sourced by every stage, list_resources.sh and teardown.sh.
#
# Convention
#   - Every name starts with "BPADemo" (or "bpademo" where AWS requires lowercase:
#     S3 and S3 Vectors buckets, Glue databases, ECR repositories, the Cognito domain).
#   - AgentCore names allow no hyphens, so they use "BPADemo_" (PREFIX_AC).
#   - Staging (BPADEMO_ENV=stg) uses BPADemo-stg / bpademo-stg / BPADemo_stg (see Environment below).
#   - Every resource that supports tags carries Project=BPADemo and Stage=<NN>.
#   - IDs that later stages need are saved in Parameter Store under /BPADemo/...

# ---- Environment (stage F03) ----
# BPADEMO_ENV=prod (the default) is the live app. BPADEMO_ENV=stg builds a separate copy in the same account for
# trying changes first: every name gains "-stg" ("_stg" for AgentCore), so the two never share a resource, and a
# staging role can only reach staging resources. Cognito groups and the OAuth scope keep their names: they live
# inside each environment's own user pool.
BPADEMO_ENV="${BPADEMO_ENV:-prod}"
case "$BPADEMO_ENV" in
  prod) PREFIX="BPADemo";     PREFIX_LC="bpademo";     PREFIX_AC="BPADemo";     GLUE_DB="bpademo" ;;
  stg)  PREFIX="BPADemo-stg"; PREFIX_LC="bpademo-stg"; PREFIX_AC="BPADemo_stg"; GLUE_DB="bpademo_stg" ;;
  *) echo "STOPPED: BPADEMO_ENV must be prod or stg, not '${BPADEMO_ENV}'" >&2; exit 1 ;;
esac
TAG_PROJECT="${PREFIX}"           # Project=BPADemo or Project=BPADemo-stg: listing and teardown never mix them
EXPECTED_REGION="eu-north-1"      # the organisation's region policy allows full use only here
# The target account is not kept in the repository: set BPADEMO_ACCOUNT, or write it in config/local.env
# (ignored by git; copy config/local.env.example).
_NAMES_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ -f "${_NAMES_DIR}/../config/local.env" ] && source "${_NAMES_DIR}/../config/local.env"
EXPECTED_ACCOUNT="${BPADEMO_ACCOUNT:-}"

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$EXPECTED_REGION}}"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
PARAM_ROOT="/${PREFIX}"
# ---- Stage 13: AWS Context (Ireland) ----
CTX_BUCKET_PREFIX="${PREFIX_LC}-context"    # + -<account>-<region>
CTX_GLUE_PREFIX="${GLUE_DB}_ctx_"           # + <tenant>: the per-tenant Glue copies AWS Context reads
# Passed to every Python helper and local agent run, so code outside the stage scripts uses the same names.
export BPADEMO_ENV BPADEMO_PREFIX="$PREFIX" BPADEMO_PREFIX_LC="$PREFIX_LC" BPADEMO_PARAM_ROOT="$PARAM_ROOT"

# ---- Well-Architected settings shared by every stage (see the scorecard doc, fixes 1-10) ----
MODEL_PRIMARY="eu.amazon.nova-pro-v1:0"                       # fix 3: primary model
MODEL_FALLBACK="eu.anthropic.claude-haiku-4-5-20251001-v1:0"  # fix 3: used on throttling or error
MODEL_JUDGE="eu.anthropic.claude-haiku-4-5-20251001-v1:0"     # a different model checks the answer
MODEL_CHEAP="eu.amazon.nova-lite-v1:0"                        # fix 8: candidate for simple steps
EMBED_MODEL="amazon.titan-embed-text-v2:0"
TOOL_TIMEOUT_SECONDS=20          # fix 3: every tool call and Athena query
TOOL_MAX_RETRIES=3               # fix 3: exponential backoff
TOOL_MAX_ROWS=200                # fix 2: cap on rows a tool returns
LATENCY_FIRST_TOKEN_SECONDS=3    # fix 8: performance targets checked in stage 11
LATENCY_ANSWER_SECONDS=20
LOG_RETENTION_DAYS=14            # fix 9: every BPADemo log group
ATHENA_RESULTS_EXPIRY_DAYS=7     # fix 9: lifecycle rule on athena-results/
AUDIT_RETENTION_DAYS=30          # fix 5: Object Lock (governance mode) on the audit bucket

# ---- Stage 02: data and rules ----
DATA_BUCKET="${PREFIX_LC}-data-${ACCOUNT}-${REGION}"   # data/, parquet/, truth/, athena-results/, evidence/, eval/
# GLUE_DB is set with the environment above (Glue and Athena names take underscores, not hyphens)
ATHENA_WG="${PREFIX}-Workgroup"

# ---- Stage 03: evidence and RAG ----
VECTOR_BUCKET="${PREFIX_LC}-vectors-${ACCOUNT}"
VECTOR_INDEX="${PREFIX_LC}-evidence-index"
KB_NAME="${PREFIX}-EvidenceKB"
KB_DATA_SOURCE="${PREFIX}-EvidenceDocs"
KB_ROLE="${PREFIX}-KB-Role"

# ---- Stage 04: tools ----
TOOLS_ROLE="${PREFIX}-Tools-Role"
TOOL_FN_PREFIX="${PREFIX}-Tool-"        # e.g. BPADemo-Tool-SearchListings

# ---- Stage 05: guardrail ----
GUARDRAIL_NAME="${PREFIX}-Guardrail"

# ---- Stage 06: auth and gateway ----
USER_POOL="${PREFIX}-UserPool"
APPROVER_GROUP="BPADemo-Approvers"      # fix 10: MFA required. Same name in staging: groups live inside each pool
COGNITO_DOMAIN="${PREFIX_LC}-${ACCOUNT}"
GATEWAY_NAME="${PREFIX}-Gateway"
GATEWAY_ROLE="${PREFIX}-Gateway-Role"
APP_CLIENT="${PREFIX}-AppClient"
TENANT_GROUP_PREFIX="BPADemo-Tenant-"     # fix 1: BPADemo-Tenant-t_alpha; the token's group decides the tenant (both pools)
TENANT_HEADER="x-bpademo-tenant"          # fix 1: set only by the interceptor, read only by the tools
INTERCEPTOR_FN="${PREFIX}-GatewayInterceptor"
INTERCEPTOR_ROLE="${PREFIX}-Interceptor-Role"
# shellcheck source=tenants.sh
source "$(dirname "${BASH_SOURCE[0]}")/tenants.sh"   # TENANT_IDS, TENANT_USERS, CUSTOMER_TENANT (stage F02)
# machine test users, one analyst per tenant plus one with no group; passwords random, never stored
TEST_USERS="$(awk '{print $1}' <<<"$TENANT_USERS" | tr '\n' ' ')bpademo-nogroup"

# ---- Stage 07: agent runtime, observability ----
RUNTIME_NAME="${PREFIX_AC}_Agent"
AGENT_ROLE="${PREFIX}-Agent-Role"
ECR_REPO="${PREFIX_LC}-agent"
PROMPT_VERSION_PARAM="agent/prompt_version"   # fix 4: recorded in every trace
DASHBOARD="${PREFIX}-Dashboard"               # fix 7
ALARM_PREFIX="${PREFIX}-Alarm-"               # fix 7: Errors, Throttles, JudgeFails, Latency
ALERT_TOPIC="${PREFIX}-Alerts"                # fix 7: SNS topic that emails alarms

# ---- Stage 08: approval ----
TABLE_DRAFTS="${PREFIX}-Drafts"
TABLE_APPROVALS="${PREFIX}-Approvals"
TABLE_SETTINGS="${PREFIX}-Settings"     # holds the kill switch
AUDIT_BUCKET="${PREFIX_LC}-audit-${ACCOUNT}-${REGION}"   # fix 5: versioned, Object Lock
STATE_MACHINE="${PREFIX}-ApprovalFlow"
APPROVAL_ROLE="${PREFIX}-Approval-Role"          # the Step Functions workflow
NOTICES_ROLE="${PREFIX}-Notices-Role"            # the draft_notice tool (writes drafts, starts the workflow)
STEPS_ROLE="${PREFIX}-ApprovalSteps-Role"        # workflow steps: audit records, approval tasks
APPROVE_ROLE="${PREFIX}-Approve-Role"            # an approver's decision
DRAFT_FN="${TOOL_FN_PREFIX}DraftNotice"          # behind the gateway; hidden from the model
STEPS_FN="${PREFIX}-ApprovalSteps"
APPROVE_FN="${PREFIX}-ApproveNotice"             # called by the chat UI's API in stage 09
USER_HEADER="x-bpademo-user"                     # who asked: set by the interceptor from the token
KILL_SWITCH_KEY="kill_switch"
# in BPADemo-Approvers; no MFA, so they can reject but not approve; one per tenant (tenant.json users.approver_test)
APPROVER_TEST_USERS="$(for t in $TENANT_IDS; do tenant_value "$t" users.approver_test; done | tr '\n' ' ' | sed 's/ $//')"

# ---- Stage 09: chat UI ----
UI_BUCKET="${PREFIX_LC}-ui-${ACCOUNT}-${REGION}"
CHAT_API="${PREFIX}-ChatAPI"
CHAT_FN="${PREFIX}-ChatBackend"
UI_ROLE="${PREFIX}-UI-Role"

# ---- Stage 10: customer agent ----
CUSTOMER_RUNTIME="${PREFIX_AC}_CustomerAgent"   # (the customer's agent runs anywhere; here, in CloudShell)
MCP_RUNTIME="${PREFIX_AC}_McpServer"            # the BPA agent as an MCP server for customers' agents
MCP_ROLE="${PREFIX}-McpServer-Role"
CUSTOMER_CLIENT="${PREFIX}-Customer-${CUSTOMER_TENANT}" # machine identity (client credentials) for that tenant's own agent
CUSTOMER_SECRET="${PREFIX}/Customer-${CUSTOMER_TENANT}" # Secrets Manager: that client's ID and secret
RESOURCE_SERVER="bpademo"                    # OAuth scope bpademo/agent
TABLE_RATES="${PREFIX}-RateLimits"           # fix 10: per-tenant requests per minute
RATE_LIMIT_PER_MINUTE=10
