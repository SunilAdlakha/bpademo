#!/usr/bin/env python3
"""
Local test for the BPADemo tools: runs the same fixed queries in DuckDB over the stage 02 files
(JSON and Parquet), with a stand-in for the Knowledge Base. No AWS calls.
Usage: python3 tools/test_local.py --data ./data --parquet ./parquet --evidence ./evidence
"""
import argparse
import glob
import json
import os
import sys

import duckdb

sys.path.insert(0, os.path.dirname(__file__))
import app  # noqa: E402

JSON_TABLES = ["listing", "product", "map_policy", "seller_authorisation"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="./data")
    ap.add_argument("--parquet", default="./parquet")
    ap.add_argument("--evidence", default="./evidence")
    a = ap.parse_args()
    con = duckdb.connect()
    for t in JSON_TABLES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_json_auto('{a.data}/{t}/*/*.jsonl', hive_partitioning=true)")
    con.execute(f"CREATE VIEW seller AS SELECT * FROM read_json_auto('{a.data}/seller/*.jsonl')")
    for t in ["price_observation", "buybox_observation"]:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{a.parquet}/{t}/*/*.parquet', hive_partitioning=true)")

    def run_sql(sql, params):
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [{c: (None if v is None else str(v).lower() if isinstance(v, bool) else str(v)) for c, v in zip(cols, r)}
                for r in cur.fetchall()]

    docs = []
    for f in glob.glob(f"{a.evidence}/*/*/*.txt"):
        docs.append({"text": open(f).read(), "score": 0.5,
                     "metadata": json.load(open(f + ".metadata.json"))["metadataAttributes"]})

    def retrieve(query, flt, top_k):   # stand-in: applies the same filter, ranks by word overlap
        conds = flt.get("andAll", [flt])
        keep = [d for d in docs if all(d["metadata"].get(c["equals"]["key"]) == c["equals"]["value"] for c in conds)]
        words = set(query.lower().split())
        keep.sort(key=lambda d: -len(words & set(d["text"].lower().split())))
        return keep[:top_k]

    app.run_sql, app.retrieve = run_sql, retrieve
    alpha, beta = {"_trusted": {"tenant_id": "t_alpha"}}, {"_trusted": {"tenant_id": "t_beta"}}
    checks = []

    os.environ["ALLOW_DIRECT_CALLS"] = "1"   # direct calls (as in stages 04 and 05) until stage 07

    def call(tool, event, context=None):
        app.TOOL = tool
        return app.handler(event, context)

    class GatewayContext:   # what the AgentCore Gateway puts in the Lambda client context
        def __init__(self, headers):
            self.client_context = type("C", (), {"custom": {"bedrockAgentCoreGatewayId": "gw-test",
                "bedrockAgentCoreToolName": "SearchListings___search_listings",
                "bedrockAgentCorePropagatedHeaders": headers}})()

    def check(name, ok, detail=""):
        checks.append(ok)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{(': ' + detail) if detail else ''}")

    r = call("search_listings", {**alpha, "brand_id": "B_kestrel", "limit": 500})
    check("search_listings returns Alpha's Kestrel listings, capped", r.get("row_count", 0) > 0 and r["row_count"] <= app.MAX_ROWS
          and all(x["brand_id"] == "B_kestrel" for x in r["rows"]), f"{r.get('row_count')} rows, truncated={r.get('truncated')}")
    lid, sid, pid = r["rows"][0]["listing_id"], r["rows"][0]["seller_id"], r["rows"][0]["product_id"]
    r = call("price_history", {**alpha, "listing_id": lid})
    check("price_history returns a one-row summary, not daily rows", r.get("row_count") == 1 and "days_below_floor" in r["rows"][0]
          and "daily" not in r["rows"][0] and len(json.dumps(r)) < 4000, f"{len(json.dumps(r))} bytes; {r['notes'][0][:70]}")
    r = call("price_history", {**alpha, "listing_id": lid, "detail": True})
    check("price_history detail=true adds the daily prices with the floor", "floor_price" in r["rows"][0]["daily"][0])
    r = call("price_history", {**alpha, "brand_id": "B_kestrel", "start_date": "2026-12-23", "end_date": "2026-12-29"})
    ok = r.get("row_count", 0) > 0 and all(int(x["days_below_floor"]) > 0 and x.get("seller_name") for x in r["rows"])
    check("price_history by brand lists the listings below MAP with their sellers, in one call", ok,
          f"{r.get('row_count')} listings, {len(json.dumps(r))} bytes; top {r['rows'][0]['listing_id'] if r.get('rows') else '-'}")
    r = call("price_history", {**beta, "brand_id": "B_kestrel"})
    check("Beta asking for Kestrel's MAP breaches gets nothing", r.get("row_count") == 0)
    r = call("price_history", {**alpha})
    check("price_history with neither listing nor brand is refused", "error" in r, r.get("error", ""))
    r = call("buybox_history", {**alpha, "product_id": pid})
    check("buybox_history says it is sampled every 6 hours", r.get("row_count", 0) > 0 and "6 hours" in r["notes"][0])
    r = call("seller_authorisation", {**alpha, "seller_id": sid, "brand_id": "B_kestrel"})
    check("seller_authorisation answers", "rows" in r, f"{r.get('row_count')} rows {r.get('notes')}")
    r = call("seller_profile", {**alpha, "seller_id": sid})
    check("seller_profile answers for a seller with Alpha listings", r.get("row_count") == 1)
    r = call("search_evidence", {**alpha, "query": "serial number not recognised", "brand_id": "B_lumen"})
    check("search_evidence returns Alpha Lumen documents only", r.get("row_count", 0) > 0 and
          all(h["metadata"]["tenant_id"] == "t_alpha" and h["metadata"]["brand_id"] == "B_lumen" for h in r["rows"]))

    print("  -- cross-tenant and bad input (plan 2.4)")
    r = call("search_listings", {**alpha, "brand_id": "B_voltaro"})
    check("Alpha asking for a Beta brand gets nothing", r.get("row_count") == 0)
    beta_listing = call("search_listings", {**beta, "limit": 1})["rows"][0]["listing_id"]
    r = call("price_history", {**alpha, "listing_id": beta_listing})
    check("Alpha asking for a Beta listing's prices gets nothing", r.get("row_count") == 0, r.get("notes", [""])[0])
    r = call("search_listings", {**alpha, "tenant_id": "t_beta"})
    check("a tenant_id argument is refused", "error" in r and "tenant_id" in r["error"], r.get("error", ""))
    r = call("search_listings", {"_trusted": {}, "brand_id": "B_kestrel"})
    check("a call without a verified tenant is refused", "error" in r, r.get("error", ""))
    r = call("seller_profile", {**alpha, "seller_id": "S0001' OR '1'='1"})
    check("an injection attempt in an ID is refused", "error" in r, r.get("error", ""))
    r = call("search_evidence", {**alpha, "query": "x" * 400})
    check("an over-long search is refused", "error" in r)

    print("  -- through the gateway (stage 06): the tenant comes only from the interceptor's header")
    r = call("search_listings", {"brand_id": "B_kestrel", "limit": 3}, GatewayContext({"x-bpademo-tenant": "t_alpha"}))
    check("gateway call with Alpha's header returns Alpha rows", r.get("row_count") == 3 and r["tenant_id"] == "t_alpha")
    r = call("search_listings", {"brand_id": "B_kestrel"}, GatewayContext({"X-BPADemo-Tenant": "t_beta"}))
    check("gateway call with Beta's header gets no Kestrel (header name in any case)", r.get("row_count") == 0 and r["tenant_id"] == "t_beta")
    r = call("search_listings", {"_trusted": {"tenant_id": "t_beta"}, "brand_id": "B_voltaro"}, GatewayContext({"x-bpademo-tenant": "t_alpha"}))
    check("through the gateway a _trusted argument is refused", "error" in r and "_trusted" in r["error"], r.get("error", ""))
    r = call("search_listings", {"brand_id": "B_kestrel"}, GatewayContext(json.dumps({"x-bpademo-tenant": "t_alpha"})))
    check("headers sent as a JSON string are read too", r.get("row_count", 0) > 0)
    r = call("search_listings", {"brand_id": "B_kestrel"}, GatewayContext({}))
    check("gateway call with no tenant header is refused", "error" in r)
    # stage 13: ask_context goes to the caller's own Agent Context, never another tenant's
    asked = []
    class FakeContext:
        def agentic_retrieve(self, agentContextId, messages, retrievalConfiguration):
            asked.append(agentContextId)
            return {"answer": f"answer from {agentContextId}", "citations": [{"startIndex": 0, "endIndex": 5, "references": []}],
                    "retrievedContext": [{"entityType": "NODE", "nodeId": "n1", "summary": "map_policies table"}]}
    app._context[:] = [FakeContext()]
    app.CONTEXT_MAP.clear(); app.CONTEXT_MAP.update({"t_alpha": "ac-alpha", "t_beta": "ac-beta"})
    r = call("ask_context", {**alpha, "question": "What does the MAP policy say?"})
    check("ask_context answers from Alpha's own Agent Context", r.get("row_count") == 1 and asked[-1] == "ac-alpha"
          and r["rows"][0]["citations"] == 1 and r["rows"][0]["sources"][0]["summary"] == "map_policies table")
    r = call("ask_context", {**beta, "question": "What does the MAP policy say?"})
    check("ask_context for Beta goes to Beta's Agent Context", asked[-1] == "ac-beta")
    r = call("ask_context", {**alpha, "question": "x", "agentContextId": "ac-beta"})
    check("ask_context ignores an agentContextId argument", asked[-1] == "ac-alpha")
    r = call("ask_context", {**alpha, "question": ""})
    check("ask_context refuses an empty question", "error" in r)
    app.CONTEXT_MAP.pop("t_beta")
    r = call("ask_context", {**beta, "question": "anything"})
    check("ask_context refuses a tenant without an Agent Context", "not set up" in r.get("error", ""))
    app.CONTEXT_MAP.clear(); app._context.clear()

    os.environ["ALLOW_DIRECT_CALLS"] = "0"
    r = call("search_listings", {**alpha, "brand_id": "B_kestrel"})
    check("with direct calls switched off, _trusted is refused", "error" in r and "direct calls" in r["error"], r.get("error", ""))
    os.environ["ALLOW_DIRECT_CALLS"] = "1"
    print(f"  {sum(checks)}/{len(checks)} checks passed")
    sys.exit(0 if all(checks) else 1)


if __name__ == "__main__":
    main()
