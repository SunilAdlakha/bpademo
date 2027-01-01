#!/usr/bin/env python3
"""Offline tests for the gateway interceptor: crafted gateway events, no AWS. Usage: python3 gateway/test_interceptor.py"""
import base64, io, contextlib, json, os, sys

os.environ.update(CLIENT_TENANTS='{"machine1": "t_alpha"}', APP_CLIENT_ID="client123", TENANT_GROUP_PREFIX="BPADemo-Tenant-", TENANT_HEADER="x-bpademo-tenant")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import interceptor as I  # noqa: E402


def token(**claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


def event(method="tools/call", args=None, auth=None, name="SearchListings___search_listings"):
    body = {"jsonrpc": "2.0", "id": 7, "method": method}
    if method == "tools/call":
        body["params"] = {"name": name, "arguments": args or {}}
    headers = {"Authorization": f"Bearer {auth}"} if auth else {}
    return {"interceptorInputVersion": "1.0", "mcp": {"gatewayRequest": {"path": "/mcp", "httpMethod": "POST", "headers": headers, "body": body}}}


def run(e):
    with contextlib.redirect_stdout(io.StringIO()):
        return I.handler(e)


ALPHA = token(token_use="access", client_id="client123", username="bpademo-alpha", **{"cognito:groups": ["BPADemo-Tenant-t_alpha"]})
results = []
check = lambda n, ok: results.append((n, bool(ok)))

r = run(event(args={"brand_id": "B_kestrel"}, auth=ALPHA))["mcp"]["transformedGatewayRequest"]
check("Alpha's token -> headers x-bpademo-tenant: t_alpha and x-bpademo-user", r["headers"] == {"x-bpademo-tenant": "t_alpha", "x-bpademo-user": "bpademo-alpha"})
check("the tool arguments pass through", r["body"]["params"]["arguments"] == {"brand_id": "B_kestrel"} and r["body"]["id"] == 7)
r = run(event(args={"brand_id": "B_voltaro", "_trusted": {"tenant_id": "t_beta"}, "tenant_id": "t_beta"}, auth=ALPHA))["mcp"]["transformedGatewayRequest"]
check("forged _trusted and tenant_id arguments are removed; the token decides", r["body"]["params"]["arguments"] == {"brand_id": "B_voltaro"} and r["headers"]["x-bpademo-tenant"] == "t_alpha")
lower = event(args={}, auth=ALPHA); lower["mcp"]["gatewayRequest"]["headers"] = {"authorization": f"Bearer {ALPHA}"}
check("the authorization header is found in any case", run(lower)["mcp"]["transformedGatewayRequest"]["headers"]["x-bpademo-tenant"] == "t_alpha")
denied = lambda e: run(e)["mcp"].get("transformedGatewayResponse", {}).get("statusCode") == 403
check("no token -> refused", denied(event()))
check("an ID token -> refused", denied(event(auth=token(token_use="id", client_id="client123", **{"cognito:groups": ["BPADemo-Tenant-t_alpha"]}))))
check("a token from another app client -> refused", denied(event(auth=token(token_use="access", client_id="other", **{"cognito:groups": ["BPADemo-Tenant-t_alpha"]}))))
check("a user with no tenant group -> refused", denied(event(auth=token(token_use="access", client_id="client123", **{"cognito:groups": ["BPADemo-Approvers"]}))))
check("a user in two tenant groups -> refused", denied(event(auth=token(token_use="access", client_id="client123", **{"cognito:groups": ["BPADemo-Tenant-t_alpha", "BPADemo-Tenant-t_beta"]}))))
check("a look-alike group name -> refused", denied(event(auth=token(token_use="access", client_id="client123", **{"cognito:groups": ["XBPADemo-Tenant-t_beta", "BPADemo-Tenant-t_beta-x"]}))))
check("a garbled token -> refused", denied(event(auth="not.a-jwt")))
d = run(event(auth=token(token_use="access", client_id="client123")))["mcp"]["transformedGatewayResponse"]
check("a refusal is a JSON-RPC error with the request's id", d["body"]["error"]["code"] == -32000 and d["body"]["id"] == 7)
m = run(event(args={}, auth=token(token_use="access", client_id="machine1", scope="bpademo/agent")))["mcp"]["transformedGatewayRequest"]
check("a customer's machine client gets its brand owner from the mapping", m["headers"] == {"x-bpademo-tenant": "t_alpha", "x-bpademo-user": "machine-machine1"})
check("a machine token without the bpademo/agent scope: refused", denied(event(auth=token(token_use="access", client_id="machine1", scope="other"))))
check("an unknown machine client: refused", denied(event(auth=token(token_use="access", client_id="machine9", scope="bpademo/agent"))))
check("a user token cannot pretend to be a machine client", denied(event(auth=token(token_use="access", client_id="machine1", username="x", scope="bpademo/agent"))))
r = run(event(method="tools/list"))["mcp"]
check("tools/list passes through unchanged", r["transformedGatewayRequest"]["body"]["method"] == "tools/list" and "headers" not in r["transformedGatewayRequest"])
for n, ok in results:
    print(f"  {'PASS' if ok else 'FAIL'}  {n}")
print(f"  {sum(ok for _, ok in results)}/{len(results)} passed")
sys.exit(0 if all(ok for _, ok in results) else 1)
