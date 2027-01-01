#!/usr/bin/env python3
"""
A customer's own agent (stage 10): Alpha Consumer Group's procurement assistant. It is not part of the BPA
service: it has its own model (Nova Lite), its own prompt, and one connection, over MCP, to the BPA service.
It signs in as Alpha's machine client (Cognito client credentials, scope bpademo/agent); the BPA service decides
what that client may see. Run it anywhere an MCP client runs; here, in CloudShell.

Usage: python3 agent/customer_agent.py "Can we restock Kestrel products from marketplace seller S0016?"
"""
import argparse, base64, json, os, sys, time, urllib.parse, urllib.request, uuid

import boto3

REGION = os.environ.get("AWS_REGION", "eu-north-1")
MODEL = os.environ.get("CUSTOMER_MODEL", "eu.amazon.nova-lite-v1:0")
PROMPT = """You are the procurement assistant for Alpha Consumer Group. Before the company restocks from, or partners
with, a marketplace seller, check the seller with the brand-protection service (the triage_seller tool) and give a
clear yes, no or wait, with the service's reasons and confidence. Do not guess: if the service cannot answer, say so.
Our brands: Kestrel (B_kestrel), Lumen (B_lumen), Otterly (B_otterly)."""


def param(name):
    return boto3.client("ssm", region_name=REGION).get_parameter(Name=f"{os.environ.get('BPADEMO_PARAM_ROOT', '/BPADemo')}/{name}")["Parameter"]["Value"]


def machine_token():
    """Client credentials from Secrets Manager; the secret is never printed."""
    s = json.loads(boto3.client("secretsmanager", region_name=REGION).get_secret_value(SecretId=param("customer/secret_name"))["SecretString"])
    body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": "bpademo/agent"}).encode()
    basic = base64.b64encode(f"{s['client_id']}:{s['client_secret']}".encode()).decode()
    req = urllib.request.Request(param("ui/auth_domain") + "/oauth2/token", data=body, method="POST",
                                 headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())["access_token"]


def mcp_url():
    return (f"https://bedrock-agentcore.{REGION}.amazonaws.com/runtimes/{urllib.parse.quote(param('customer/mcp_runtime_arn'), safe='')}"
            f"/invocations?qualifier=DEFAULT")


def run(question, token=None, url=None, model=None):
    from strands import Agent
    from strands.models import BedrockModel
    from strands.tools.mcp import MCPClient
    token = token or machine_token()
    headers = {"Authorization": f"Bearer {token}",
               "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"alpha-procurement-{uuid.uuid4()}"}   # one per client session
    started = time.time()
    with MCPClient(url=url or mcp_url(), headers=headers, startup_timeout=60) as bpa:
        tools = bpa.list_tools_sync()
        agent = Agent(model=model or BedrockModel(model_id=MODEL, region_name=REGION, temperature=0.1),
                      tools=tools, system_prompt=PROMPT, callback_handler=None)
        result = agent(question)
    calls = [b["toolUse"]["name"] for m in agent.messages for b in m.get("content", []) if "toolUse" in b]
    import re
    answer = re.sub(r"<thinking>.*?</thinking>", "", str(result), flags=re.S).strip()   # Nova's working notes
    return {"answer": answer, "bpa_tools_offered": sorted(t.tool_name for t in tools), "bpa_tools_called": calls,
            "seconds": round(time.time() - started, 1)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    out = run(ap.parse_args().question)
    print(out["answer"])
    print(f"\n[customer agent: {MODEL} | BPA tools called {out['bpa_tools_called']} | {out['seconds']} s]")
