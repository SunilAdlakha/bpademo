#!/usr/bin/env python3
"""
Offline test of stage 08: the real draft_notice tool, workflow steps and approver code, against moto (a local
stand-in for DynamoDB, S3 with Object Lock and Cognito) and a small interpreter that runs the real
approval/flow.asl.json. No AWS calls. Usage: python3 approval/test_offline.py --data ./data --parquet ./parquet
"""
import argparse, base64, contextlib, io, json, os, re, sys, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "tools")]
os.environ.update(AWS_DEFAULT_REGION="eu-north-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="y",
                  TABLE_DRAFTS="BPADemo-Drafts", TABLE_APPROVALS="BPADemo-Approvals", TABLE_SETTINGS="BPADemo-Settings",
                  AUDIT_BUCKET="bpademo-audit-test", STATE_MACHINE_ARN="arn:aws:states:eu-north-1:1:stateMachine:BPADemo-ApprovalFlow",
                  APPROVER_GROUP="BPADemo-Approvers", TENANT_GROUP_PREFIX="BPADemo-Tenant-")
from moto import mock_aws  # noqa: E402


# ---------- a small Amazon States Language interpreter for the states this flow uses ----------
def path_get(obj, path):
    if path == "$":
        return obj
    for part in path[2:].split("."):
        obj = obj[part]
    return obj


def path_set(obj, path, value):
    if path == "$":
        return value
    obj = json.loads(json.dumps(obj))
    cur, parts = obj, path[2:].split(".")
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = value
    return obj


def render(tmpl, data, ctx):
    if isinstance(tmpl, dict):
        out = {}
        for k, v in tmpl.items():
            if k.endswith(".$"):
                out[k[:-2]] = path_get(ctx, "$." + v[3:]) if v.startswith("$$.") else path_get(data, v)
            else:
                out[k] = render(v, data, ctx)
        return out
    return tmpl


class Flow:
    def __init__(self, definition, steps_fn):
        self.d, self.steps, self.waiting, self.done = definition, steps_fn, {}, {}

    def start(self, name, data):
        self.run(name, definition_state=self.d["StartAt"], data=data)

    def run(self, name, definition_state, data, resume=None):
        state = definition_state
        while True:
            s = self.d["States"][state]
            if s["Type"] == "Choice":
                nxt = s.get("Default")
                for c in s["Choices"]:
                    v = path_get(data, c["Variable"])
                    if ("BooleanEquals" in c and v == c["BooleanEquals"]) or ("StringEquals" in c and v == c["StringEquals"]):
                        nxt = c["Next"]; break
                state = nxt; continue
            if s["Type"] == "Fail":
                self.done[name] = ("FAILED", data); return
            ctx = {"Task": {"Token": f"token-{name}-{state}"}, "Execution": {"Input": data}}
            payload = render(s["Parameters"]["Payload"], data, ctx)
            try:
                if s["Resource"].endswith("waitForTaskToken"):
                    if resume is None:
                        with contextlib.redirect_stdout(io.StringIO()):
                            self.steps(payload)
                        self.waiting[ctx["Task"]["Token"]] = (name, state, data); return
                    result, resume = resume, None
                else:
                    with contextlib.redirect_stdout(io.StringIO()):
                        result = {"Payload": self.steps(payload)}
            except Exception as e:
                catch = next((c for c in s.get("Catch", []) if "States.ALL" in c["ErrorEquals"]), None)
                if not catch:
                    raise
                data = path_set(data, catch["ResultPath"], {"Error": type(e).__name__, "Cause": str(e)})
                state = catch["Next"]; continue
            if "ResultSelector" in s:
                result = render(s["ResultSelector"], result, ctx)
            if "ResultPath" in s:
                data = path_set(data, s["ResultPath"], result)
            elif "OutputPath" in s:
                data = path_get(result, s["OutputPath"])
            else:
                data = result
            if s.get("End"):
                self.done[name] = ("SUCCEEDED", data); return
            state = s["Next"]

    def send_task_success(self, taskToken, output):
        name, state, data = self.waiting.pop(taskToken)
        s = self.d["States"][state]
        self.run(name, state, data, resume=json.loads(output))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="./data"); ap.add_argument("--parquet", default="./parquet")
    a = ap.parse_args()
    results = []
    check = lambda n, ok: results.append((n, bool(ok)))
    with mock_aws():
        import boto3, duckdb
        ddb = boto3.client("dynamodb")
        ddb.create_table(TableName="BPADemo-Drafts", BillingMode="PAY_PER_REQUEST",
                         KeySchema=[{"AttributeName": "tenant_id", "KeyType": "HASH"}, {"AttributeName": "draft_id", "KeyType": "RANGE"}],
                         AttributeDefinitions=[{"AttributeName": "tenant_id", "AttributeType": "S"}, {"AttributeName": "draft_id", "AttributeType": "S"}])
        for t, k in (("BPADemo-Approvals", "draft_key"), ("BPADemo-Settings", "setting")):
            ddb.create_table(TableName=t, BillingMode="PAY_PER_REQUEST", KeySchema=[{"AttributeName": k, "KeyType": "HASH"}],
                             AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"}])
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket="bpademo-audit-test", CreateBucketConfiguration={"LocationConstraint": "eu-north-1"}, ObjectLockEnabledForBucket=True)
        s3.put_object_lock_configuration(Bucket="bpademo-audit-test", ObjectLockConfiguration={"ObjectLockEnabled": "Enabled",
                                         "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 30}}})
        idp = boto3.client("cognito-idp")
        pool = idp.create_user_pool(PoolName="p")["UserPool"]["Id"]
        os.environ["USER_POOL_ID"] = pool
        for u in ("bpademo-alpha", "bpademo-approver-alpha", "bpademo-approver-beta", "mfa-approver-alpha"):
            idp.admin_create_user(UserPoolId=pool, Username=u)
        import app, notices, steps, approve
        # tools on DuckDB (read side of draft_notice)
        con = duckdb.connect()
        for t in ["listing", "product"]:
            con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_json_auto('{a.data}/{t}/*/*.jsonl', hive_partitioning=true)")
        con.execute(f"CREATE VIEW seller AS SELECT * FROM read_json_auto('{a.data}/seller/*.jsonl')")

        def run_sql(sql, params):
            cur = con.execute(sql, params); cols = [d[0] for d in cur.description]
            return [{c: None if v is None else str(v) for c, v in zip(cols, r)} for r in cur.fetchall()]
        app.run_sql = run_sql
        flow = Flow(json.loads(open(os.path.join(HERE, "flow.asl.json")).read().replace("${STEPS_FN}", "BPADemo-ApprovalSteps")), steps.handler)

        class FakeSFN:
            def start_execution(self, stateMachineArn, name, input):
                flow.start(name, json.loads(input)); return {"executionArn": f"arn:exec:{name}"}
        real_client = app.client
        app.client = lambda n: FakeSFN() if n == "stepfunctions" else real_client(n)
        approve.sfn = flow
        approve.has_mfa = lambda u: u.startswith("mfa-")   # moto has no TOTP; real code reads UserMFASettingList

        def gw(user, tenant):
            return type("X", (), {"client_context": type("C", (), {"custom": {"bedrockAgentCoreGatewayId": "gw",
                   "bedrockAgentCorePropagatedHeaders": {"x-bpademo-tenant": tenant, "x-bpademo-user": user}}})()})()

        def draft(args, user="bpademo-alpha", tenant="t_alpha"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                r = notices.handler(args, gw(user, tenant))
            if "internal error" in r.get("error", ""):
                print(buf.getvalue()[-600:])
            return r

        def decide(user, groups, draft_id, decision):
            ev = {"requestContext": {"authorizer": {"jwt": {"claims": {"token_use": "access", "username": user, "cognito:groups": groups}}}},
                  "body": json.dumps({"draft_id": draft_id, "decision": decision, "comment": "test"})}
            with contextlib.redirect_stdout(io.StringIO()):
                r = approve.handler(ev)
            return r["statusCode"], json.loads(r["body"])
        A, B = ["BPADemo-Approvers", "BPADemo-Tenant-t_alpha"], ["BPADemo-Approvers", "BPADemo-Tenant-t_beta"]
        args = {"seller_id": "S0016", "brand_id": "B_kestrel", "verdict": "counterfeit", "confidence": 0.8,
                "reasons": ["L000143: reviews say fake"], "judge_agrees": True, "judge_confidence": 0.65,
                "prompt_version": "v2", "model": "eu.amazon.nova-pro-v1:0", "tools_used": ["seller_authorisation", "search_evidence"]}

        r = draft(args)
        d1 = r["rows"][0]
        check("draft saved from a fixed template and sent for approval", d1["created"] and d1["status"] == "awaiting_approval"
              and "test purchase" in d1["notice_text"] and "S0016" in d1["notice_text"])
        check("the workflow is waiting for a person", len(flow.waiting) == 1)
        r = draft(args)
        check("the same case and seller again: same draft, no second workflow", r["rows"][0]["draft_id"] == d1["draft_id"]
              and r["rows"][0]["created"] is False and len(flow.waiting) == 1)
        check("no draft for an authorised verdict", "error" in draft({**args, "verdict": "authorised"}))
        check("no draft about a seller with no listings for your brand", "error" in draft({**args, "brand_id": "B_lumen", "seller_id": "S0001"}))
        check("Beta cannot draft about Alpha's brand", "error" in draft(args, "bpademo-beta", "t_beta"))
        check("through the gateway, a forged _trusted is refused", "error" in draft({**args, "_trusted": {"tenant_id": "t_beta"}}))

        did = d1["draft_id"]
        check("Beta's approver cannot see Alpha's draft", decide("bpademo-approver-beta", B, did, "approve")[0] == 404)
        check("a non-approver cannot decide", decide("bpademo-alpha", ["BPADemo-Tenant-t_alpha"], did, "approve")[0] == 403)
        ddb.put_item(TableName="BPADemo-Drafts", Item={**ddb.get_item(TableName="BPADemo-Drafts", Key={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": did}})["Item"],
                     "requested_by": {"S": "mfa-approver-alpha"}})
        check("the person who asked cannot approve their own draft", decide("mfa-approver-alpha", A, did, "approve")[0] == 403)
        ddb.update_item(TableName="BPADemo-Drafts", Key={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": did}},
                        UpdateExpression="SET requested_by = :u", ExpressionAttributeValues={":u": {"S": "bpademo-alpha"}})
        s, b = decide("bpademo-approver-alpha", A, did, "approve")
        check("an approver without MFA cannot approve", s == 403 and "MFA" in b["error"])
        ddb.put_item(TableName="BPADemo-Settings", Item={"setting": {"S": "kill_switch"}, "on": {"BOOL": True}})
        check("kill switch on: approval refused", decide("mfa-approver-alpha", A, did, "approve")[0] == 423)
        check("kill switch on: no new drafts", "kill switch" in draft({**args, "seller_id": "S0011", "verdict": "grey"}).get("error", ""))
        ddb.put_item(TableName="BPADemo-Settings", Item={"setting": {"S": "kill_switch"}, "on": {"BOOL": False}})
        s, b = decide("mfa-approver-alpha", A, did, "approve")
        status = ddb.get_item(TableName="BPADemo-Drafts", Key={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": did}})["Item"]
        check("an approver with MFA approves: the workflow finishes", s == 200 and flow.done and list(flow.done.values())[0][0] == "SUCCEEDED"
              and status["status"]["S"] == "approved_ready_to_send" and status["approver"]["S"] == "mfa-approver-alpha")
        check("a second decision on the same draft is refused", decide("mfa-approver-alpha", A, did, "reject")[0] == 409)

        r = draft({**args, "seller_id": "S0011", "verdict": "grey", "case_id": "CASE-reject-test"})
        did2 = r["rows"][0]["draft_id"]
        check("a grey verdict drafts reseller outreach", r["rows"][0]["notice_type"] == "reseller_outreach_or_authorisation_review")
        s, b = decide("bpademo-approver-alpha", A, did2, "reject")
        check("an approver without MFA may reject (the safe direction)", s == 200 and b["decision"] == "reject")
        r = draft({**args, "seller_id": "S0012", "verdict": "grey", "case_id": "CASE-halt-test"}) if False else None
        # kill switch flipped while a draft waits, then approved -> halted
        r = draft({**args, "seller_id": "S0011", "verdict": "grey", "case_id": "CASE-halt-test"})
        did3 = r["rows"][0]["draft_id"]
        flow_items = len(flow.done)
        token = next(k for k, v in flow.waiting.items() if v[2]["draft_id"] == did3)
        ddb.put_item(TableName="BPADemo-Settings", Item={"setting": {"S": "kill_switch"}, "on": {"BOOL": True}})
        flow.send_task_success(token, json.dumps({"decision": "approve", "approver": "mfa-approver-alpha"}))
        ddb.put_item(TableName="BPADemo-Settings", Item={"setting": {"S": "kill_switch"}, "on": {"BOOL": False}})
        st = ddb.get_item(TableName="BPADemo-Drafts", Key={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": did3}})["Item"]["status"]["S"]
        check("kill switch turned on while waiting: an approval halts instead", st == "halted_by_kill_switch")

        keys = [o["Key"] for o in s3.list_objects_v2(Bucket="bpademo-audit-test")["Contents"]]
        events = sorted({re.search(r"Z-([a-z_]+)-", k).group(1) for k in keys})
        check("audit records for every step", {"drafted", "awaiting_approval", "approved", "rejected", "halted"} <= set(events))
        rec = json.loads(s3.get_object(Bucket="bpademo-audit-test", Key=next(k for k in keys if "-approved-" in k))["Body"].read())
        check("the audit record has prompt version, model, tools, judge, requester and approver",
              rec["prompt_version"] == "v2" and rec["model"] and rec["tools_used"] and rec["judge"]["agrees"] is True
              and rec["requested_by"] == "bpademo-alpha" and rec["approver"] == "mfa-approver-alpha")
        head = s3.head_object(Bucket="bpademo-audit-test", Key=keys[0])
        check("audit records are locked (governance mode)", head.get("ObjectLockMode") == "GOVERNANCE")
    for n, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {n}")
    print(f"  {sum(ok for _, ok in results)}/{len(results)} passed")
    sys.exit(0 if all(ok for _, ok in results) else 1)


if __name__ == "__main__":
    main()
