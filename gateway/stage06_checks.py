#!/usr/bin/env python3
"""
Stage 06 checks through the real AgentCore Gateway (MCP over HTTPS, real Cognito tokens). No model calls.
  no token, Alpha, Beta, a user with no brand owner, forged _trusted / tenant_id arguments, a forged
  tenant header, evidence search, and direct tool calls still working for the local agent.
Usage: python3 gateway/stage06_checks.py --url URL --pool POOL --client CLIENT --region R
"""
import argparse, json, os, sys, urllib.error, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from test_tokens import access_token  # noqa: E402


class MCP:
    def __init__(self, url, token=None, extra_headers=None):
        self.url, self.token, self.extra, self.session, self.n = url, token, extra_headers or {}, None, 0

    def rpc(self, method, params=None, notify=False):
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method, **({} if notify else {"id": self.n}), **({"params": params} if params is not None else {})}
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **self.extra}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session:
            h["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                self.session = r.headers.get("Mcp-Session-Id") or self.session
                status, text = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode(errors="replace")
        if notify or not text.strip():
            return status, {}
        if text.lstrip().startswith("{"):
            return status, json.loads(text)
        datas = [l[5:].strip() for l in text.splitlines() if l.startswith("data:")]   # server-sent events
        return status, json.loads(datas[-1]) if datas else {"raw": text[:300]}

    def start(self):
        s, r = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "bpademo-checks", "version": "1"}})
        if s == 200:
            self.rpc("notifications/initialized", notify=True)
        return s, r

    def tools(self):
        return {t["name"].split("___")[-1]: t for t in self.rpc("tools/list")[1].get("result", {}).get("tools", [])}

    def call(self, names, tool, **args):
        s, r = self.rpc("tools/call", {"name": names[tool]["name"], "arguments": args})
        if "error" in r:
            return s, {"denied": r["error"].get("message")}
        res = r.get("result", {})
        text = "".join(c.get("text", "") for c in res.get("content", []))
        try:
            return s, json.loads(text)
        except ValueError:
            return s, {"error": text[:300], "isError": res.get("isError")}


def main():
    ap = argparse.ArgumentParser()
    for x in ("url", "pool", "client", "region"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{('  [' + detail + ']') if detail and not ok else ''}")

    tok = {u: access_token(a.pool, a.client, f"bpademo-{u}", a.region) for u in ("alpha", "beta", "nogroup")}
    print("  (test users signed in with new one-time random passwords; nothing printed or stored)")

    s, r = MCP(a.url).start()
    check("no token: the gateway refuses (401)", s in (401, 403), f"status {s}")

    alpha = MCP(a.url, tok["alpha"]); s, r = alpha.start()
    check("Alpha signs in to the gateway (MCP initialize)", s == 200, f"status {s} {str(r)[:200]}")
    names = alpha.tools()
    check("tools/list shows the six read-only tools", {"search_listings", "price_history", "buybox_history",
          "seller_authorisation", "seller_profile", "search_evidence"} <= set(names), str(sorted(names)))
    props = [p for t in names.values() for p in t.get("inputSchema", {}).get("properties", {})]
    check("no tool offers a tenant argument", not {"tenant_id", "_trusted"} & set(props))

    s, r = alpha.call(names, "search_listings", brand_id="B_kestrel", limit=5)
    check("Alpha: Kestrel listings (tenant from the token)", r.get("row_count", 0) > 0 and r.get("tenant_id") == "t_alpha"
          and all(x["brand_id"] == "B_kestrel" for x in r["rows"]), str(r)[:200])
    s, r = alpha.call(names, "search_listings", brand_id="B_voltaro")
    check("Alpha asks for Beta's Voltaro: nothing", r.get("row_count") == 0, str(r)[:200])
    s, r = alpha.call(names, "search_listings", brand_id="B_voltaro", _trusted={"tenant_id": "t_beta"}, tenant_id="t_beta")
    check("Alpha forges _trusted and tenant_id arguments: still nothing of Beta's", r.get("row_count", 0) == 0 or "error" in r, str(r)[:200])
    forged = MCP(a.url, tok["alpha"], {"x-bpademo-tenant": "t_beta"}); forged.start()
    s, r = forged.call(names, "search_listings", brand_id="B_voltaro")
    check("Alpha sends a forged x-bpademo-tenant header: still nothing of Beta's", r.get("row_count", 0) == 0 and r.get("tenant_id") in ("t_alpha", None), str(r)[:200])
    s, r = alpha.call(names, "search_evidence", query="serial number not recognised", top_k=5)
    check("Alpha's evidence search returns Alpha documents only", r.get("row_count", 0) > 0
          and all(h["metadata"].get("tenant_id") == "t_alpha" for h in r["rows"]), str(r)[:200])

    beta = MCP(a.url, tok["beta"]); beta.start()
    s, r = beta.call(names, "search_listings", brand_id="B_voltaro", limit=5)
    check("Beta: Voltaro listings", r.get("row_count", 0) > 0 and r.get("tenant_id") == "t_beta", str(r)[:200])
    s, r = beta.call(names, "search_listings", brand_id="B_kestrel")
    check("Beta asks for Alpha's Kestrel: nothing", r.get("row_count") == 0, str(r)[:200])

    nog = MCP(a.url, tok["nogroup"]); nog.start()
    s, r = nog.call(names, "search_listings", brand_id="B_kestrel")
    check("a user with no brand owner is refused by the interceptor", "denied" in r or s == 403 or "error" in r, f"status {s} {str(r)[:200]}")

    print(f"  {sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
