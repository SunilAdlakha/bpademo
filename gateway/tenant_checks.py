#!/usr/bin/env python3
"""
Stage 17 (F08) checks for new tenants, through the real AgentCore Gateway (MCP over HTTPS, real Cognito tokens).
No model calls. For each new tenant:
  its analyst sees its own listings and only its own evidence, and nothing of Alpha's (Kestrel);
  Alpha and Beta see nothing of its brand, and still see their own.
Usage: python3 gateway/tenant_checks.py --url URL --pool POOL --client CLIENT --region R --tenants "t_gamma ..."
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "tenants")]
from stage06_checks import MCP  # noqa: E402
from test_tokens import access_token  # noqa: E402
import tenants as T  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    for x in ("url", "pool", "client", "region", "tenants"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    config = {t["tenant_id"]: t for t in T.load_all()}
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{('  [' + detail + ']') if detail and not ok else ''}")

    def session(user):
        m = MCP(a.url, access_token(a.pool, a.client, user, a.region))
        s, r = m.start()
        return m, s

    alpha, s = session(config["t_alpha"]["users"]["analyst"])
    check("Alpha signs in to the gateway", s == 200, f"status {s}")
    beta, _ = session(config["t_beta"]["users"]["analyst"])
    names = alpha.tools()
    print("  (test users signed in with new one-time random passwords; nothing printed or stored)")

    for t in a.tenants.split():
        cfg = config[t]
        brand = T.brand_id(cfg["brands"][0]["name"])
        me, s = session(cfg["users"]["analyst"])
        check(f"{t}: its analyst signs in to the gateway", s == 200, f"status {s}")
        _, r = me.call(names, "search_listings", brand_id=brand, limit=5)
        check(f"{t}: its own {brand} listings, tenant from the token", r.get("row_count", 0) > 0 and r.get("tenant_id") == t,
              str(r)[:200])
        _, r = me.call(names, "search_listings", brand_id="B_kestrel")
        check(f"{t} asks for Alpha's Kestrel: nothing", r.get("row_count") == 0, str(r)[:200])
        _, r = me.call(names, "search_evidence", query="serial number not recognised", top_k=5)
        check(f"{t}: its evidence search returns its own documents only", r.get("row_count", 0) > 0
              and all(h["metadata"].get("tenant_id") == t for h in r["rows"]), str(r)[:200])
        for other, m in (("Alpha", alpha), ("Beta", beta)):
            _, r = m.call(names, "search_listings", brand_id=brand)
            check(f"{other} asks for {t}'s {brand}: nothing", r.get("row_count") == 0, str(r)[:200])

    _, r = alpha.call(names, "search_listings", brand_id="B_kestrel", limit=5)
    check("Alpha still sees its Kestrel listings", r.get("row_count", 0) > 0 and r.get("tenant_id") == "t_alpha", str(r)[:200])
    _, r = beta.call(names, "search_listings", brand_id="B_voltaro", limit=5)
    check("Beta still sees its Voltaro listings", r.get("row_count", 0) > 0 and r.get("tenant_id") == "t_beta", str(r)[:200])

    print(f"  {sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
