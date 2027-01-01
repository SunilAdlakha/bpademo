-- Well-Architected fix 9 (performance, cost, sustainability): the two large tables as Parquet.
-- Columnar and compressed, so queries read only the columns they need. Partitioned by tenant.
-- The files are written by data_gen/to_parquet.py (DuckDB) and uploaded to s3://${BUCKET}/parquet/.
-- ${DB} and ${BUCKET} are replaced by stage 02.
CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.price_observation (
  listing_id string, observed_at timestamp, price double, shipping double, currency string,
  zip string, in_stock boolean, promo_flag boolean, crawl_id string)
PARTITIONED BY (tenant_id string)
STORED AS PARQUET
LOCATION 's3://${BUCKET}/parquet/price_observation/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.buybox_observation (
  marketplace_id string, product_id string, observed_at timestamp, winner_seller_id string,
  price double, zip string)
PARTITIONED BY (tenant_id string)
STORED AS PARQUET
LOCATION 's3://${BUCKET}/parquet/buybox_observation/';
