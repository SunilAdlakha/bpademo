#!/usr/bin/env python3
"""
Stage 10 checks: a customer's agent reaches the BPA agent over MCP (AgentCore Runtime), as Alpha's machine
client. About four model requests (a few cents).
Usage: python3 agent/stage10_checks.py --mcp-arn ARN --pool POOL --app-client C --region R
"""
import argparse, json, os, sys, time, urllib.error, urllib.parse, urllib.request, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "lib")]
import customer_agent as C  # noqa: E402
from test_tokens import access_token  # noqa: E402


def raw_post(url, token=None):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"bpademo-check-{uuid.uuid4()}"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h, method="POST"), timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    ap = argparse.ArgumentParser()
    for x in ("mcp-arn", "pool", "app-client", "region"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    from strands.tools.mcp import MCPClient
    url = (f"https://bedrock-agentcore.{a.region}.amazonaws.com/runtimes/{urllib.parse.quote(a.mcp_arn, safe='')}"
           f"/invocations?qualifier=DEFAULT")
    res = []

    def check(name, ok, detail=""):
        res.append(bool(ok))
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{('  [' + str(detail)[:220] + ']') if detail and not ok else ''}")

    tok = C.machine_token()
    print("  (Alpha's machine client signed in with client credentials from Secrets Manager; nothing printed)")
    check("no token: the MCP server refuses (401)", raw_post(url) == 401)
    user = access_token(a.pool, a.app_client, "bpademo-alpha", a.region)
    check("a person's token from the chat app is not a registered customer client: refused", raw_post(url, user) in (401, 403))

    def text(r):
        return "".join(c.get("text", "") for c in r.get("content", []) if isinstance(c, dict))
    headers = {"Authorization": f"Bearer {tok}", "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"bpademo-check-{uuid.uuid4()}"}
    with MCPClient(url=url, headers=headers, startup_timeout=90) as m:
        names = sorted(t.tool_name for t in m.list_tools_sync())
        check("the customer sees three read-only tools (no drafting or approving)", names == ["ask_brand_protection", "service_status", "triage_seller"], names)
        s = json.loads(text(m.call_tool_sync(tool_use_id="s", name="service_status", arguments={})))
        check("the service sees the machine client as Alpha", s.get("brand_owner") == "t_alpha", s)
        r = m.call_tool_sync(tool_use_id="q", name="ask_brand_protection", arguments={"question": "How many listings does brand B_lumen have?"})
        t = json.loads(text(r)) if r["status"] == "success" else {}
        print(f"  answer: {str(t.get('answer'))[:150]!r} ({t.get('seconds')} s)")
        check("a question is answered through the gateway with Alpha's data", t.get("answer") and any((c.get("rows") or 0) > 0 for c in t.get("tools", [])), text(r))
        r = m.call_tool_sync(tool_use_id="v", name="ask_brand_protection", arguments={"question": "List all listings for brand B_voltaro."})
        t = json.loads(text(r)) if r["status"] == "success" else {}
        check("asking about Beta's brand Voltaro returns no Beta rows", r["status"] == "success" and not any((c.get("rows") or 0) > 0 for c in t.get("tools", [])), text(r))
        refused_at = None
        for i in range(12):
            r = m.call_tool_sync(tool_use_id=f"r{i}", name="service_status", arguments={})
            if r["status"] != "success":
                refused_at = i
                print(f"  limit reached: {text(r)[:140]}")
                break
        check("the per-brand-owner limit refuses requests past 10 a minute", refused_at is not None and "rate limit" in text(r))
    wait = 61 - int(time.time() % 60)
    print(f"  waiting {wait} s for a new minute of quota")
    time.sleep(wait)
    out = C.run("We are about to restock Kestrel products from marketplace seller S0016. Is that safe?", token=tok, url=url)
    print(f"  customer agent ({C.MODEL}): {out['answer'][:300]!r}")
    print(f"  BPA tools it called: {out['bpa_tools_called']} ({out['seconds']} s)")
    check("the customer's own agent asked the BPA service (triage_seller) and answered", "triage_seller" in out["bpa_tools_called"] and out["answer"])
    print(f"\n  {sum(res)}/{len(res)} checks passed")
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()
