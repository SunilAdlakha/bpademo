#!/usr/bin/env python3
"""Offline tests for the chat UI backend: moto for DynamoDB, a stand-in for the agent Runtime. No AWS calls."""
import io, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.update(AWS_DEFAULT_REGION="eu-north-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="y",
                  RUNTIME_ARN="arn:aws:bedrock-agentcore:eu-north-1:1:runtime/BPADemo_Agent-x", ALLOWED_ORIGIN="https://site.example")
from moto import mock_aws  # noqa: E402

results = []
check = lambda n, ok: results.append((n, bool(ok)))
with mock_aws():
    import boto3
    import backend as B
    d = boto3.client("dynamodb")
    d.create_table(TableName="BPADemo-Drafts", BillingMode="PAY_PER_REQUEST",
                   KeySchema=[{"AttributeName": "tenant_id", "KeyType": "HASH"}, {"AttributeName": "draft_id", "KeyType": "RANGE"}],
                   AttributeDefinitions=[{"AttributeName": "tenant_id", "AttributeType": "S"}, {"AttributeName": "draft_id", "AttributeType": "S"}])
    d.put_item(TableName="BPADemo-Drafts", Item={"tenant_id": {"S": "t_alpha"}, "draft_id": {"S": "CASE-DEMO-S0016#S0016"}, "status": {"S": "awaiting_approval"},
               "confidence": {"N": "0.8"}, "reasons": {"L": [{"S": "fake"}]}, "created_at": {"S": "2026-12-31"}, "execution_name": {"S": "internal"}})
    d.put_item(TableName="BPADemo-Drafts", Item={"tenant_id": {"S": "t_beta"}, "draft_id": {"S": "CASE-B#S0030"}, "status": {"S": "rejected"}})
    ev = lambda g: {"routeKey": "GET /drafts", "requestContext": {"authorizer": {"jwt": {"claims": {"username": "u", "cognito:groups": g}}}}}
    j = json.loads(B.handler(ev("[BPADemo-Approvers BPADemo-Tenant-t_alpha]"))["body"])
    check("Alpha's approver sees Alpha's drafts only", [x["draft_id"] for x in j["drafts"]] == ["CASE-DEMO-S0016#S0016"] and j["approver"])
    check("internal fields are not shown", "execution_name" not in j["drafts"][0] and j["drafts"][0]["confidence"] == 0.8)
    check("Beta sees Beta's drafts only", [x["draft_id"] for x in json.loads(B.handler(ev("[BPADemo-Tenant-t_beta]"))["body"])["drafts"]] == ["CASE-B#S0030"])
    check("no brand owner group: refused", B.handler(ev("[BPADemo-Approvers]"))["statusCode"] == 403)
    sent = {}

    class Resp(io.BytesIO):
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_open(req, timeout=0):
        sent.update(url=req.full_url, auth=req.headers.get("Authorization"), body=json.loads(req.data))
        return Resp(b'{"answer":"hi"}')
    B.urllib.request.urlopen = fake_open
    chat = lambda h, body: B.handler({"requestContext": {"http": {"method": "POST"}}, "headers": h, "body": json.dumps(body)})
    r = chat({"authorization": "Bearer a.b.c", "origin": "https://site.example"}, {"prompt": "hello", "extra": "x"})
    check("chat passes the user's own token to the agent", r["statusCode"] == 200 and sent["auth"] == "Bearer a.b.c")
    check("chat forwards only the allowed fields, to the live endpoint", sent["body"] == {"prompt": "hello"} and sent["url"].endswith("qualifier=live"))
    check("chat without a token: 401", chat({"origin": "https://site.example"}, {"prompt": "x"})["statusCode"] == 401)
    check("chat from another site: 403", chat({"authorization": "Bearer a", "origin": "https://evil.example"}, {"prompt": "x"})["statusCode"] == 403)
for n, ok in results:
    print(f"  {'PASS' if ok else 'FAIL'}  {n}")
print(f"  {sum(ok for _, ok in results)}/{len(results)} passed")
sys.exit(0 if all(ok for _, ok in results) else 1)
