"""
BPADemo approver decision (stage 08). Stage 09's chat UI calls it through an HTTP API whose Cognito JWT
authorizer puts the verified token's claims in event.requestContext.authorizer.jwt.claims. Only those claims are
trusted; the body gives just the draft, the decision and a comment.
Rules (fix 10):
  - the approver is in BPADemo-Approvers and in the same brand owner's group as the draft
  - the approver is not the person who asked for the draft (separation of duties)
  - to APPROVE, the approver must have MFA (an authenticator app) set up; rejecting is always allowed
  - the kill switch blocks approvals
Then it resumes the waiting workflow with SendTaskSuccess.
"""
import json
import os
import re
import time

import boto3

APPROVALS = os.environ.get("TABLE_APPROVALS", "BPADemo-Approvals")
DRAFTS = os.environ.get("TABLE_DRAFTS", "BPADemo-Drafts")
SETTINGS = os.environ.get("TABLE_SETTINGS", "BPADemo-Settings")
POOL_ID = os.environ.get("USER_POOL_ID", "")
APPROVER_GROUP = os.environ.get("APPROVER_GROUP", "BPADemo-Approvers")
GROUP_PREFIX = os.environ.get("TENANT_GROUP_PREFIX", "BPADemo-Tenant-")
ddb, sfn, idp = boto3.client("dynamodb"), boto3.client("stepfunctions"), boto3.client("cognito-idp")


def reply(code, body):
    print(json.dumps({"level": "INFO", "component": "approve", "status": code, **{k: v for k, v in body.items() if k != "notice_text"}}))
    return {"statusCode": code, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}


def groups_of(claims):
    g = claims.get("cognito:groups", [])
    if isinstance(g, str):   # HTTP API authorizers can pass a list as "[a b]"
        g = [x for x in re.split(r"[\s,\[\]]+", g) if x]
    return g


def has_mfa(username):
    u = idp.admin_get_user(UserPoolId=POOL_ID, Username=username)
    return "SOFTWARE_TOKEN_MFA" in (u.get("UserMFASettingList") or [])


def handler(event, context=None):
    claims = (((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims") or {}
    if claims.get("token_use") != "access" or not claims.get("username"):
        return reply(401, {"error": "sign in first"})
    try:
        body = json.loads(event.get("body") or "{}")
    except ValueError:
        return reply(400, {"error": "the body must be JSON"})
    draft_id, decision, comment = str(body.get("draft_id", "")), body.get("decision"), str(body.get("comment", ""))[:500]
    if decision not in ("approve", "reject") or not re.fullmatch(r"CASE-[A-Za-z0-9_-]{1,60}#S\d{4}", draft_id):
        return reply(400, {"error": "give draft_id and decision approve or reject"})
    user, groups = claims["username"], groups_of(claims)
    tenants = [g[len(GROUP_PREFIX):] for g in groups if g.startswith(GROUP_PREFIX)]
    if APPROVER_GROUP not in groups or len(tenants) != 1:
        return reply(403, {"error": "only approvers linked to one brand owner can decide on notices"})
    t = tenants[0]
    item = ddb.get_item(TableName=APPROVALS, Key={"draft_key": {"S": f"{t}#{draft_id}"}}, ConsistentRead=True).get("Item")
    if not item:   # also what another brand owner's approver sees: no such draft for them
        return reply(404, {"error": "no draft waiting for approval with that ID in your account"})
    if item.get("status", {}).get("S") != "pending" or "task_token" not in item:
        return reply(409, {"error": f"this draft is already {item.get('status', {}).get('S')}"})
    draft = ddb.get_item(TableName=DRAFTS, Key={"tenant_id": {"S": t}, "draft_id": {"S": draft_id}}, ConsistentRead=True)["Item"]
    if draft.get("requested_by", {}).get("S") == user:
        return reply(403, {"error": "you asked for this draft, so someone else must decide on it"})
    if decision == "approve":
        ks = ddb.get_item(TableName=SETTINGS, Key={"setting": {"S": "kill_switch"}}, ConsistentRead=True).get("Item", {})
        if ks.get("on", {}).get("BOOL", False):
            return reply(423, {"error": "the kill switch is on: approvals are paused"})
        if not has_mfa(user):
            return reply(403, {"error": "set up MFA (an authenticator app) on your account before you approve notices"})
    out = {"decision": decision, "approver": user, "comment": comment, "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        ddb.update_item(TableName=APPROVALS, Key={"draft_key": {"S": f"{t}#{draft_id}"}},
                        UpdateExpression="SET #s = :d, approver = :a", ConditionExpression="#s = :p",
                        ExpressionAttributeNames={"#s": "status"},
                        ExpressionAttributeValues={":d": {"S": "deciding"}, ":a": {"S": user}, ":p": {"S": "pending"}})
    except ddb.exceptions.ConditionalCheckFailedException:
        return reply(409, {"error": "someone else is deciding on this draft"})
    sfn.send_task_success(taskToken=item["task_token"]["S"], output=json.dumps(out))
    return reply(200, {"draft_id": draft_id, "decision": decision, "approver": user,
                       "status": "approved: ready to send" if decision == "approve" else "rejected"})
