#!/usr/bin/env bash
# Stage 02 (plan 1.1-1.3): synthetic data in S3, Athena tables, detection SQL, rule scoring.
# Creates (tagged Project=BPADemo, Stage=02):
#   S3 bucket   bpademo-data-<account>-eu-north-1   (private, public access blocked)
#   Glue DB     bpademo                              (12 tables through Athena: 10 JSON, 2 Parquet)
#   Athena WG   BPADemo-Workgroup                    (100 MB scan cap per query)
#   Parameters  /BPADemo/data/{bucket,glue_db,athena_wg}
# Well-Architected fixes built in: Parquet for the two large tables (fix 9), Athena results expire
# after ${ATHENA_RESULTS_EXPIRY_DAYS} days (fix 9), every resource tagged for cost allocation (fix 10).
# Cost: ~45 MB of S3 and Athena scans well under 1 GB: pennies.
# Done when: the three detection counts print and `listing` can be queried in Athena.
# Usage: ./stages/02_data.sh [--dry-run]
STAGE=02; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"

log "1. Bucket ${DATA_BUCKET}"
if aws s3api head-bucket --bucket "$DATA_BUCKET" 2>/dev/null; then ok "exists"
else
  run aws s3api create-bucket --bucket "$DATA_BUCKET" --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
  run aws s3api put-public-access-block --bucket "$DATA_BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  run aws s3api put-bucket-tagging --bucket "$DATA_BUCKET" \
    --tagging "TagSet=[{Key=Project,Value=${TAG_PROJECT}},{Key=Stage,Value=${STAGE}}]"
  created "created"
fi
# Athena results are scratch output: expire them (applied on every run, so it also fixes older buckets)
run aws s3api put-bucket-lifecycle-configuration --bucket "$DATA_BUCKET" --lifecycle-configuration \
  "{\"Rules\":[{\"ID\":\"${PREFIX}-expire-athena-results\",\"Status\":\"Enabled\",\"Filter\":{\"Prefix\":\"athena-results/\"},\"Expiration\":{\"Days\":${ATHENA_RESULTS_EXPIRY_DAYS}}}]}"
created "athena-results/ expire after ${ATHENA_RESULTS_EXPIRY_DAYS} days"

log "2. Generate data and upload (the answer key goes to truth/, outside the query path)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] generate ./data and ./parquet, sync to s3://${DATA_BUCKET}/data/, /parquet/ and /truth/"
else
  rm -rf "${ROOT_DIR}/data" && python3 data_gen/generate.py --out "${ROOT_DIR}/data"
  aws s3 sync "${ROOT_DIR}/data" "s3://${DATA_BUCKET}/data/" --exclude "_truth/*" --delete --only-show-errors
  aws s3 sync "${ROOT_DIR}/data/_truth" "s3://${DATA_BUCKET}/truth/" --only-show-errors
  ok "uploaded"
  # Parquet copies of the two large tables (fix 9), written locally with DuckDB
  python3 -c "import duckdb" 2>/dev/null || pip3 install --quiet duckdb
  python3 data_gen/to_parquet.py --data "${ROOT_DIR}/data" --out "${ROOT_DIR}/parquet"
  aws s3 sync "${ROOT_DIR}/parquet" "s3://${DATA_BUCKET}/parquet/" --delete --only-show-errors
  ok "Parquet uploaded"
fi

log "3. Athena workgroup ${ATHENA_WG}"
if aws athena get-work-group --work-group "$ATHENA_WG" >/dev/null 2>&1; then ok "exists"
else
  # shellcheck disable=SC2046
  run aws athena create-work-group --name "$ATHENA_WG" --configuration \
"ResultConfiguration={OutputLocation=s3://${DATA_BUCKET}/athena-results/},EnforceWorkGroupConfiguration=true,BytesScannedCutoffPerQuery=104857600" \
    --tags $(tags_kv) >/dev/null
  created "created (100 MB per-query scan cap)"
fi

run_q() {  # run one statement and wait; second argument "db" sets the database context
  local q="$1" id state ctx=()
  [ "${2:-}" = "db" ] && ctx=(--query-execution-context "Database=${GLUE_DB}")
  id=$(aws athena start-query-execution --work-group "$ATHENA_WG" --query-string "$q" "${ctx[@]}" \
        --query QueryExecutionId --output text)
  while true; do
    state=$(aws athena get-query-execution --query-execution-id "$id" --query QueryExecution.Status.State --output text)
    case "$state" in SUCCEEDED) break ;; FAILED|CANCELLED)
      aws athena get-query-execution --query-execution-id "$id" \
        --query QueryExecution.Status.StateChangeReason --output text >&2; return 1 ;; esac
    sleep 1
  done
  echo "$id"
}

log "4. Glue database ${GLUE_DB} and tables"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] run sql/ddl.sql, MSCK REPAIR each partitioned table, create Parquet tables (sql/parquet.sql), tag the database"
else
  sed -e "s/\${DB}/${GLUE_DB}/g" -e "s/\${BUCKET}/${DATA_BUCKET}/g" sql/ddl.sql | grep -v '^--' \
    | awk 'BEGIN{RS=";"} {gsub(/^[ \n]+|[ \n]+$/,""); if (length($0)) print $0 "\x00"}' \
    | while IFS= read -r -d '' stmt; do run_q "$stmt" >/dev/null; done
  for t in tenant brand product map_policy seller_authorisation listing price_observation_raw buybox_observation_raw; do
    run_q "MSCK REPAIR TABLE ${GLUE_DB}.${t}" >/dev/null
  done
  # Parquet tables over the files uploaded in step 2 (fix 9)
  sed -e "s/\${DB}/${GLUE_DB}/g" -e "s/\${BUCKET}/${DATA_BUCKET}/g" sql/parquet.sql | grep -v '^--' \
    | awk 'BEGIN{RS=";"} {gsub(/^[ \n]+|[ \n]+$/,""); if (length($0)) print $0 "\x00"}' \
    | while IFS= read -r -d '' stmt; do run_q "$stmt" >/dev/null; done
  for t in price_observation buybox_observation; do run_q "MSCK REPAIR TABLE ${GLUE_DB}.${t}" >/dev/null; done
  aws glue tag-resource --resource-arn "arn:aws:glue:${REGION}:${ACCOUNT}:database/${GLUE_DB}" \
    --tags-to-add "Project=${TAG_PROJECT},Stage=${STAGE}"
  ok "12 tables created (price_observation and buybox_observation as Parquet)"
fi

log "5. Save IDs for later stages"
put_param data/bucket    "$DATA_BUCKET"
put_param data/glue_db   "$GLUE_DB"
put_param data/athena_wg "$ATHENA_WG"

log "6. Smoke test: detection SQL in Athena"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] count rows of the three detection queries"
else
  count_of() {
    local id; id=$(run_q "SELECT COUNT(*) FROM ( $(grep -v '^--' "$1" | sed '/ORDER BY/d') )" db)
    aws athena get-query-results --query-execution-id "$id" --query 'ResultSet.Rows[1].Data[0].VarCharValue' --output text
  }
  echo "  Rows in listing:                       $(id=$(run_q "SELECT COUNT(*) FROM listing" db); aws athena get-query-results --query-execution-id "$id" --query 'ResultSet.Rows[1].Data[0].VarCharValue' --output text)"
  echo "  MAP violations (seller x day x area):  $(count_of sql/map_violations.sql)"
  echo "  MAP violations, naive rule:            $(count_of sql/map_violations_naive.sql)"
  echo "  Unauthorised brand-seller pairs:       $(count_of sql/unauthorised_sellers.sql)"
fi

log "7. Score the rules against the answer key (local, DuckDB)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] pip install duckdb; python3 eval/evaluate_rules.py --data ./data"
else
  python3 eval/evaluate_rules.py --data "${ROOT_DIR}/data"
fi

log "Done. Next: ./stages/03_evidence_rag.sh   (see everything so far: ./list_resources.sh)"
