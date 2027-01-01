#!/usr/bin/env bash
# Stage 03 (plan 2.3): evidence documents and a Bedrock Knowledge Base on S3 Vectors (the RAG part).
# Creates (tagged Project=BPADemo, Stage=03 where the service supports tags):
#   S3 objects   s3://bpademo-data-<account>-eu-north-1/evidence/   (962 documents with metadata)
#   S3 Vectors   bucket bpademo-vectors-<account>, index bpademo-evidence-index (1024-d, cosine)
#   IAM role     BPADemo-KB-Role   (Bedrock may read evidence/, embed with Titan v2, write the index; nothing else)
#   Bedrock KB   BPADemo-EvidenceKB with data source BPADemo-EvidenceDocs (one document = one chunk)
#   Parameters   /BPADemo/rag/{kb_id,data_source_id,vector_bucket,index_arn}
# Cost: embedding ~250k tokens with Titan Text Embeddings v2 and storing ~1,000 vectors: well under $0.10.
# Done when: a search for a subtle fake signal returns Alpha documents only, and the same search
#            filtered to Beta returns no Alpha documents.
# Usage: ./stages/03_evidence_rag.sh [--dry-run]
STAGE=03; source "$(dirname "$0")/../lib/common.sh" "$@"
require_context
cd "$ROOT_DIR"
[ -n "$(get_param data/bucket)" ] || die "stage 02 has not run: /BPADemo/data/bucket is missing"
[ -d "${ROOT_DIR}/data/listing" ] || die "no local ./data; run ./stages/02_data.sh first (it regenerates the data)"
EMBED_ARN="arn:aws:bedrock:${REGION}::foundation-model/${EMBED_MODEL}"
EMBED_DIM=1024

log "1. Evidence documents"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] generate ./evidence and sync to s3://${DATA_BUCKET}/evidence/"
else
  python3 data_gen/evidence_gen.py --data "${ROOT_DIR}/data" --out "${ROOT_DIR}/evidence"
  aws s3 sync "${ROOT_DIR}/evidence" "s3://${DATA_BUCKET}/evidence/" --delete --only-show-errors
  aws s3 cp "${ROOT_DIR}/data/_truth/evidence_truth.json" "s3://${DATA_BUCKET}/truth/evidence_truth.json" --only-show-errors
  ok "uploaded to evidence/ (answer key to truth/, outside the Knowledge Base)"
fi

log "2. S3 Vectors bucket ${VECTOR_BUCKET} and index ${VECTOR_INDEX}"
if aws s3vectors get-vector-bucket --vector-bucket-name "$VECTOR_BUCKET" >/dev/null 2>&1; then ok "bucket exists"
else
  if [ "$DRY_RUN" = 1 ]; then run aws s3vectors create-vector-bucket --vector-bucket-name "$VECTOR_BUCKET" --tags "$(tags_map)"
  else
    aws s3vectors create-vector-bucket --vector-bucket-name "$VECTOR_BUCKET" --tags "$(tags_map)" >/dev/null 2>&1 \
      || { aws s3vectors create-vector-bucket --vector-bucket-name "$VECTOR_BUCKET" >/dev/null; warn "vector bucket created without tags (tags not accepted here); it is still found by name"; }
    created "bucket created"
  fi
fi
if aws s3vectors get-index --vector-bucket-name "$VECTOR_BUCKET" --index-name "$VECTOR_INDEX" >/dev/null 2>&1; then ok "index exists"
else
  # Bedrock keeps the chunk text and its own metadata in these two keys; they must not be filterable.
  run aws s3vectors create-index --vector-bucket-name "$VECTOR_BUCKET" --index-name "$VECTOR_INDEX" \
    --data-type float32 --dimension "$EMBED_DIM" --distance-metric cosine \
    --metadata-configuration '{"nonFilterableMetadataKeys":["AMAZON_BEDROCK_TEXT","AMAZON_BEDROCK_METADATA"]}' >/dev/null
  created "index created (${EMBED_DIM} dimensions, cosine)"
fi
INDEX_ARN="arn:aws:s3vectors:${REGION}:${ACCOUNT}:bucket/${VECTOR_BUCKET}/index/${VECTOR_INDEX}"

log "3. IAM role ${KB_ROLE} (least privilege)"
TRUST=$(cat <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"bedrock.amazonaws.com"},"Action":"sts:AssumeRole",
 "Condition":{"StringEquals":{"aws:SourceAccount":"${ACCOUNT}"},"ArnLike":{"aws:SourceArn":"arn:aws:bedrock:${REGION}:${ACCOUNT}:knowledge-base/*"}}}]}
EOF
)
POLICY=$(cat <<EOF
{"Version":"2012-10-17","Statement":[
 {"Sid":"EmbedWithTitanOnly","Effect":"Allow","Action":"bedrock:InvokeModel","Resource":"${EMBED_ARN}"},
 {"Sid":"ListEvidenceOnly","Effect":"Allow","Action":"s3:ListBucket","Resource":"arn:aws:s3:::${DATA_BUCKET}",
  "Condition":{"StringLike":{"s3:prefix":["evidence/*"]}}},
 {"Sid":"ReadEvidenceOnly","Effect":"Allow","Action":"s3:GetObject","Resource":"arn:aws:s3:::${DATA_BUCKET}/evidence/*"},
 {"Sid":"UseTheIndexOnly","Effect":"Allow","Action":["s3vectors:PutVectors","s3vectors:GetVectors","s3vectors:DeleteVectors",
  "s3vectors:QueryVectors","s3vectors:ListVectors","s3vectors:GetIndex"],"Resource":"${INDEX_ARN}"}]}
EOF
)
NEW_ROLE=0
if aws iam get-role --role-name "$KB_ROLE" >/dev/null 2>&1; then ok "role exists"
else
  # shellcheck disable=SC2046
  run aws iam create-role --role-name "$KB_ROLE" --assume-role-policy-document "$TRUST" \
    --description "BPADemo stage 03: Bedrock Knowledge Base reads evidence and writes vectors" --tags $(tags_kv) >/dev/null
  NEW_ROLE=1; created "role created"
fi
run aws iam put-role-policy --role-name "$KB_ROLE" --policy-name "${PREFIX}-KB-Access" --policy-document "$POLICY"
created "permissions set: Titan v2 only, evidence/ only, this index only"
ROLE_ARN="arn:aws:iam::${ACCOUNT}:role/${KB_ROLE}"
[ "$NEW_ROLE" = 1 ] && [ "$DRY_RUN" = 0 ] && { echo "  waiting 15 s for the new role to reach Bedrock"; sleep 15; }

log "4. Knowledge Base ${KB_NAME}"
KB_ID=$(aws bedrock-agent list-knowledge-bases --query "knowledgeBaseSummaries[?name=='${KB_NAME}'].knowledgeBaseId | [0]" --output text)
if [ -n "$KB_ID" ] && [ "$KB_ID" != "None" ]; then ok "exists (${KB_ID})"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create knowledge base ${KB_NAME}: Titan v2 embeddings, storage S3_VECTORS ${INDEX_ARN}"; KB_ID="(new)"
else
  for try in 1 2 3 4 5; do   # a new role can take a little longer to be usable
    KB_ID=$(aws bedrock-agent create-knowledge-base --name "$KB_NAME" --role-arn "$ROLE_ARN" \
      --description "BPADemo evidence: listing snapshots, buyer reviews, brand policies (fictional)" \
      --knowledge-base-configuration "{\"type\":\"VECTOR\",\"vectorKnowledgeBaseConfiguration\":{\"embeddingModelArn\":\"${EMBED_ARN}\"}}" \
      --storage-configuration "{\"type\":\"S3_VECTORS\",\"s3VectorsConfiguration\":{\"indexArn\":\"${INDEX_ARN}\"}}" \
      --tags "Project=${TAG_PROJECT},Stage=${STAGE}" \
      --query knowledgeBase.knowledgeBaseId --output text 2>/tmp/bpademo_kb.err) && break
    [ "$try" = 5 ] && die "could not create the Knowledge Base: $(cat /tmp/bpademo_kb.err)"
    echo "  not ready yet (attempt ${try}): $(head -c 150 /tmp/bpademo_kb.err); retrying in 15 s"; sleep 15
  done
  until [ "$(aws bedrock-agent get-knowledge-base --knowledge-base-id "$KB_ID" --query knowledgeBase.status --output text)" = "ACTIVE" ]; do sleep 5; done
  ok "created and active (${KB_ID})"
fi

log "5. Data source ${KB_DATA_SOURCE} (s3://${DATA_BUCKET}/evidence/, one document = one chunk)"
DS_ID=""
if [ "$KB_ID" != "(new)" ]; then
  DS_ID=$(aws bedrock-agent list-data-sources --knowledge-base-id "$KB_ID" --query "dataSourceSummaries[?name=='${KB_DATA_SOURCE}'].dataSourceId | [0]" --output text)
fi
if [ -n "$DS_ID" ] && [ "$DS_ID" != "None" ]; then ok "exists (${DS_ID})"
elif [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] create data source ${KB_DATA_SOURCE}, prefix evidence/, chunking NONE"; DS_ID="(new)"
else
  DS_ID=$(aws bedrock-agent create-data-source --knowledge-base-id "$KB_ID" --name "$KB_DATA_SOURCE" \
    --data-source-configuration "{\"type\":\"S3\",\"s3Configuration\":{\"bucketArn\":\"arn:aws:s3:::${DATA_BUCKET}\",\"inclusionPrefixes\":[\"evidence/\"]}}" \
    --vector-ingestion-configuration '{"chunkingConfiguration":{"chunkingStrategy":"NONE"}}' \
    --query dataSource.dataSourceId --output text)
  ok "created (${DS_ID})"
fi

log "6. Ingest (embed every document into the index)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] start an ingestion job and wait for it"
else
  JOB=$(aws bedrock-agent start-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --query ingestionJob.ingestionJobId --output text)
  for i in $(seq 1 120); do
    ST=$(aws bedrock-agent get-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --ingestion-job-id "$JOB" --query ingestionJob.status --output text)
    case "$ST" in COMPLETE|FAILED|STOPPED) break ;; esac
    [ $((i % 6)) = 0 ] && echo "  still ingesting (${ST})"; sleep 10
  done
  aws bedrock-agent get-ingestion-job --knowledge-base-id "$KB_ID" --data-source-id "$DS_ID" --ingestion-job-id "$JOB" \
    --query 'ingestionJob.[status, statistics.numberOfDocumentsScanned, statistics.numberOfNewDocumentsIndexed, statistics.numberOfModifiedDocumentsIndexed, statistics.numberOfDocumentsFailed]' \
    --output text | awk '{printf "  status %s: %s scanned, %s new, %s updated, %s failed\n",$1,$2,$3,$4,$5}'
  [ "$ST" = "COMPLETE" ] || die "ingestion ended ${ST}; see: aws bedrock-agent get-ingestion-job --knowledge-base-id ${KB_ID} --data-source-id ${DS_ID} --ingestion-job-id ${JOB}"
fi

log "7. Save IDs for later stages"
put_param rag/kb_id          "$KB_ID"
put_param rag/data_source_id "$DS_ID"
put_param rag/vector_bucket  "$VECTOR_BUCKET"
put_param rag/index_arn      "$INDEX_ARN"

log "8. Smoke test: tenant-filtered search (Well-Architected fix 1: the filter is applied, not trusted)"
if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] retrieve 'serial number not recognised' filtered to t_alpha, then to t_beta"
else
  search() {  # search <tenant> -> prints "tenant listing seller" per hit
    aws bedrock-agent-runtime retrieve --knowledge-base-id "$KB_ID" \
      --retrieval-query text="serial number not recognised on the brand website or packaging looks different" \
      --retrieval-configuration "{\"vectorSearchConfiguration\":{\"numberOfResults\":5,\"filter\":{\"equals\":{\"key\":\"tenant_id\",\"value\":\"$1\"}}}}" \
      --query 'retrievalResults[].[metadata.tenant_id, metadata.listing_id || metadata.doc_type, metadata.seller_id || `-`]' --output text
  }
  A=$(search t_alpha); B=$(search t_beta)
  echo "$A" | sed 's/^/  alpha filter: /'
  echo "$B" | sed 's/^/  beta filter:  /'
  if [ -n "$A" ] && ! echo "$A" | grep -vq '^t_alpha' && ! echo "$B" | grep -q '^t_alpha'; then
    ok "Alpha's search returned Alpha documents only, and Beta's search returned no Alpha documents"
  else die "tenant filter check failed; see the results above"; fi
fi

log "Done. Next: ./stages/04_tools.sh   (see everything so far: ./list_resources.sh)"
