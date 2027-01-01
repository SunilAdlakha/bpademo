"""
BPADemo AgentCore Gateway REQUEST interceptor (stage 06, Well-Architected fix 1).

Runs before every call the gateway makes to a tool. The gateway has already checked the caller's Cognito
access token (signature, expiry, issuer, and that it was issued to the BPADemo app client), so this function
only reads its claims. For tools/call it:
  1. requires an access token for the expected app client,
  2. takes the tenant from the token's one BPADemo-Tenant-<tenant> group (none or several -> refused),
  3. removes any "_trusted" or "tenant_id" argument the agent sent,
  4. sets the x-bpademo-tenant header (and x-bpademo-user, who asked), which the gateway forwards to the tool
     and which override any header of those names the client sent.
Other MCP methods (initialize, tools/list) pass through unchanged. One JSON log line per decision.
"""
import base64
import json
import os
import re

APP_CLIENT_ID = os.environ.get("APP_CLIENT_ID", "")
GROUP_PREFIX = os.environ.get("TENANT_GROUP_PREFIX", "BPADemo-Tenant-")
TENANT_HEADER = os.environ.get("TENANT_HEADER", "x-bpademo-tenant")
USER_HEADER = os.environ.get("USER_HEADER", "x-bpademo-user")
STRIP = ("_trusted", "tenant_id")
# stage 10: machine clients (a customer's own agent, client-credentials tokens) -> their brand owner
CLIENT_TENANTS = json.loads(os.environ.get("CLIENT_TENANTS", "{}") or "{}")
MACHINE_SCOPE = os.environ.get("MACHINE_SCOPE", "bpademo/agent")


def claims_of(headers):
    auth = next((v for k, v in (headers or {}).items() if k.lower() == "authorization"), "")
    token = auth.split(" ", 1)[1] if auth.lower().startswith("bearer ") else ""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:
        return {}


def tenant_from(claims):
    if claims.get("token_use") != "access":
        return None, "an access token is required"
    cid = claims.get("client_id")
    if cid and cid in CLIENT_TENANTS and "username" not in claims:   # a customer's machine client
        if MACHINE_SCOPE not in str(claims.get("scope", "")).split():
            return None, f"the machine token lacks the {MACHINE_SCOPE} scope"
        t = CLIENT_TENANTS[cid]
        return (t, None) if re.fullmatch(r"t_[a-z]{1,20}", str(t)) else (None, "this machine client has no valid brand owner")
    if not APP_CLIENT_ID or cid != APP_CLIENT_ID:   # unset -> refuse everything
        return None, "the token was not issued to the BPADemo app"
    pat = re.compile(re.escape(GROUP_PREFIX) + r"(t_[a-z]{1,20})")
    tenants = sorted({m.group(1) for g in claims.get("cognito:groups", []) for m in [pat.fullmatch(g)] if m})
    if len(tenants) != 1:
        return None, "the signed-in user must belong to exactly one brand owner" if tenants else "the signed-in user has no brand owner"
    return tenants[0], None


def deny(body, message):
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayResponse": {
        "statusCode": 403,
        "body": {"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32000, "message": f"Permission denied: {message}"}}}}}


def handler(event, context=None):
    req = (event.get("mcp") or {}).get("gatewayRequest") or {}
    body = req.get("body") or {}
    method = body.get("method", "")
    log = {"level": "INFO", "component": "interceptor", "method": method}
    if method != "tools/call":
        print(json.dumps({**log, "decision": "pass"}))
        return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": {"body": body}}}

    params = dict(body.get("params") or {})
    tool = params.get("name", "")
    claims = claims_of(req.get("headers"))
    tenant, why = tenant_from(claims)
    log.update(tool=tool, user=claims.get("username") or f"machine-{claims.get('client_id')}")
    if not tenant:
        print(json.dumps({**log, "decision": "deny", "reason": why}))
        return deny(body, why)
    args = dict(params.get("arguments") or {})
    stripped = [k for k in STRIP if k in args]
    for k in stripped:
        args.pop(k)
    params["arguments"] = args
    print(json.dumps({**log, "decision": "allow", "tenant_id": tenant, "stripped": stripped}))
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": {
        "headers": {TENANT_HEADER: tenant, USER_HEADER: str(claims.get("username") or f"machine-{claims.get('client_id')}")},
        "body": {**body, "params": params}}}}
