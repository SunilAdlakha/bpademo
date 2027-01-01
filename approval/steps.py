"""
BPADemo approval workflow steps (stage 08), called by the Step Functions state machine BPADemo-ApprovalFlow.
  guard     is the kill switch on?
  await     the workflow is waiting for a person: store its task token, mark the draft
  finalize  record the outcome (approved, rejected, halted, expired, failed) on the draft
Every step writes an audit record to the audit bucket (Object Lock, governance mode; fix 5): what happened,
the draft's prompt version, model, tools, judge verdict, requester and approver.
"""
import json
import os
import time
import uuid

import boto3
from boto3.dynamodb.types import TypeDeserializer

DRAFTS = os.environ.get("TABLE_DRAFTS", "BPADemo-Drafts")
APPROVALS = os.environ.get("TABLE_APPROVALS", "BPADemo-Approvals")
SETTINGS = os.environ.get("TABLE_SETTINGS", "BPADemo-Settings")
AUDIT_BUCKET = os.environ.get("AUDIT_BUCKET", "")
ddb, s3 = boto3.client("dynamodb"), boto3.client("s3")
_des = TypeDeserializer()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def kill_switch_on():
    item = ddb.get_item(TableName=SETTINGS, Key={"setting": {"S": "kill_switch"}}, ConsistentRead=True).get("Item", {})
    return item.get("on", {}).get("BOOL", False)


def get_draft(t, d):
    item = ddb.get_item(TableName=DRAFTS, Key={"tenant_id": {"S": t}, "draft_id": {"S": d}}, ConsistentRead=True).get("Item")
    return {k: _des.deserialize(v) for k, v in item.items()} if item else None


def set_status(t, d, status, extra=None):
    names, values, sets = {"#s": "status"}, {":s": {"S": status}, ":u": {"S": now()}}, ["#s = :s", "updated_at = :u"]
    for i, (k, v) in enumerate((extra or {}).items()):
        names[f"#k{i}"] = k
        values[f":v{i}"] = {"S": str(v)}
        sets.append(f"#k{i} = :v{i}")
    ddb.update_item(TableName=DRAFTS, Key={"tenant_id": {"S": t}, "draft_id": {"S": d}},
                    UpdateExpression="SET " + ", ".join(sets), ExpressionAttributeNames=names, ExpressionAttributeValues=values)


def audit(t, d, event_name, detail=None):
    draft = get_draft(t, d) or {}
    record = {"event": event_name, "at": now(), "tenant_id": t, "draft_id": d,
              "case_id": draft.get("case_id"), "seller_id": draft.get("seller_id"), "brand_id": draft.get("brand_id"),
              "verdict": draft.get("verdict"), "notice_type": draft.get("notice_type"),
              "confidence": float(draft["confidence"]) if "confidence" in draft else None,
              "judge": {"agrees": draft.get("judge_agrees"), "confidence": float(draft["judge_confidence"]) if "judge_confidence" in draft else None,
                        "note": draft.get("judge_note")},
              "prompt_version": draft.get("prompt_version"), "model": draft.get("model"), "tools_used": draft.get("tools_used"),
              "requested_by": draft.get("requested_by"), "approver": draft.get("approver"), "detail": detail or {}}
    day = record["at"][:10].replace("-", "/")
    key = f"audit/tenant={t}/{day}/{d.replace('#', '_')}/{record['at']}-{event_name}-{uuid.uuid4().hex[:6]}.json"
    s3.put_object(Bucket=AUDIT_BUCKET, Key=key, Body=json.dumps(record, default=str).encode(), ContentType="application/json",
                  ChecksumAlgorithm="SHA256")   # Object Lock buckets need a checksum on every write
    return key


def handler(event, context=None):
    action, t, d = event.get("action"), event.get("tenant_id"), event.get("draft_id")
    if action == "guard":
        on = kill_switch_on()
        if not on and event.get("stage") == "start":
            audit(t, d, "drafted")
        return {"halted": on}
    if action == "await":
        ddb.put_item(TableName=APPROVALS, Item={"draft_key": {"S": f"{t}#{d}"}, "tenant_id": {"S": t}, "draft_id": {"S": d},
                                                "task_token": {"S": event["token"]}, "status": {"S": "pending"},
                                                "created_at": {"S": now()}})
        set_status(t, d, "awaiting_approval")
        audit(t, d, "awaiting_approval")
        return {"ok": True}
    if action == "finalize":
        outcome = event["outcome"]
        decision = event.get("decision") or {}
        extra = {k: v for k, v in (("approver", decision.get("approver")), ("decision_comment", decision.get("comment"))) if v}
        status = {"approved": "approved_ready_to_send", "rejected": "rejected", "halted": "halted_by_kill_switch",
                  "expired": "expired", "failed": "failed"}[outcome]
        set_status(t, d, status, extra)
        ddb.update_item(TableName=APPROVALS, Key={"draft_key": {"S": f"{t}#{d}"}}, UpdateExpression="SET #s = :s REMOVE task_token",
                        ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues={":s": {"S": outcome}})
        key = audit(t, d, outcome, {"error": str(event.get("error"))[:500]} if event.get("error") else {})
        return {"status": status, "audit_key": key}
    raise ValueError(f"unknown action {action!r}")
