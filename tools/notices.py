"""
BPADemo draft_notice tool (stage 08): saves a draft enforcement notice and starts the approval workflow.

Behind the AgentCore Gateway, like the other tools, but hidden from the model: the agent's code calls it after a
triage, with the signed-in user's token, so the tenant and the requester both come from the token (the
interceptor's x-bpademo-tenant and x-bpademo-user headers). Nothing is sent to anyone: a person must approve.
  - kill switch on -> refused
  - idempotent: the draft key is case ID + seller ID; a repeat returns the existing draft and starts nothing
  - the notice text comes from a fixed template, not from the model; the model's reasons are attached as evidence
"""
import hashlib
import json
import os
import re
import time
from decimal import Decimal

import app   # shares the tenant rules and input patterns with the read-only tools

DRAFTS = os.environ.get("TABLE_DRAFTS", "BPADemo-Drafts")
SETTINGS = os.environ.get("TABLE_SETTINGS", "BPADemo-Settings")
STATE_MACHINE_ARN = os.environ.get("STATE_MACHINE_ARN", "")
USER_HEADER = "x-bpademo-user"
ACTIONS = {"counterfeit": "test_buy_then_takedown", "grey": "reseller_outreach_or_authorisation_review"}
TEMPLATES = {
    "test_buy_then_takedown": (
        "To: {marketplace} brand protection team\n"
        "Re: suspected counterfeit {brand_name} goods sold by {seller_name} ({seller_id})\n\n"
        "On behalf of {tenant_name}, owner of the {brand_name} brand, we ask you to review the listings below. "
        "Our review found evidence that the goods are not genuine. We will complete a test purchase before any "
        "formal takedown request.\n\nListings: {listings}\n\nCase {case_id}. This notice was drafted with an AI "
        "assistant and approved by a member of our brand-protection team."),
    "reseller_outreach_or_authorisation_review": (
        "To: {seller_name} ({seller_id})\n"
        "Re: sale of {brand_name} goods without authorisation\n\n"
        "{tenant_name} has noticed that you sell {brand_name} products, and you are not on our authorised "
        "reseller list. Please contact us to discuss becoming an authorised reseller, or stop selling these "
        "products.\n\nListings: {listings}\n\nCase {case_id}. This message was drafted with an AI assistant and "
        "approved by a member of our brand-protection team."),
}
def _tenant_names():
    """Each tenant's signing name: tenant_names.json, packaged by stage 08 from tenants/ (stage F02).
    Falls back to the two original tenants when the file is not in the package."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tenant_names.json")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {"t_alpha": "Alpha Consumer Group", "t_beta": "Beta Brands"}


TENANT_NAMES = _tenant_names()


def requester_of(context):
    _, headers = app.gateway_context(context)
    u = str(headers.get(USER_HEADER, ""))
    if not re.fullmatch(r"[A-Za-z0-9_.@+-]{1,128}", u):
        raise app.ToolError("no verified user on this call; it must come through the BPADemo gateway")
    return u


def kill_switch_on():
    item = app.client("dynamodb").get_item(TableName=SETTINGS, Key={"setting": {"S": "kill_switch"}}).get("Item", {})
    return item.get("on", {}).get("BOOL", False)


def text_list(v, n, size):
    items = v if isinstance(v, list) else ([v] if v else [])
    return [str(x)[:size] for x in items[:n]]


def draft_notice(event, t, user):
    seller = app.arg(event, "seller_id", "seller_id", required=True)
    brand = app.arg(event, "brand_id", "brand_id", required=True)
    verdict = str(event.get("verdict", ""))
    if verdict not in ACTIONS:
        raise app.ToolError("verdict must be counterfeit or grey: authorised sellers get no notice")
    case_id = str(event.get("case_id") or f"CASE-{brand}-{seller}")
    if not re.fullmatch(r"CASE-[A-Za-z0-9_-]{1,60}", case_id):
        raise app.ToolError("case_id must look like CASE-...")
    try:
        conf = round(float(event.get("confidence", 0)), 2)
        judge_conf = round(float(event.get("judge_confidence", 0)), 2)
    except (TypeError, ValueError):
        raise app.ToolError("confidence values must be numbers between 0 and 1")
    if kill_switch_on():
        raise app.ToolError("the kill switch is on: no notices can be drafted")
    # the seller must have listings for this tenant's brand (no drafts about other tenants' data)
    rows = app.run_sql("""SELECT l.listing_id, l.marketplace_id, s.name AS seller_name
FROM listing l JOIN product p ON p.product_id = l.product_id AND p.tenant_id = l.tenant_id
JOIN seller s ON s.seller_id = l.seller_id
WHERE l.tenant_id = ? AND p.brand_id = ? AND l.seller_id = ? ORDER BY l.listing_id LIMIT 20""", [t, brand, seller])
    if not rows:
        raise app.ToolError("no listings for this seller and brand in your account")
    action = ACTIONS[verdict]
    draft_id = f"{case_id}#{seller}"
    notice = TEMPLATES[action].format(
        marketplace=rows[0]["marketplace_id"], brand_name=brand.split("_", 1)[1].capitalize(), seller_name=rows[0]["seller_name"],
        seller_id=seller, tenant_name=TENANT_NAMES.get(t, t), listings=", ".join(r["listing_id"] for r in rows), case_id=case_id)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    exec_name = "bpademo-" + hashlib.sha256(f"{t}#{draft_id}".encode()).hexdigest()[:40]
    item = {"tenant_id": t, "draft_id": draft_id, "case_id": case_id, "seller_id": seller, "brand_id": brand,
            "seller_name": rows[0]["seller_name"], "listing_ids": [r["listing_id"] for r in rows], "verdict": verdict,
            "notice_type": action, "notice_text": notice, "confidence": Decimal(str(conf)),
            "reasons": text_list(event.get("reasons"), 6, 300),
            "judge_agrees": bool(event.get("judge_agrees")), "judge_confidence": Decimal(str(judge_conf)),
            "judge_note": str(event.get("judge_note", ""))[:300], "prompt_version": str(event.get("prompt_version", ""))[:20],
            "model": str(event.get("model", ""))[:80], "tools_used": text_list(event.get("tools_used"), 20, 40),
            "requested_by": user, "created_at": now, "status": "drafted", "execution_name": exec_name}
    ddb = app.client("dynamodb")
    from boto3.dynamodb.types import TypeSerializer
    ser = TypeSerializer()
    try:
        ddb.put_item(TableName=DRAFTS, Item={k: ser.serialize(v) for k, v in item.items()},
                     ConditionExpression="attribute_not_exists(draft_id)")
        created = True
    except ddb.exceptions.ConditionalCheckFailedException:
        created = False
    if created:
        sfn = app.client("stepfunctions")
        r = sfn.start_execution(stateMachineArn=STATE_MACHINE_ARN, name=exec_name,
                                input=json.dumps({"tenant_id": t, "draft_id": draft_id}))
        ddb.update_item(TableName=DRAFTS, Key={"tenant_id": {"S": t}, "draft_id": {"S": draft_id}},
                        UpdateExpression="SET execution_arn = :a", ExpressionAttributeValues={":a": {"S": r["executionArn"]}})
        return [{"draft_id": draft_id, "status": "awaiting_approval", "created": True, "notice_type": action,
                 "notice_text": notice}], app.MAX_ROWS, ["Draft saved and sent for approval. Nothing is sent until a person approves it."]
    existing = ddb.get_item(TableName=DRAFTS, Key={"tenant_id": {"S": t}, "draft_id": {"S": draft_id}})["Item"]
    return [{"draft_id": draft_id, "status": existing["status"]["S"], "created": False, "notice_type": action}], app.MAX_ROWS, \
        ["This case already has a draft for this seller: nothing new was created."]


def handler(event, context=None):
    started = time.time()
    event = event if isinstance(event, dict) else {}
    out = {"tool": "draft_notice"}
    try:
        t = app.tenant_of(event, context)
        user = requester_of(context)
        rows, n, notes = draft_notice(event, t, user)
        out.update({"tenant_id": t, "row_count": len(rows), "truncated": False, "rows": rows, "notes": notes})
    except app.ToolError as e:
        out["error"] = str(e)
    except Exception as e:
        out["error"] = f"internal error ({type(e).__name__}); see the tool's log"
        print(json.dumps({"level": "ERROR", "tool": "draft_notice", "exception": repr(e)[:500]}))
    print(json.dumps({"level": "INFO", "tool": "draft_notice", "tenant_id": out.get("tenant_id"), "error": out.get("error"),
                      "draft": (out.get("rows") or [{}])[0].get("draft_id"), "created": (out.get("rows") or [{}])[0].get("created"),
                      "ms": int((time.time() - started) * 1000)}))
    return out
