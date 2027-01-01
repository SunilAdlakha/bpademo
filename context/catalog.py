"""
Stage 13: the per-tenant copy of the demo data that AWS Context reads in Ireland.

AWS Context builds its graph from the AWS Glue Data Catalog: table and column names, types and, above all, the
descriptions below. They carry the business knowledge (what MAP is, when a listing breaks it, what "authorised" means),
so write them as you would explain the data to a new analyst. The answer key (_truth) and the review text are never
copied.
"""
import os


RULES = ("A listing breaks MAP (minimum advertised price) on a day when its lowest advertised price that day is below "
         "the floor that applies: the product's map_price, or promo_floor on days from promo_start to promo_end "
         "during an approved promotion.")

# name -> (SQL over the demo's local files for one tenant ({t}), table description, {column: description})
TABLES = {
    "brands": (
        "SELECT brand_id, parent_id, name, authorised_seller_list_version FROM {data}('brand') WHERE tenant_id = '{t}'",
        "Brands this brand owner protects.",
        {"brand_id": "Brand ID, such as B_kestrel", "parent_id": "The brand owner's parent company ID",
         "name": "Brand name", "authorised_seller_list_version": "Version of the authorised-seller list in force"}),
    "products": (
        "SELECT product_id, brand_id, gtin, sku, model, title, category, msrp FROM {data}('product') WHERE tenant_id = '{t}'",
        "Products sold under the brands. One product can be listed by many sellers.",
        {"product_id": "Product ID", "brand_id": "Brand that makes the product (brands.brand_id)",
         "gtin": "Global trade item number (barcode)", "sku": "Brand's stock-keeping unit",
         "model": "Model name", "title": "Product title", "category": "Product category",
         "msrp": "Manufacturer's suggested retail price, USD"}),
    "map_policies": (
        "SELECT policy_id, brand_id, product_id, map_price, effective_from, effective_to, promo_start, promo_end, promo_floor "
        "FROM {data}('map_policy') WHERE tenant_id = '{t}'",
        "Minimum advertised price (MAP) policy per product. " + RULES,
        {"policy_id": "Policy ID", "brand_id": "Brand (brands.brand_id)", "product_id": "Product (products.product_id)",
         "map_price": "Minimum advertised price, USD", "effective_from": "First day the policy applies",
         "effective_to": "Last day the policy applies", "promo_start": "First day of an approved promotion, if any",
         "promo_end": "Last day of the approved promotion", "promo_floor": "Lowest allowed price during the promotion, USD"}),
    "seller_authorisations": (
        "SELECT brand_id, seller_id, status, source, valid_from, CAST(valid_to AS DATE) AS valid_to "
        "FROM {data}('seller_authorisation') WHERE tenant_id = '{t}'",
        "Which sellers the brand has authorised to sell its products. A seller not listed here, or with a status other "
        "than authorised, is unauthorised: grey market if the goods are genuine, counterfeit if they are fake.",
        {"brand_id": "Brand (brands.brand_id)", "seller_id": "Seller (sellers.seller_id)",
         "status": "authorised, or another status such as revoked", "source": "Where the authorisation came from",
         "valid_from": "First day the authorisation is valid", "valid_to": "Last day, empty if open-ended"}),
    "listings": (
        "SELECT listing_id, marketplace_id, seller_id, product_id, match_confidence, item_id, title, url, first_seen, last_seen "
        "FROM {data}('listing') WHERE tenant_id = '{t}'",
        "Marketplace listings matched to the brand's products. Each listing is one seller offering one product.",
        {"listing_id": "Listing ID, such as L000005", "marketplace_id": "Marketplace, such as MKT-A",
         "seller_id": "Seller offering it (sellers.seller_id)", "product_id": "Matched product (products.product_id)",
         "match_confidence": "Confidence, 0 to 1, that the listing is this product", "item_id": "Marketplace item ID",
         "title": "Listing title as shown on the marketplace", "url": "Listing URL",
         "first_seen": "First day the listing was seen", "last_seen": "Last day the listing was seen"}),
    "sellers": (
        "SELECT s.seller_id, s.marketplace_id, s.name, s.seller_url, s.country, s.rating, s.first_seen, s.last_seen "
        "FROM {seller} s WHERE s.seller_id IN (SELECT seller_id FROM {data}('listing') WHERE tenant_id = '{t}')",
        "Marketplace sellers that list this brand owner's products.",
        {"seller_id": "Seller ID, such as S0016", "marketplace_id": "Marketplace", "name": "Seller's store name",
         "seller_url": "Seller's store page", "country": "Country the seller is registered in",
         "rating": "Seller rating, 1 to 5", "first_seen": "First day the seller was seen", "last_seen": "Last day seen"}),
    "daily_prices": (
        "SELECT listing_id, CAST(observed_at AS DATE) AS day, MIN(price) AS lowest_price, ROUND(AVG(price), 2) AS average_price, "
        "bool_or(promo_flag) AS promo_flag, ROUND(AVG(CASE WHEN in_stock THEN 1.0 ELSE 0.0 END), 2) AS in_stock_share "
        "FROM {prices} WHERE tenant_id = '{t}' GROUP BY 1, 2",
        "Each listing's advertised price per day, across delivery areas. Compare lowest_price with the MAP policy to "
        "find breaches. " + RULES,
        {"listing_id": "Listing (listings.listing_id)", "day": "Day the prices were observed",
         "lowest_price": "Lowest advertised price that day, USD", "average_price": "Average advertised price that day, USD",
         "promo_flag": "True if the listing showed a promotion that day",
         "in_stock_share": "Share of observations that day that were in stock, 0 to 1"}),
}

GLUE_TYPES = {"VARCHAR": "string", "DOUBLE": "double", "DATE": "date", "BOOLEAN": "boolean", "BIGINT": "bigint",
              "INTEGER": "int", "TIMESTAMP": "timestamp", "DECIMAL(4,2)": "double"}


def db_name(tenant):
    # bpademo_ctx_<tenant>, or bpademo_stg_ctx_<tenant> in staging (GLUE_DB in lib/names.sh)
    return os.environ.get("BPADEMO_PREFIX_LC", "bpademo").replace("-", "_") + f"_ctx_{tenant}"


def build(data_dir, parquet_dir, out_dir, tenants):
    """Writes out_dir/<tenant>/<table>/part-0.parquet and returns {tenant: {table: [(column, glue_type)]}}."""
    import os
    import duckdb
    c = duckdb.connect()
    data = lambda t: f"read_json_auto('{data_dir}/{t}/*/*.jsonl', hive_partitioning=true)"  # noqa: E731
    seller = f"read_json_auto('{data_dir}/seller/*.jsonl')"
    prices = f"read_parquet('{parquet_dir}/price_observation/*/*.parquet', hive_partitioning=true)"
    schemas = {}
    for t in tenants:
        schemas[t] = {}
        for name, (sql, _, _) in TABLES.items():
            q = sql.replace("{data}('", "__D__('").format(t=t, seller=seller, prices=prices)
            q = __import__("re").sub(r"__D__\('(\w+)'\)", lambda m: data(m.group(1)), q)
            d = os.path.join(out_dir, t, name)
            os.makedirs(d, exist_ok=True)
            c.execute(f"COPY ({q}) TO '{d}/part-0.parquet' (FORMAT PARQUET)")
            cols = c.execute(f"DESCRIBE SELECT * FROM read_parquet('{d}/part-0.parquet')").fetchall()
            schemas[t][name] = [(col[0], GLUE_TYPES.get(col[1], "string")) for col in cols]
            n = c.execute(f"SELECT COUNT(*) FROM read_parquet('{d}/part-0.parquet')").fetchone()[0]
            schemas[t][name + "#rows"] = n
    return schemas


def glue_table_input(name, columns, bucket, tenant):
    _, desc, col_desc = TABLES[name]
    return {
        "Name": name, "Description": desc, "TableType": "EXTERNAL_TABLE",
        "Parameters": {"classification": "parquet", "EXTERNAL": "TRUE", "bpademo_tenant": tenant},
        "StorageDescriptor": {
            "Columns": [{"Name": c, "Type": ty, "Comment": col_desc.get(c, "")} for c, ty in columns],
            "Location": f"s3://{bucket}/{tenant}/{name}/",
            "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
            "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
            "SerdeInfo": {"SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"}},
    }
