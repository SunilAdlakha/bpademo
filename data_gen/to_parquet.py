#!/usr/bin/env python3
"""
Well-Architected fix 9: write the two large tables as Parquet, partitioned by tenant.

Done here with DuckDB rather than Athena CTAS, because the BPADemo workgroup enforces one
central output location (part of its cost guard) and Athena refuses CTAS with its own location.
Reads the JSON Lines that generate.py wrote and writes:
  <out>/price_observation/tenant_id=<t>/data_0.parquet
  <out>/buybox_observation/tenant_id=<t>/data_0.parquet
Usage: python3 data_gen/to_parquet.py --data ./data --out ./parquet
"""
import argparse
import os
import shutil

import duckdb

QUERIES = {
    "price_observation": """
        SELECT CAST(listing_id AS VARCHAR) AS listing_id, CAST(observed_at AS TIMESTAMP) AS observed_at,
               CAST(price AS DOUBLE) AS price, CAST(shipping AS DOUBLE) AS shipping,
               CAST(currency AS VARCHAR) AS currency, CAST(zip AS VARCHAR) AS zip,
               CAST(in_stock AS BOOLEAN) AS in_stock, CAST(promo_flag AS BOOLEAN) AS promo_flag,
               CAST(crawl_id AS VARCHAR) AS crawl_id, tenant_id
        FROM read_json_auto('{data}/price_observation/*/*.jsonl', hive_partitioning = true)""",
    "buybox_observation": """
        SELECT CAST(marketplace_id AS VARCHAR) AS marketplace_id, CAST(product_id AS VARCHAR) AS product_id,
               CAST(observed_at AS TIMESTAMP) AS observed_at, CAST(winner_seller_id AS VARCHAR) AS winner_seller_id,
               CAST(price AS DOUBLE) AS price, CAST(zip AS VARCHAR) AS zip, tenant_id
        FROM read_json_auto('{data}/buybox_observation/*/*.jsonl', hive_partitioning = true)""",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="./data")
    ap.add_argument("--out", default="./parquet")
    a = ap.parse_args()
    shutil.rmtree(a.out, ignore_errors=True)
    os.makedirs(a.out)
    con = duckdb.connect()
    for table, q in QUERIES.items():
        dest = os.path.join(a.out, table)
        con.execute(f"COPY ({q.format(data=a.data)}) TO '{dest}' "
                    "(FORMAT PARQUET, COMPRESSION SNAPPY, PARTITION_BY (tenant_id))")
        rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{dest}/*/*.parquet')").fetchone()[0]
        print(f"  {table}: {rows} rows as Parquet")


if __name__ == "__main__":
    main()
