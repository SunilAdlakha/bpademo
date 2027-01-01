"""
The BPA agent as an MCP server, for customers' own agents (stage 10, plan 3.6). Runs on AgentCore Runtime
(protocol MCP, 0.0.0.0:8000/mcp, stateless). The Runtime accepts only tokens from registered customer machine
clients (Cognito client credentials, scope bpademo/agent) and passes the Authorization header here. The BPA agent
forwards that token to the gateway, whose interceptor maps the client to its brand owner: this code never decides
the tenant.

Tools (read-only: a customer's agent can ask and triage, but cannot draft or approve notices):
  service_status        who you are, and your remaining requests this minute (no model)
  ask_brand_protection  ask the BPA agent a question about your listings, sellers, prices or evidence
  triage_seller         the agent's verdict on one seller for one brand, checked by the judge
Every call: kill switch, then a per-brand-owner limit of RATE_LIMIT_PER_MINUTE requests a minute (fix 10).
"""
import base64
import json
import os
import re
import time

import boto3
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError   # its message reaches the caller
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

import bpa_agent as B

os.environ.setdefault("AGENT_NAME", "BPADemo_McpServer")
import runtime_app as RA  # noqa: E402  (kill switch and metrics, shared with the chat agent)

RATES = os.environ.get("TABLE_RATES", "BPADemo-RateLimits")
LIMIT = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "10"))
CLIENT_TENANTS = json.loads(os.environ.get("CLIENT_TENANTS", "{}") or "{}")
_ddb = None

mcp = MCPServer(name="BPADemo brand protection",
                instructions="Brand-protection checks for marketplace sellers. Answers cover only your own brands.")


def token_of(ctx):
    h = {k.lower(): v for k, v in (ctx.headers or {}).items()}
    auth = h.get("authorization", "")
    return auth.split(" ", 1)[1] if auth.lower().startswith("bearer ") else ""


def claims_of(token):
    try:
        p = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:
        return {}


def admit(token):
    """Kill switch, then the per-brand-owner limit. Returns (tenant, remaining) or raises ToolError with a plain reason."""
    if not token:
        raise ToolError("no access token on this request")
    if RA.kill_switch_on():
        raise ToolError("the brand-protection service is paused (kill switch); try again later")
    c = claims_of(token)
    tenant = CLIENT_TENANTS.get(c.get("client_id"))   # for limits and logs only; the gateway enforces access
    if not tenant:
        raise ToolError("this client is not registered with a brand owner")
    global _ddb
    _ddb = _ddb or boto3.client("dynamodb", region_name=B.REGION)
    minute = int(time.time() // 60)
    try:
        r = _ddb.update_item(TableName=RATES, Key={"key": {"S": f"{tenant}#{minute}"}},
                             UpdateExpression="ADD calls :one SET expires_at = :ttl",
                             ConditionExpression="attribute_not_exists(calls) OR calls < :limit",
                             ExpressionAttributeValues={":one": {"N": "1"}, ":limit": {"N": str(LIMIT)}, ":ttl": {"N": str((minute + 2) * 60)}},
                             ReturnValues="UPDATED_NEW")
    except _ddb.exceptions.ConditionalCheckFailedException:
        RA.metrics({"seconds": 0, "answer": "throttled"})
        raise ToolError(f"rate limit: {LIMIT} requests a minute per brand owner; try again in {60 - int(time.time() % 60)} s")
    return tenant, LIMIT - int(r["Attributes"]["calls"]["N"])


def summary(trace):
    keep = ("answer", "triage", "judge", "model", "fell_back", "prompt_version", "input_tokens", "output_tokens", "seconds", "errors")
    t = {k: trace[k] for k in keep if trace.get(k) is not None}
    t["tools"] = [{"tool": c["tool"], "rows": c.get("rows"), "refused": bool(c.get("error"))} for c in trace.get("tools", [])]
    return t


@mcp.tool()
def service_status(ctx: Context) -> str:
    """Who the service sees you as (your brand owner), and how many requests you have left this minute."""
    tenant, remaining = admit(token_of(ctx))
    return json.dumps({"brand_owner": tenant, "requests_left_this_minute": remaining, "limit_per_minute": LIMIT})


@mcp.tool()
def ask_brand_protection(question: str, ctx: Context) -> str:
    """Ask the brand-protection agent about your own listings, sellers, prices (MAP) or buyer evidence.

    Args:
        question: The question, 3 to 1000 characters.
    """
    if not 3 <= len(question.strip()) <= 1000:
        raise ToolError("question must be 3 to 1000 characters")
    token = token_of(ctx)
    admit(token)
    trace = B.ask(question.strip(), token=token)
    RA.metrics(trace)
    return json.dumps(summary(trace), default=str)


@mcp.tool()
def triage_seller(seller_id: str, brand_id: str, ctx: Context) -> str:
    """Should we trust this marketplace seller for this brand? Returns authorised, grey, counterfeit or
    insufficient_evidence, the recommended action, the reasons, and an independent judge's check.

    Args:
        seller_id: Seller ID such as S0016.
        brand_id: Brand ID such as B_kestrel.
    """
    if not (re.fullmatch(r"S\d{4}", seller_id) and re.fullmatch(r"B_[a-z]{1,20}", brand_id)):
        raise ToolError("seller_id looks like S0001 and brand_id like B_kestrel")
    token = token_of(ctx)
    admit(token)
    trace = B.ask(f"Triage seller {seller_id} for brand {brand_id}: authorised, grey, counterfeit or insufficient evidence?",
                  token=token, triage=True)
    RA.metrics(trace)
    return json.dumps(summary(trace), default=str)


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request: Request) -> JSONResponse:
    return JSONResponse({"status": "Healthy"})


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
