#!/usr/bin/env bash
# Stage 17 (F08): release a new tenant, and only that tenant. Run by the pipeline when a pull request adds
# tenants/<tenant_id>/tenant.json (pipeline/plan.py sets TENANTS), or by hand.
# Changes, for each tenant in TENANTS (nothing of any other tenant is uploaded, changed or deleted):
#   S3        data/<table>/tenant_id=<t>/, parquet/<table>/tenant_id=<t>/, evidence/<t>/ in the data bucket
#   Athena    the new partitions of the ten tenant tables (MSCK REPAIR adds missing partitions only)
#   Bedrock   one ingestion job on the evidence Knowledge Base (it embeds new documents; unchanged ones are skipped)
#   Cognito   group BPADemo-Tenant-<t>; the tenant's analyst test user and test approver (no email, no password
#             kept: the checks set a random one each time)
#   Lambda    DraftNotice gets the new tenant_names.json (the name the tenant signs notices with); code only
#   SSM       tenants/<t>/released (the users it made, so --remove takes out only what this stage added)
# Not done here: AWS Context (stage 13) for a tenant with "context": true; the stage says so.
# Safety: the tenant must be in tenants/ and valid; a tenant whose data is already in S3 is refused (--refresh
#   re-uploads that tenant alone); before anything is uploaded, the generated files of every other tenant are
#   compared with S3 and the stage stops if a single one would change.
# Rollback: TENANTS=<t> ./stages/17_tenant.sh --remove   deletes what this stage added for <t>. It refuses a
#   tenant this stage did not release (t_alpha and t_beta came from stages 02-08).
# Cost: pennies (embedding about 480 small documents with Titan v2; a few Athena statements; no model calls).
# Done when: the new tenant's analyst sees its own listings and evidence through the gateway, sees nothing of
#   Alpha's, and Alpha and Beta see nothing of the new tenant's.
# Usage: TENANTS="t_gamma" ./stages/17_tenant.sh [--dry-run] [--refresh | --remove]
MODE=release; ARGS=()
for x in "$@"; do case "$x" in --refresh) MODE=refresh;; --remove) MODE=remove;; *) ARGS+=("$x");; esac; done
STAGE=17; source "$(dirname "$0")/../lib/common.sh" "${ARGS[@]+"${ARGS[@]}"}"
require_context
cd "$ROOT_DIR"
[ -n "${TENANTS:-}" ] || die "set TENANTS to the new tenant IDs, for example TENANTS=t_gamma"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
TENANT_TABLES="tenant brand product map_policy seller_authorisation listing price_observation_raw buybox_observation_raw price_observation buybox_observation"
POOL_ID=$(get_param identity/user_pool_id)

run_q() {  # run one Athena statement and wait (as stage 02)
  local id state
  id=$(aws athena start-query-execution --work-group "$ATHENA_WG" --query-string "$1" --query QueryExecutionId --output text) || return 1
  while true; do
    state=$(aws athena get-query-execution --query-execution-id "$id" --query QueryExecution.Status.State --output text)
    case "$state" in SUCCEEDED) return 0 ;; FAILED|CANCELLED)
      aws athena get-query-execution --query-execution-id "$id" --query QueryExecution.Status.StateChangeReason --output text >&2; return 1 ;; esac
    sleep 1
  done
}
in_s3() {  # true only when S3 answers and the prefix holds a file (a failed read is not "released")
  local n; n=$(aws s3api list-objects-v2 --bucket "$DATA_BUCKET" --prefix "$1" --max-keys 1 --query KeyCount --output text 2>/dev/null || true)
  [[ "$n" =~ ^[1-9] ]]
}
ingest() {  # one ingestion job on the evidence Knowledge Base, and wait
  local kb ds job st
  kb=$(get_param rag/kb_id); ds=$(get_param rag/data_source_id)
  [ -n "$kb" ] && [ -n "$ds" ] || die "stage 03 has not run (no rag/kb_id)"
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] start an ingestion job on ${kb} and wait"; return; fi
  job=$(aws bedrock-agent start-ingestion-job --knowledge-base-id "$kb" --data-source-id "$ds" --query ingestionJob.ingestionJobId --output text)
  for i in $(seq 1 120); do
    st=$(aws bedrock-agent get-ingestion-job --knowledge-base-id "$kb" --data-source-id "$ds" --ingestion-job-id "$job" --query ingestionJob.status --output text)
    case "$st" in COMPLETE|FAILED|STOPPED) break ;; esac
    [ $((i % 6)) = 0 ] && echo "  still ingesting (${st})"; sleep 10
  done
  [ "$st" = COMPLETE ] || die "ingestion ${st}"
  ok "ingestion complete: $(aws bedrock-agent get-ingestion-job --knowledge-base-id "$kb" --data-source-id "$ds" --ingestion-job-id "$job" \
      --query 'ingestionJob.statistics.[numberOfNewDocumentsIndexed,numberOfModifiedDocumentsIndexed,numberOfDocumentsDeleted]' --output text | \
      awk '{print $1 " new, " $2 " modified, " $3 " deleted"}')"
}

for t in $TENANTS; do
  [[ "$t" =~ ^t_[a-z]{1,20}$ ]] || die "not a tenant ID: ${t} (t_ and 1 to 20 lower-case letters, as the tools accept)"
  case "$t" in t_alpha|t_beta) die "${t} came from stages 02-08; this stage never changes it" ;; esac
done

# ---------------------------------------------------------------------------------------------------------------
if [ "$MODE" = remove ]; then
  log "Remove tenants ${TENANTS} (only what stage 17 added)"
  for t in $TENANTS; do
    USERS=$(get_param "tenants/${t}/released")
    [ -n "$USERS" ] || die "${t} was not released by stage 17 (no ${PARAM_ROOT}/tenants/${t}/released); nothing removed"
    for d in data parquet; do
      for tb in $(aws s3 ls "s3://${DATA_BUCKET}/${d}/" | awk '/PRE/ {print $2}'); do
        if in_s3 "${d}/${tb}tenant_id=${t}/"; then run aws s3 rm "s3://${DATA_BUCKET}/${d}/${tb}tenant_id=${t}/" --recursive --only-show-errors; fi
      done
    done
    run aws s3 rm "s3://${DATA_BUCKET}/evidence/${t}/" --recursive --only-show-errors
    for tb in $TENANT_TABLES; do
      if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] ALTER TABLE ${GLUE_DB}.${tb} DROP IF EXISTS PARTITION (tenant_id='${t}')"
      else run_q "ALTER TABLE ${GLUE_DB}.${tb} DROP IF EXISTS PARTITION (tenant_id='${t}')" || die "could not drop ${tb}'s partition"; fi
    done
    for u in $USERS; do
      run aws cognito-idp admin-delete-user --user-pool-id "$POOL_ID" --username "$u"
    done
    run aws cognito-idp delete-group --user-pool-id "$POOL_ID" --group-name "${TENANT_GROUP_PREFIX}${t}"
    run aws ssm delete-parameter --name "${PARAM_ROOT}/tenants/${t}/released"
    created "${t}: data, evidence, partitions, users and group removed"
  done
  ingest   # takes the deleted documents out of the index
  warn "DraftNotice keeps the removed tenant's notice name until the next stage 08 or 17 run (harmless: no user can act for it)"
  log "Done. ${TENANTS} removed."
  exit 0
fi

# ---------------------------------------------------------------------------------------------------------------
log "1. The tenant config"
python3 tenants/tenants.py validate >/dev/null || die "the tenant config is invalid: python3 tenants/tenants.py validate"
declare -A ANALYST APPROVER
for t in $TENANTS; do
  [ -f "tenants/${t}/tenant.json" ] || die "no tenants/${t}/tenant.json"
  ANALYST[$t]=$(tenant_value "$t" users.analyst); APPROVER[$t]=$(tenant_value "$t" users.approver_test)
  [ -n "${ANALYST[$t]}" ] || die "${t} has no analyst test user"
  if in_s3 "data/tenant/tenant_id=${t}/" && [ "$MODE" != refresh ]; then
    # A re-run for a tenant this stage released (a retried pipeline run): the same generated files go up again,
    # the ingestion skips unchanged documents and the checks run again. Any other tenant with data is refused.
    [ -n "$(get_param "tenants/${t}/released")" ] \
      || die "${t}'s data is already in s3://${DATA_BUCKET}/data/ and stage 17 did not release it; use --refresh to upload that tenant again"
    warn "${t} was released by stage 17 before: this re-run uploads the same files again"
  fi
  ok "${t}: $(tenant_value "$t" name), analyst ${ANALYST[$t]}${APPROVER[$t]:+, test approver ${APPROVER[$t]}}"
done
OTHERS=""; for t in $TENANT_IDS; do [[ " $TENANTS " == *" $t "* ]] || OTHERS="${OTHERS:+${OTHERS} }${t}"; done
echo "  other tenants, left as they are: ${OTHERS:-none}"

log "2. Generate the data and evidence (fixed seeds), and compare the other tenants with S3"
python3 -c "import duckdb" 2>/dev/null || pip3 install --quiet duckdb
python3 data_gen/generate.py --out "$WORK/data" >/dev/null
python3 data_gen/evidence_gen.py --data "$WORK/data" --out "$WORK/evidence" >/dev/null
python3 data_gen/to_parquet.py --data "$WORK/data" --out "$WORK/parquet" >/dev/null
for t in $TENANTS; do
  [ -d "$WORK/evidence/${t}/listings" ] && [ -d "$WORK/data/listing/tenant_id=${t}" ] || die "the generator made nothing for ${t}"
  ok "${t}: $(cat "$WORK"/data/listing/tenant_id="${t}"/*.jsonl | wc -l) listings, $(ls "$WORK/evidence/${t}"/*/*.txt | wc -l) evidence documents"
done
# Each other tenant's generated data must be byte for byte what S3 holds (the ETag of a small upload is its MD5;
# a file uploaded in parts has none and is compared by size). Their evidence is never uploaded by this stage, so it
# is not compared (production's was written by an earlier generator run; see docs/F08.md).
if [ -n "$OTHERS" ]; then
  CMP=0
  python3 - "$DATA_BUCKET" "$WORK" "$OTHERS" > "$WORK/cmp.txt" 2>&1 <<'PY' || CMP=$?
import boto3, hashlib, os, sys
bucket, work, others = sys.argv[1], sys.argv[2], sys.argv[3].split()
s3 = boto3.client("s3")
remote = {}
for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="data/"):
    for o in page.get("Contents", []):
        remote[o["Key"]] = (o["ETag"].strip('"'), o["Size"])
bad, n = [], 0
for root, _, files in os.walk(os.path.join(work, "data")):
    if not any(f"tenant_id={t}" in root for t in others):
        continue
    for f in files:
        p = os.path.join(root, f)
        key = "data/" + os.path.relpath(p, os.path.join(work, "data"))
        body = open(p, "rb").read()
        etag, size = remote.get(key, (None, None))
        same = etag == hashlib.md5(body).hexdigest() or ("-" in (etag or "") and size == len(body))
        n += 1
        if not same:
            bad.append(key)
print(f"  {n} files of {', '.join(others)} compared; {len(bad)} would change")
for k in bad[:10]:
    print("   ", k)
sys.exit(1 if bad else 0)
PY
  if [ "$CMP" = 0 ]; then ok "$(sed 's/^ *//' "$WORK/cmp.txt")"
  elif [ "$DRY_RUN" = 1 ]; then warn "the comparison with S3 did not pass in the dry-run: $(tail -3 "$WORK/cmp.txt" | tr '\n' ' ')"
  else cat "$WORK/cmp.txt"; die "the generator would change another tenant's data, or S3 could not be read; nothing was uploaded"; fi
fi

log "3. Upload the new tenants' files only"
for t in $TENANTS; do
  for d in data parquet; do
    for dir in "$WORK/$d"/*/tenant_id="${t}"; do
      [ -d "$dir" ] || continue
      rel=${dir#"$WORK/"}
      run aws s3 sync "$dir" "s3://${DATA_BUCKET}/${rel}/" --delete --only-show-errors
    done
  done
  run aws s3 sync "$WORK/evidence/${t}" "s3://${DATA_BUCKET}/evidence/${t}/" --delete --only-show-errors
  created "${t}: data, Parquet and evidence uploaded"
done

log "4. Athena partitions"
for tb in $TENANT_TABLES; do
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] MSCK REPAIR TABLE ${GLUE_DB}.${tb}"
  else run_q "MSCK REPAIR TABLE ${GLUE_DB}.${tb}" || die "could not add ${tb}'s partitions"; fi
done
created "partitions added for ${TENANTS}"

log "5. Evidence Knowledge Base"
ingest

log "6. Sign-in: group and test users"
[ -n "$POOL_ID" ] || die "stage 06 has not run (no identity/user_pool_id)"
for t in $TENANTS; do
  g="${TENANT_GROUP_PREFIX}${t}"
  if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] group ${g}; test user ${ANALYST[$t]} in ${g}${APPROVER[$t]:+; test approver ${APPROVER[$t]} in ${APPROVER_GROUP} and ${g}} (no email, no password kept)"
  else
    aws cognito-idp get-group --user-pool-id "$POOL_ID" --group-name "$g" >/dev/null 2>&1 \
      || { aws cognito-idp create-group --user-pool-id "$POOL_ID" --group-name "$g" --description "BPADemo" >/dev/null; ok "group ${g}"; }
    for u in ${ANALYST[$t]} ${APPROVER[$t]}; do
      aws cognito-idp admin-get-user --user-pool-id "$POOL_ID" --username "$u" >/dev/null 2>&1 \
        || { aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username "$u" --message-action SUPPRESS >/dev/null; ok "test user ${u}"; }
      aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "$u" --group-name "$g"
    done
    if [ -n "${APPROVER[$t]}" ]; then
      aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL_ID" --username "${APPROVER[$t]}" --group-name "$APPROVER_GROUP"
    fi
  fi
done

log "7. DraftNotice: the new notice names (only tenant_names.json changes in the deployed package)"
if URL=$(aws lambda get-function --function-name "$DRAFT_FN" --query Code.Location --output text 2>/dev/null); then
  tenant_cfg names-json > "$WORK/tenant_names.json"
  curl -sSf -o "$WORK/live.zip" "$URL" || die "could not download ${DRAFT_FN}'s package"
  python3 - "$WORK/live.zip" "$WORK/tenant_names.json" "$WORK/notices.zip" <<'PY' || die "could not rebuild ${DRAFT_FN}'s package"
import sys, zipfile
src, names, dst = sys.argv[1:]
with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        if item.filename != "tenant_names.json":
            zout.writestr(item, zin.read(item.filename))
    zout.write(names, "tenant_names.json")
PY
  if cmp -s <(unzip -p "$WORK/live.zip" tenant_names.json | python3 -m json.tool --sort-keys) <(python3 -m json.tool --sort-keys "$WORK/tenant_names.json"); then
    ok "${DRAFT_FN} already has these notice names"
  else
    run aws lambda update-function-code --function-name "$DRAFT_FN" --zip-file "fileb://$WORK/notices.zip" >/dev/null
    [ "$DRY_RUN" = 1 ] || aws lambda wait function-updated-v2 --function-name "$DRAFT_FN"
    created "${DRAFT_FN}: notice names for $(python3 -c "import json,sys; print(', '.join(json.load(open(sys.argv[1]))))" "$WORK/tenant_names.json")"
  fi
else
  warn "${DRAFT_FN} not found (stage 08 has not run): notices are not set up in this environment"
fi
for t in $TENANTS; do
  if [ "$(tenant_value "$t" context)" = true ]; then warn "${t} has \"context\": true; AWS Context is not set up by this stage: run ./stages/13_context.sh"; fi
done

log "8. Checks through the gateway (real tokens, MCP over HTTPS; no model)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] for ${TENANTS}: own listings and evidence, nothing of Alpha's; Alpha and Beta see nothing of theirs"
else
  sleep 5
  python3 gateway/tenant_checks.py --url "$(get_param gateway/url)" --pool "$POOL_ID" --client "$(get_param identity/client_id)" \
    --region "$REGION" --tenants "$TENANTS" || die "a tenant check failed"
fi

log "9. Record"
for t in $TENANTS; do put_param "tenants/${t}/released" "${ANALYST[$t]}${APPROVER[$t]:+ ${APPROVER[$t]}}"; done
log "Done. ${TENANTS} released. Take one out again: TENANTS=<id> ./stages/17_tenant.sh --remove"
