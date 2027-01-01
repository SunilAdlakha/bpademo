#!/usr/bin/env python3
"""
Stage 08 checks against real AWS. One agent request (Nova Pro triage + Claude Haiku judge); the rest has no model.
  drafts through the gateway (idempotent, tenant from the token), approver rules (tenant, separation of duties,
  MFA to approve), a rejection that runs the workflow to the end, audit records locked in S3, the kill switch
  (tool, approvals and the agent), and an agent triage that leaves a draft waiting for a person to approve.
Usage: python3 approval/stage08_checks.py --gateway URL --runtime-arn ARN --pool POOL --client CLIENT
         --approve-fn NAME --audit-bucket B --settings TABLE --drafts TABLE --region R
"""
import argparse, base64, json, os, sys, time

import boto3

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "lib"), os.path.join(HERE, "..", "gateway"), os.path.join(HERE, "..", "agent")]
from test_tokens import access_token  # noqa: E402
from stage06_checks import MCP  # noqa: E402
from stage07_checks import invoke as runtime_invoke  # noqa: E402


def claims(token):
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


def main():
    ap = argparse.ArgumentParser()
    for x in ("gateway", "runtime-arn", "pool", "client", "approve-fn", "audit-bucket", "settings", "drafts", "region"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    lam, s3, ddb, sfn = (boto3.client(n, region_name=a.region) for n in ("lambda", "s3", "dynamodb", "stepfunctions"))
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{('  [' + str(detail)[:200] + ']') if detail and not ok else ''}")

    def kill(on):
        ddb.put_item(TableName=a.settings, Item={"setting": {"S": "kill_switch"}, "on": {"BOOL": on},
                                                 "by": {"S": "stage08_checks"}, "at": {"S": time.strftime("%Y-%m-%dT%H:%M:%SZ")}})

    tok = {u: access_token(a.pool, a.client, u, a.region) for u in ("bpademo-alpha", "bpademo-beta", "bpademo-approver-alpha", "bpademo-approver-beta")}
    print("  (test users signed in with new one-time random passwords; nothing printed or stored)")

    def draft(user, **args):
        m = MCP(a.gateway, tok[user]); m.start()
        names = {t["name"].split("___")[-1]: t for t in m.rpc("tools/list")[1].get("result", {}).get("tools", [])}
        return m.call(names, "draft_notice", **args)[1]

    def decide(user, draft_id, decision):
        ev = {"requestContext": {"authorizer": {"jwt": {"claims": claims(tok[user])}}},
              "body": json.dumps({"draft_id": draft_id, "decision": decision, "comment": "stage 08 check"})}
        r = json.loads(lam.invoke(FunctionName=a.approve_fn, Payload=json.dumps(ev).encode())["Payload"].read())
        return r.get("statusCode"), json.loads(r.get("body") or "{}")

    kill(False)
    case = "CASE-CHECK-" + time.strftime("%Y%m%d%H%M%S")
    args = {"seller_id": "S0011", "brand_id": "B_kestrel", "verdict": "grey", "case_id": case, "confidence": 0.8,
            "reasons": ["No authorisation record", "Reviews call the goods genuine imports"], "judge_agrees": True,
            "judge_confidence": 0.7, "prompt_version": "v2", "model": "check", "tools_used": ["seller_authorisation", "search_evidence"]}
    r = draft("bpademo-alpha", **args)
    d = (r.get("rows") or [{}])[0]
    did = d.get("draft_id")
    check("Alpha's draft saved through the gateway and sent for approval", d.get("created") and d.get("status") == "awaiting_approval", r)
    r2 = draft("bpademo-alpha", **args)
    check("the same case and seller again: the same draft, nothing new", (r2.get("rows") or [{}])[0].get("created") is False, r2)
    r3 = draft("bpademo-beta", **args)
    check("Beta cannot draft about Alpha's brand", "error" in r3, r3)

    time.sleep(3)
    s, b = decide("bpademo-approver-beta", did, "approve")
    check("Beta's approver cannot see Alpha's draft (404)", s == 404, (s, b))
    s, b = decide("bpademo-alpha", did, "approve")
    check("a user who is not an approver cannot decide (403)", s == 403, (s, b))
    s, b = decide("bpademo-approver-alpha", did, "approve")
    check("an approver without MFA cannot approve (403)", s == 403 and "MFA" in b.get("error", ""), (s, b))
    s, b = decide("bpademo-approver-alpha", did, "reject")
    check("the approver rejects it (rejecting needs no MFA)", s == 200, (s, b))
    item = {}
    for _ in range(20):
        item = ddb.get_item(TableName=a.drafts, Key={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": did}}, ConsistentRead=True)["Item"]
        if item["status"]["S"] == "rejected":
            break
        time.sleep(2)
    ex = sfn.describe_execution(executionArn=item["execution_arn"]["S"])
    check("the workflow ran to the end: draft rejected, execution succeeded", item["status"]["S"] == "rejected" and ex["status"] == "SUCCEEDED",
          (item["status"]["S"], ex["status"]))

    prefix = f"audit/tenant=t_alpha/{time.strftime('%Y/%m/%d', time.gmtime())}/{did.replace('#', '_')}/"
    objs = s3.list_objects_v2(Bucket=a.audit_bucket, Prefix=prefix).get("Contents", [])
    events = {o["Key"].rsplit("/", 1)[-1].split("Z-", 1)[-1].rsplit("-", 1)[0] for o in objs}
    check("audit records written: drafted, awaiting_approval, rejected", {"drafted", "awaiting_approval", "rejected"} <= events, events)
    rec = json.loads(s3.get_object(Bucket=a.audit_bucket, Key=next(o["Key"] for o in objs if "-rejected-" in o["Key"]))["Body"].read())
    check("the record has prompt version, model, tools, judge, requester and approver", rec["prompt_version"].startswith("v") and rec["tools_used"]
          and rec["judge"]["agrees"] is True and rec["requested_by"] == "bpademo-alpha" and rec["approver"] == "bpademo-approver-alpha", rec)
    head = s3.head_object(Bucket=a.audit_bucket, Key=objs[0]["Key"])
    try:
        s3.delete_object(Bucket=a.audit_bucket, Key=objs[0]["Key"], VersionId=head["VersionId"])
        locked = False
    except s3.exceptions.ClientError as e:
        locked = e.response["Error"]["Code"] == "AccessDenied"
    check(f"audit records are locked: deleting one is refused (governance mode, until {head.get('ObjectLockRetainUntilDate', '')!s:.10})",
          head.get("ObjectLockMode") == "GOVERNANCE" and locked)

    kill(True)
    r = draft("bpademo-alpha", **{**args, "case_id": case + "-KS"})
    check("kill switch on: the draft tool refuses", "kill switch" in r.get("error", ""), r)
    time.sleep(20)   # the agent re-reads the switch every 15 s
    s, t, w = runtime_invoke(a.runtime_arn, "live", a.region, {"prompt": "hello"}, tok["bpademo-alpha"])
    check("kill switch on: the agent pauses", t.get("paused") is True, (s, t))
    kill(False)
    time.sleep(20)

    s, t, w = runtime_invoke(a.runtime_arn, "live", a.region, {"triage": {"seller_id": "S0016", "brand_id": "B_kestrel"},
                                                                "draft": True, "case_id": "CASE-DEMO-S0016"}, tok["bpademo-alpha"])
    tri, j, dr = t.get("triage") or {}, t.get("judge") or {}, t.get("draft") or {}
    print(f"  agent triage S0016: {tri.get('verdict')} ({tri.get('confidence')}), judge agrees {j.get('agrees')} ({j.get('confidence')}), "
          f"draft {dr.get('draft_id')} {dr.get('status')}, {w} s")
    check("the agent's triage becomes a draft waiting for a person (made by code, not the model)",
          dr.get("draft_id") == "CASE-DEMO-S0016#S0016" and "error" not in dr
          and not any(c["tool"] == "draft_notice" for c in t.get("tools", [])), (dr, t.get("errors")))
    print(f"\n  {sum(results)}/{len(results)} checks passed. Draft CASE-DEMO-S0016#S0016 waits for you to approve in the chat UI (stage 09).")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
