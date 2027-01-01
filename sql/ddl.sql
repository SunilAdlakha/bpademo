-- Athena DDL. ${DB} and ${BUCKET} are replaced by deploy.sh.
-- Dates are stored as ISO strings and CAST in queries, which works the same in Athena and DuckDB.
-- JSON Lines with the OpenX SerDe: robust to commas, quotes and odd text in seller names.
-- The two large tables land as *_raw (JSON); stage 02 writes Parquet copies (data_gen/to_parquet.py) and tables over them (sql/parquet.sql),
-- under the names the detection SQL and tools query (price_observation, buybox_observation).
CREATE DATABASE IF NOT EXISTS ${DB};

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.marketplace (
  marketplace_id string, name string, country string, has_api boolean, notice_channel string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/marketplace/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.seller (
  seller_id string, marketplace_id string, name string, seller_url string, country string,
  rating double, first_seen string, last_seen string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/seller/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.tenant (name string, tier string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/tenant/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.brand (
  brand_id string, parent_id string, name string, authorised_seller_list_version string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/brand/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.product (
  product_id string, brand_id string, gtin string, sku string, model string, title string,
  category string, msrp double)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/product/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.map_policy (
  policy_id string, brand_id string, product_id string, map_price double,
  effective_from string, effective_to string, promo_start string, promo_end string, promo_floor double)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/map_policy/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.seller_authorisation (
  brand_id string, seller_id string, status string, source string, valid_from string, valid_to string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/seller_authorisation/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.listing (
  listing_id string, marketplace_id string, seller_id string, product_id string,
  match_confidence double, item_id string, title string, url string, first_seen string, last_seen string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/listing/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.price_observation_raw (
  listing_id string, observed_at timestamp, price double, shipping double, currency string,
  zip string, in_stock boolean, promo_flag boolean, crawl_id string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/price_observation/';

CREATE EXTERNAL TABLE IF NOT EXISTS ${DB}.buybox_observation_raw (
  marketplace_id string, product_id string, observed_at timestamp, winner_seller_id string,
  price double, zip string)
PARTITIONED BY (tenant_id string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://${BUCKET}/data/buybox_observation/';
