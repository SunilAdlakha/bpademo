#!/usr/bin/env python3
"""
Stage 06: create or update the BPADemo AgentCore Gateway and its six Lambda tool targets (boto3, because the
gateway's interceptor and header settings are newer than some AWS CLI builds).
  Gateway  MCP, inbound auth CUSTOM_JWT (the BPADemo Cognito pool, BPADemo app client only),
           REQUEST interceptor (headers passed so it can read the token)
  Targets  one per tool Lambda; tool schema from gateway/tool_schemas.json; the gateway's own role calls the
           Lambda; only the x-bpademo-tenant header is forwarded
Prints the gateway id and URL as two lines (KEY=value) for the stage script.
Usage: python3 gateway/setup_gateway.py --name N --role-arn A --interceptor-arn A --discovery-url U --client-id C
          --fn-prefix P --account N --region R --header H --tags-json '{...}' [--dry-run]
"""
import argparse, json, os, sys, time

import boto3

HERE = os.path.dirname(os.path.abspath(__file__))


def wait(get, ready=("READY",), failed=("FAILED", "CREATE_UNSUCCESSFUL", "UPDATE_UNSUCCESSFUL"), what="", timeout=300):
    end = time.time() + timeout
    while time.time() < end:
        r = get()
        if r["status"] in ready:
            return r
        if r["status"] in failed:
            sys.exit(f"{what} failed: {r['status']} {r.get('statusReasons')}")
        time.sleep(5)
    sys.exit(f"{what} not ready after {timeout} s (status {r['status']})")


def main():
    ap = argparse.ArgumentParser()
    for a in ("name", "role-arn", "interceptor-arn", "discovery-url", "client-id", "fn-prefix", "account", "region", "header", "tags-json"):
        ap.add_argument("--" + a, required=True)
    ap.add_argument("--user-header", default="", help="also forwarded to these targets (who asked)")
    ap.add_argument("--user-header-targets", default="DraftNotice")
    ap.add_argument("--gateway-only", action="store_true", help="update the gateway settings only, no targets")
    ap.add_argument("--only", default="", help="comma-separated target names to create or update (default: all in the schema file)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    c = boto3.client("bedrock-agentcore-control", region_name=a.region)
    if "interceptorConfigurations" not in c.meta.service_model.operation_model("CreateGateway").input_shape.members:
        sys.exit("this boto3 is too old for gateway interceptors: run  pip3 install -U boto3")
    schemas = json.load(open(os.path.join(HERE, "tool_schemas.json")))
    if a.only:
        schemas = {k: v for k, v in schemas.items() if k in a.only.split(",")}
    user_targets = set(a.user_header_targets.split(",")) if a.user_header else set()
    cfg = dict(
        roleArn=a.role_arn, protocolType="MCP",
        description="BPADemo: the agent's six read-only tools; tenant from the token (interceptor)",
        authorizerType="CUSTOM_JWT",
        authorizerConfiguration={"customJWTAuthorizer": {"discoveryUrl": a.discovery_url, "allowedClients": a.client_id.split(",")}},
        interceptorConfigurations=[{"interceptor": {"lambda": {"arn": a.interceptor_arn}}, "interceptionPoints": ["REQUEST"],
                                    "inputConfiguration": {"passRequestHeaders": True}}])
    gw = next((g for p in c.get_paginator("list_gateways").paginate() for g in p["items"] if g["name"] == a.name), None)
    if a.dry_run:
        print(f"  [dry-run] {'update' if gw else 'create'} gateway {a.name}: MCP, Cognito JWT (app client only), REQUEST interceptor")
        for fn, s in schemas.items():
            hs = a.header + (f" and {a.user_header}" if fn in user_targets else "")
            print(f"  [dry-run] target {fn} -> Lambda {a.fn_prefix}{fn}, tool {s['name']}, forwards {hs}")
        return
    if gw:
        gid = gw["gatewayId"]
        c.update_gateway(gatewayIdentifier=gid, name=a.name, **cfg)
        print(f"  OK      gateway {gid} updated", file=sys.stderr)
    else:
        gid = c.create_gateway(name=a.name, tags=json.loads(a.tags_json), **cfg)["gatewayId"]
        print(f"  OK      gateway {gid} created", file=sys.stderr)
    g = wait(lambda: c.get_gateway(gatewayIdentifier=gid), what="gateway")
    if a.gateway_only:
        schemas = {}
    targets = {t["name"]: t["targetId"] for p in c.get_paginator("list_gateway_targets").paginate(gatewayIdentifier=gid) for t in p["items"]}
    lam = boto3.client("lambda", region_name=a.region)
    for fn, s in schemas.items():
        # On a fresh environment some tools do not exist yet (DraftNotice comes in stage 08, AskContext in
        # stage 13). Those stages add their own target, so skip the tool here instead of failing. A tool
        # named with --only is never skipped.
        if not a.only and fn not in targets:
            try:
                lam.get_function(FunctionName=f"{a.fn_prefix}{fn}")
            except lam.exceptions.ResourceNotFoundException:
                print(f"  SKIP    target {fn}: Lambda {a.fn_prefix}{fn} does not exist yet (a later stage adds it)", file=sys.stderr)
                continue
        tcfg = dict(
            description=f"BPADemo tool {s['name']}",
            targetConfiguration={"mcp": {"lambda": {"lambdaArn": f"arn:aws:lambda:{a.region}:{a.account}:function:{a.fn_prefix}{fn}",
                                                    "toolSchema": {"inlinePayload": [s]}}}},
            credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}],
            metadataConfiguration={"allowedRequestHeaders": [a.header] + ([a.user_header] if fn in user_targets else [])})
        if fn in targets:
            c.update_gateway_target(gatewayIdentifier=gid, targetId=targets[fn], name=fn, **tcfg)
            tid, verb = targets[fn], "updated"
        else:
            tid, verb = c.create_gateway_target(gatewayIdentifier=gid, name=fn, **tcfg)["targetId"], "created"
        wait(lambda: c.get_gateway_target(gatewayIdentifier=gid, targetId=tid), what=f"target {fn}")
        print(f"  OK      target {fn} {verb} (tool {fn}___{s['name']})", file=sys.stderr)
    print(f"GATEWAY_ID={gid}")
    print(f"GATEWAY_URL={g['gatewayUrl']}")
    print(f"GATEWAY_ARN={g['gatewayArn']}")


if __name__ == "__main__":
    main()
