#!/usr/bin/env bash
# Well-Architected fix 10 (cost): turn Project and Stage into cost allocation tags, so the bill
# and Cost Explorer can split BPADemo spend by stage.
# Run this in the organisation's MANAGEMENT account, not in the BPADemo account: cost allocation tags are
# set for the whole organisation there. A tag key appears only after a tagged resource has been
# billed, which can take up to 24 hours after stage 02 first runs.
# Usage: ./billing/activate_cost_tags.sh [--dry-run]
set -euo pipefail
DRY_RUN=0; for a in "$@"; do [ "$a" = "--dry-run" ] && DRY_RUN=1; done
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
MGMT_ACCOUNT="$(aws organizations describe-organization --query Organization.MasterAccountId --output text 2>/dev/null || echo unknown)"
[ "$ACCOUNT" = "$MGMT_ACCOUNT" ] || { echo "STOPPED: run this in the management account (${MGMT_ACCOUNT}); this is ${ACCOUNT}." >&2; exit 1; }

echo "== Tag keys Billing has seen so far"
aws ce list-cost-allocation-tags --region us-east-1 --tag-keys Project Stage \
  --query 'CostAllocationTags[].[TagKey,Status]' --output text || true

if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] activate Project and Stage"; exit 0; fi
if aws ce update-cost-allocation-tags-status --region us-east-1 --cost-allocation-tags-status \
     TagKey=Project,Status=Active TagKey=Stage,Status=Active \
     --query 'Errors' --output text | grep -q .; then
  echo "  Not all keys could be activated yet. Billing has probably not seen them: try again in 24 hours."
else
  echo "  OK      Project and Stage are active cost allocation tags. Cost Explorer shows them within about 24 hours."
fi
