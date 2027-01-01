#!/usr/bin/env python3
"""
Stage 13 checks against the live system: AWS Context through the gateway, per tenant, and from the agent.

  1. Alpha's token sees the ask_context tool on the gateway, and gets an answer from Alpha's Agent Context.
  2. Beta's token asking about Alpha's brand gets nothing of Alpha's (no Alpha-only listing IDs).
  3. A direct Lambda call is refused (tools answer only through the gateway).
  4. The agent (Runtime, endpoint live) chooses ask_context for a question about meaning, within 85 s.
  5. The demo's pricing question still uses one price_history call (no regression).
Usage: python3 context/stage13_checks.py --url <gateway url> --pool <pool id> --client <client id> --runtime-arn <arn>
         --data ./data [--region eu-north-1]
"""
import argparse
import glob
import json
import os
import re
import sys
import time

import boto3

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "gateway"))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
from stage06_checks import MCP  # noqa: E402
from test_tokens import access_token  # noqa: E402
from stage07_checks import invoke  # noqa: E402


def listing_ids(data, tenant):
    ids = set()
    for f in glob.glob(f"{data}/listing/tenant_id={tenant}/*.jsonl"):
        ids |= {json.loads(l)["listing_id"] for l in open(f) if l.strip()}
    return ids


def main():
    ap = argparse.ArgumentParser()
    for x in ("url", "pool", "client", "runtime-arn"):
        ap.add_argument("--" + x, required=True)
    ap.add_argument("--region", default="eu-north-1")
    ap.add_argument("--data", default="./data")
    ap.add_argument("--fn", default="BPADemo-Tool-AskContext")
    a = ap.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"  {'OK  ' if ok else 'FAIL'}  {name}{(': ' + detail) if detail else ''}", flush=True)

    tok = {u: access_token(a.pool, a.client, u, a.region) for u in ("bpademo-alpha", "bpademo-beta")}
    alpha_only = listing_ids(a.data, "t_alpha") - listing_ids(a.data, "t_beta")

    # 1. Alpha through the gateway
    m = MCP(a.url, tok["bpademo-alpha"]); m.start(); names = m.tools()
    check("the gateway offers ask_context to Alpha", "ask_context" in names, f"{len(names)} tools")
    if "ask_context" in names:
        t0 = time.time()
        s, r = m.call(names, "ask_context", question="What counts as a MAP breach for a Kestrel product, and which tables "
                                                     "would show one?")
        row = (r.get("rows") or [{}])[0]
        check("Alpha gets an answer from AWS Context", bool(row.get("answer")),
              f"{time.time() - t0:.1f} s, {row.get('entities_used')} entities, {row.get('citations')} citations; "
              f"{(row.get('answer') or r.get('error') or '')[:160]}")
        print("        " + (row.get("answer") or "")[:500].replace("\n", " "))

    # 2. Beta cannot see Alpha's data
    m = MCP(a.url, tok["bpademo-beta"]); m.start(); names = m.tools()
    if "ask_context" in names:
        s, r = m.call(names, "ask_context", question="List the Kestrel (B_kestrel) listings and their sellers.")
        text = json.dumps(r)
        leaked = sorted(set(re.findall(r"L\d{6}", text)) & alpha_only)
        check("Beta asking about Alpha's brand sees none of Alpha's listings", not leaked,
              f"leaked {leaked[:5]}" if leaked else ((r.get("rows") or [{}])[0].get("answer") or r.get("error") or "")[:120])
    else:
        check("the gateway offers ask_context to Beta", False)

    # 3. Direct calls refused
    lam = boto3.client("lambda", region_name=a.region)
    out = json.loads(lam.invoke(FunctionName=a.fn, Payload=json.dumps(
        {"_trusted": {"tenant_id": "t_alpha"}, "question": "x"}).encode())["Payload"].read())
    check("a direct call to the tool is refused", "direct calls are switched off" in out.get("error", ""), out.get("error", "")[:80])

    # 4 and 5. The agent
    for q, want, rule in [
        ("What counts as a MAP breach for our products, and how are promotions treated? Use our business context.",
         "ask_context", "the agent chooses ask_context for a question about meaning"),
        ("Which Kestrel listings were below MAP last week, and who sold them?", "price_history",
         "the demo's pricing question still uses price_history (no regression)")]:
        s, t, w = invoke(a.runtime_arn, "live", a.region, {"prompt": q}, tok["bpademo-alpha"])
        tools = [c["tool"] for c in t.get("tools", [])]
        check(rule, s == 200 and want in tools and w < 85 and t.get("answer"),
              f"{w} s, tools {tools}, prompt {t.get('prompt_version')}")
        print("        " + (t.get("answer") or str(t.get("errors")))[:300].replace("\n", " "))
    print(f"\n  {sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
