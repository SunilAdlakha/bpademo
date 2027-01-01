"""
BPADemo agent on Amazon Bedrock AgentCore Runtime (stage 07).

The Runtime checks the caller's Cognito access token before this code runs (inbound JWT authorizer, BPADemo app
client only) and passes the Authorization header through. The agent forwards that same token to the AgentCore
Gateway, whose interceptor takes the tenant from it: this code never decides the tenant.

Request:  {"prompt": "..."}  or  {"triage": {"seller_id": "S0016", "brand_id": "B_kestrel"}, "draft": true, "case_id": "CASE-..."}
          With "draft": a counterfeit or grey verdict is saved as a draft notice for a person to approve (stage 08).
          The kill switch (BPADemo-Settings) stops every request.
Response: answer or triage verdict, the judge's check, model, fallback, tools, tokens, seconds, prompt version.
Each request also sends metrics to CloudWatch (namespace BPADemo/Agent) for the dashboard and alarms (fixes 7, 8),
and logs one JSON trace line (no token, no raw tool text).
"""
import base64
import json
import os
import re
import time

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp

import bpa_agent as B

app = BedrockAgentCoreApp()
NAMESPACE = "BPADemo/Agent"
AGENT_NAME = os.environ.get("AGENT_NAME", "BPADemo_Agent")
CODE_VERSION = os.environ.get("CODE_VERSION", "")
SETTINGS = os.environ.get("TABLE_SETTINGS", "BPADemo-Settings")
_cw = None
_ks = {"at": 0, "on": False}


def kill_switch_on():
    """Read at most every 15 seconds. If the setting cannot be read, the agent stops (fail closed)."""
    if time.time() - _ks["at"] > 15:
        try:
            item = boto3.client("dynamodb", region_name=B.REGION).get_item(
                TableName=SETTINGS, Key={"setting": {"S": "kill_switch"}}).get("Item", {})
            _ks.update(on=item.get("on", {}).get("BOOL", False), at=time.time())
        except Exception as exc:
            print(json.dumps({"level": "ERROR", "kill_switch_read_error": repr(exc)[:200]}))
            return True
    return _ks["on"]


def bearer(context):
    headers = {k.lower(): v for k, v in ((getattr(context, "request_headers", None) or {}).items())}
    auth = headers.get("authorization", "")
    return auth.split(" ", 1)[1] if auth.lower().startswith("bearer ") else ""


def who(token):
    """For logs and metrics only (the gateway decides access): user name and tenant group from the token."""
    try:
        p = token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:
        return {}
    groups = [g for g in c.get("cognito:groups", []) if g.startswith("BPADemo-Tenant-")]
    return {"user": c.get("username"), "tenant": groups[0].split("-", 2)[-1] if len(groups) == 1 else None}


def metrics(trace, error=False):
    global _cw
    j = trace.get("judge") or {}
    values = {"Requests": 1, "Errors": int(error or trace.get("answer") is None and not trace.get("triage")),
              "Fallbacks": int(trace.get("fell_back", False)), "GuardrailInterventions": int(bool(trace.get("guardrail_intervened"))),
              "JudgeFails": int(bool(j) and (j.get("agrees") is False or "error" in j)),
              "ToolErrors": sum(1 for c in trace.get("tools", []) if c.get("error")),
              "BudgetStops": int(bool(trace.get("budget_reached"))),
              "InputTokens": (trace.get("input_tokens") or 0) + (j.get("input_tokens") or 0),
              "OutputTokens": (trace.get("output_tokens") or 0) + (j.get("output_tokens") or 0)}
    data = [{"MetricName": k, "Value": float(v), "Unit": "Count", "Dimensions": [{"Name": "Agent", "Value": AGENT_NAME}]} for k, v in values.items()]
    data.append({"MetricName": "AnswerSeconds", "Value": float(trace.get("seconds") or 0), "Unit": "Seconds",
                 "Dimensions": [{"Name": "Agent", "Value": AGENT_NAME}]})
    try:
        _cw = _cw or boto3.client("cloudwatch", region_name=B.REGION)
        _cw.put_metric_data(Namespace=NAMESPACE, MetricData=data)
    except Exception as exc:   # metrics must never break an answer
        print(json.dumps({"level": "WARN", "metrics_error": repr(exc)[:200]}))


@app.entrypoint
def invoke(payload, context):
    token = bearer(context)
    if not token:
        return {"error": "sign in first: no access token on this request"}
    payload = payload if isinstance(payload, dict) else {}
    if kill_switch_on():
        metrics({"seconds": 0, "answer": "paused"})
        return {"error": "the agent is paused (kill switch). Ask your administrator.", "paused": True}
    tri = payload.get("triage")
    case_id = payload.get("case_id")
    if case_id is not None and not re.fullmatch(r"CASE-[A-Za-z0-9_-]{1,60}", str(case_id)):
        return {"error": "case_id must look like CASE-..."}
    if tri:
        sid, bid = str(tri.get("seller_id", "")), str(tri.get("brand_id", ""))
        if not (re.fullmatch(r"S\d{4}", sid) and re.fullmatch(r"B_[a-z]{1,20}", bid)):
            return {"error": "triage needs seller_id like S0001 and brand_id like B_kestrel"}
        question = f"Triage seller {sid} for brand {bid}: authorised, grey, counterfeit or insufficient evidence?"
    else:
        question = str(payload.get("prompt", "")).strip()
        if not 1 <= len(question) <= 2000:
            return {"error": "prompt must be 1 to 2000 characters"}
    started = time.time()
    try:
        trace = B.ask(question, token=token, triage=bool(tri))
        error = False
    except Exception as exc:
        trace = {"prompt_version": B.PROMPT_VERSION, "answer": None, "errors": [f"{type(exc).__name__}: {str(exc)[:200]}"],
                 "seconds": round(time.time() - started, 1), "fell_back": False}
        error = True
    if tri and payload.get("draft") and trace.get("triage"):
        try:
            trace["draft"] = B.create_draft(token, trace, case_id)
        except Exception as exc:
            trace["draft"] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    out = B.public(trace)
    out.update(who(token), code_version=CODE_VERSION, session_id=getattr(context, "session_id", None))
    metrics(trace, error)
    print(json.dumps({"level": "INFO", "trace": {k: v for k, v in out.items() if k != "answer"}}, default=str)[:20000])
    return out


if __name__ == "__main__":
    app.run()
