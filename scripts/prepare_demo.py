#!/usr/bin/env python3
"""
Get BPADemo ready for a live demo (run it the morning of the demo, from CloudShell). Changes nothing except
one new draft notice; everything else only reads.

1. The kill switch is off.
2. The approver account (default bpaapprover) still has authenticator-app MFA: read-only, nothing is reset.
3. The agent is warm: one short question, so the first live answer is not slowed by a cold start.
4. A fresh draft waits for the approver: the Alpha analyst test user (bpademo-alpha) triages S0016 for Kestrel
   with a new case ID (CASE-DEMO-<date>), so the approver can approve it. The approver cannot approve a draft
   they asked for themselves (separation of duties), which is why the analyst makes it.
5. The pricing question from the demo answers within the time the chat page waits (85 s).

Usage: python3 scripts/prepare_demo.py [--approver bpaapprover] [--seller S0016] [--brand B_kestrel] [--skip-pricing]
"""
import argparse
import datetime
import json
import os
import sys

import boto3

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
from test_tokens import access_token  # noqa: E402
from stage07_checks import invoke  # noqa: E402

REGION = os.environ.get("AWS_REGION", "eu-north-1")
ssm = boto3.client("ssm", region_name=REGION)
results = []


def param(name):
    try:
        return ssm.get_parameter(Name=f"{os.environ.get('BPADEMO_PARAM_ROOT', '/BPADemo')}/{name}")["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        return ""


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"  {'OK  ' if ok else 'FAIL'}  {name}{(': ' + str(detail)) if detail != '' else ''}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--approver", default="bpaapprover")
    ap.add_argument("--seller", default="S0016")
    ap.add_argument("--brand", default="B_kestrel")
    ap.add_argument("--case", default="CASE-DEMO-" + datetime.date.today().strftime("%Y%m%d"))
    ap.add_argument("--skip-pricing", action="store_true")
    a = ap.parse_args()
    pool, client, arn = param("identity/user_pool_id"), param("identity/client_id"), param("agent/runtime_arn")
    if not (pool and client and arn):
        sys.exit("STOPPED: stages 06-07 have not run (identity or runtime parameters missing)")

    print("== 1. Kill switch")
    table = os.environ.get("TABLE_SETTINGS", os.environ.get("BPADEMO_PREFIX", "BPADemo") + "-Settings")
    item = boto3.client("dynamodb", region_name=REGION).get_item(
        TableName=table, Key={"setting": {"S": "kill_switch"}}, ConsistentRead=True).get("Item", {})
    on = item.get("on", {}).get("BOOL", False)
    check("kill switch is off", not on, "" if not on else f"on: {item.get('reason', {}).get('S', '')}; run ./scripts/kill_switch.sh off")

    print("== 2. Approver account (read-only)")
    idp = boto3.client("cognito-idp", region_name=REGION)
    try:
        u = idp.admin_get_user(UserPoolId=pool, Username=a.approver)
        groups = [g["GroupName"] for g in idp.admin_list_groups_for_user(UserPoolId=pool, Username=a.approver)["Groups"]]
        check(f"{a.approver} is enabled and confirmed", u["Enabled"] and u["UserStatus"] == "CONFIRMED", u["UserStatus"])
        check(f"{a.approver} has authenticator-app MFA", "SOFTWARE_TOKEN_MFA" in (u.get("UserMFASettingList") or []),
              "" if "SOFTWARE_TOKEN_MFA" in (u.get("UserMFASettingList") or []) else "set it up on the site's Security tab")
        check(f"{a.approver} is an approver for Alpha", "BPADemo-Approvers" in groups and "BPADemo-Tenant-t_alpha" in groups, groups)
    except idp.exceptions.UserNotFoundException:
        check(f"{a.approver} exists", False, "run stage 09 with APPROVER_EMAIL")

    tok = access_token(pool, client, "bpademo-alpha", REGION)

    print("== 3. Warm up the agent")
    s, t, w = invoke(arn, "live", REGION, {"prompt": "In one sentence, what can you help me with?"}, tok)
    check("the agent answers", s == 200 and t.get("answer"), f"{w} s")

    print(f"== 4. A fresh draft for the approver: {a.seller} for {a.brand}, case {a.case}")
    s, t, w = invoke(arn, "live", REGION, {"triage": {"seller_id": a.seller, "brand_id": a.brand}, "draft": True,
                                           "case_id": a.case}, tok)
    tri, judge, d = t.get("triage") or {}, t.get("judge") or {}, t.get("draft") or {}
    check("triage verdict", tri.get("verdict") in ("counterfeit", "grey"),
          f"{tri.get('verdict')} (confidence {tri.get('confidence')}), judge agrees {judge.get('agrees')}, {w} s")
    check("draft saved, waiting for the approver", d.get("draft_id") and "error" not in d,
          f"{d.get('draft_id')}: {d.get('status')}{' (already existed)' if d.get('created') is False else ''}" if d.get("draft_id") else d)

    if not a.skip_pricing:
        print("== 5. The demo's pricing question, within the chat page's 85 s")
        q = "Which Kestrel listings were below MAP last week, and who sold them?"
        s, t, w = invoke(arn, "live", REGION, {"prompt": q}, tok)
        tools = [c["tool"] for c in t.get("tools", [])]
        check("answered in time with few tool calls", s == 200 and t.get("answer") and w < 85 and len(tools) <= 4,
              f"{w} s, tools {tools}, {t.get('input_tokens')} input tokens, model {t.get('model')}"
              + (f", budget reached: {t['budget_reached']}" if t.get("budget_reached") else ""))
        if t.get("answer"):
            print("      " + t["answer"][:400].replace("\n", " "))

    print(f"\n  {sum(results)}/{len(results)} ready.", "" if all(results) else "Fix the FAIL lines before the demo.")
    if d.get("draft_id"):
        print(f"  In the chat UI, sign in as {a.approver}, open Approvals and approve {d['draft_id']}.")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
