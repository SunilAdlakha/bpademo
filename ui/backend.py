"""
BPADemo chat UI backend (stage 09). One function, two entry points:

  Function URL  POST /chat     Forwards the signed-in user's access token and message to the agent on AgentCore
                               Runtime, which checks the token (Cognito, BPADemo app client only). This function
                               adds no rights of its own: no token, no answer. A function URL is used because a
                               triage takes about 35 seconds, more than an HTTP API allows.
  HTTP API      GET /drafts    The caller's brand owner's draft notices, newest first. The API's Cognito JWT
                               authorizer has already checked the token; the brand owner comes from its group.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

import boto3
from boto3.dynamodb.types import TypeDeserializer

REGION = os.environ.get("AWS_REGION", "eu-north-1")
RUNTIME_ARN = os.environ.get("RUNTIME_ARN", "")
QUALIFIER = os.environ.get("RUNTIME_QUALIFIER", "live")
DRAFTS = os.environ.get("TABLE_DRAFTS", "BPADemo-Drafts")
GROUP_PREFIX = os.environ.get("TENANT_GROUP_PREFIX", "BPADemo-Tenant-")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "")
_des, _ddb = TypeDeserializer(), None
SHOWN = ("draft_id", "case_id", "status", "seller_id", "seller_name", "brand_id", "verdict", "notice_type", "confidence",
         "judge_agrees", "judge_confidence", "judge_note", "reasons", "listing_ids", "notice_text", "prompt_version",
         "model", "requested_by", "created_at", "updated_at", "approver", "decision_comment")


def reply(code, body):
    return {"statusCode": code, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(body, default=str)}


def plain(v):
    if isinstance(v, list):
        return [plain(x) for x in v]
    return float(v) if v.__class__.__name__ == "Decimal" else v


def list_drafts(event):
    global _ddb
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        groups = [g for g in re.split(r"[\s,\[\]]+", groups) if g]
    tenants = [g[len(GROUP_PREFIX):] for g in groups if g.startswith(GROUP_PREFIX)]
    if len(tenants) != 1:
        return reply(403, {"error": "your account is not linked to one brand owner"})
    _ddb = _ddb or boto3.client("dynamodb", region_name=REGION)
    items = _ddb.query(TableName=DRAFTS, KeyConditionExpression="tenant_id = :t",
                       ExpressionAttributeValues={":t": {"S": tenants[0]}}, Limit=100)["Items"]
    drafts = [{k: plain(_des.deserialize(v)) for k, v in i.items() if k in SHOWN} for i in items]
    drafts.sort(key=lambda d: d.get("created_at", ""), reverse=True)
    return reply(200, {"tenant": tenants[0], "user": claims.get("username"), "groups": groups,
                       "approver": "BPADemo-Approvers" in groups, "drafts": drafts[:50]})


def chat(event):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if ALLOWED_ORIGIN and headers.get("origin") not in (None, ALLOWED_ORIGIN):
        return reply(403, {"error": "unknown origin"})
    auth = headers.get("authorization", "")
    if not auth.lower().startswith("bearer ") or len(auth) > 8000:
        return reply(401, {"error": "sign in first"})
    try:
        body = json.loads(event.get("body") or "{}")
    except ValueError:
        return reply(400, {"error": "the body must be JSON"})
    payload = {k: body[k] for k in ("prompt", "triage", "draft", "case_id") if k in body}
    url = (f"https://bedrock-agentcore.{REGION}.amazonaws.com/runtimes/{urllib.parse.quote(RUNTIME_ARN, safe='')}"
           f"/invocations?qualifier={QUALIFIER}")
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": auth, "Content-Type": "application/json",
        "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"bpademo-ui-{uuid.uuid4()}-{uuid.uuid4().hex[:6]}"})
    try:
        with urllib.request.urlopen(req, timeout=85) as r:
            return reply(r.status, json.loads(r.read().decode()))
    except urllib.error.HTTPError as e:
        return reply(e.code, {"error": "the agent refused the request" if e.code in (401, 403) else f"agent error {e.code}"})
    except Exception as e:
        print(json.dumps({"level": "ERROR", "chat_error": repr(e)[:300]}))
        return reply(504, {"error": "the agent did not answer in time; try again"})


def handler(event, context=None):
    if event.get("routeKey") == "GET /drafts":
        return list_drafts(event)
    if (event.get("requestContext") or {}).get("http", {}).get("method") == "POST":
        return chat(event)
    return reply(404, {"error": "not found"})
