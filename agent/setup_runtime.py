#!/usr/bin/env python3
"""
Stage 07: create or update the BPADemo agent on AgentCore Runtime (direct code deployment from S3), then point
the "live" endpoint at the new version. Each update makes a new numbered version, so rolling back is one call:
point "live" at an older version (see docs/runbook.md).
  Inbound auth  CUSTOM_JWT: the BPADemo Cognito pool, BPADemo app client only
  Headers       Authorization is passed to the agent code, which forwards it to the gateway
Prints KEY=value lines for the stage script: RUNTIME_ID, RUNTIME_ARN, RUNTIME_VERSION, PREVIOUS_VERSION.
"""
import argparse, json, sys, time

import boto3


def wait(get, what, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        r = get()
        if r["status"] == "READY":
            return r
        if r["status"].endswith("FAILED"):
            sys.exit(f"{what} failed: {r['status']} {r.get('failureReason')}")
        time.sleep(10)
    sys.exit(f"{what} not ready after {timeout} s")


def main():
    ap = argparse.ArgumentParser()
    for a in ("name", "role-arn", "bucket", "key", "discovery-url", "client-id", "region", "env-json", "tags-json", "endpoint"):
        ap.add_argument("--" + a, required=True)
    ap.add_argument("--description", default="BPADemo brand-protection agent")
    ap.add_argument("--entrypoint", default="runtime_app.py")
    ap.add_argument("--protocol", default="HTTP", choices=["HTTP", "MCP"])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    c = boto3.client("bedrock-agentcore-control", region_name=a.region)
    cfg = dict(
        agentRuntimeArtifact={"codeConfiguration": {"code": {"s3": {"bucket": a.bucket, "prefix": a.key}},
                                                    "runtime": "PYTHON_3_13", "entryPoint": [a.entrypoint]}},
        roleArn=a.role_arn, networkConfiguration={"networkMode": "PUBLIC"}, description=a.description,
        authorizerConfiguration={"customJWTAuthorizer": {"discoveryUrl": a.discovery_url, "allowedClients": a.client_id.split(",")}},
        requestHeaderConfiguration={"requestHeaderAllowlist": ["Authorization"]},
        protocolConfiguration={"serverProtocol": a.protocol},
        lifecycleConfiguration={"idleRuntimeSessionTimeout": 900, "maxLifetime": 3600},
        environmentVariables=json.loads(a.env_json))
    rt = next((r for p in c.get_paginator("list_agent_runtimes").paginate() for r in p["agentRuntimes"]
               if r["agentRuntimeName"] == a.name), None)
    if a.dry_run:
        print(f"  [dry-run] {'update' if rt else 'create'} runtime {a.name}: Python 3.13 code from s3://{a.bucket}/{a.key}, "
              f"Cognito JWT (app client only), Authorization passed to the agent")
        if a.endpoint != "DEFAULT":
            print(f"  [dry-run] point endpoint '{a.endpoint}' at the new version (rollback: point it at an older one)")
        return
    if rt:
        rid = rt["agentRuntimeId"]
        r = c.update_agent_runtime(agentRuntimeId=rid, **cfg)
        print(f"  OK      runtime {rid} updated: version {r['agentRuntimeVersion']}", file=sys.stderr)
    else:
        r = c.create_agent_runtime(agentRuntimeName=a.name, tags=json.loads(a.tags_json), **cfg)
        rid = r["agentRuntimeId"]
        print(f"  OK      runtime {rid} created: version {r['agentRuntimeVersion']}", file=sys.stderr)
    version = r["agentRuntimeVersion"]
    g = wait(lambda: c.get_agent_runtime(agentRuntimeId=rid, agentRuntimeVersion=version), "runtime")
    if a.endpoint == "DEFAULT":   # follows the newest version by itself
        print(f"  OK      endpoint DEFAULT serves version {version}", file=sys.stderr)
        print(f"RUNTIME_ID={rid}\nRUNTIME_ARN={g['agentRuntimeArn']}\nRUNTIME_VERSION={version}\nPREVIOUS_VERSION=")
        return
    eps = {e["name"]: e for p in c.get_paginator("list_agent_runtime_endpoints").paginate(agentRuntimeId=rid)
           for e in p["runtimeEndpoints"]}
    previous = ""
    if a.endpoint in eps:
        previous = eps[a.endpoint].get("liveVersion") or ""
        c.update_agent_runtime_endpoint(agentRuntimeId=rid, endpointName=a.endpoint, agentRuntimeVersion=version,
                                        description=f"BPADemo live: version {version}")
        verb = "moved"
    else:
        c.create_agent_runtime_endpoint(agentRuntimeId=rid, name=a.endpoint, agentRuntimeVersion=version,
                                        description=f"BPADemo live: version {version}", tags=json.loads(a.tags_json))
        verb = "created"
    wait(lambda: c.get_agent_runtime_endpoint(agentRuntimeId=rid, endpointName=a.endpoint), "endpoint")
    print(f"  OK      endpoint '{a.endpoint}' {verb}: version {version}" + (f" (was {previous})" if previous else ""), file=sys.stderr)
    print(f"RUNTIME_ID={rid}")
    print(f"RUNTIME_ARN={g['agentRuntimeArn']}")
    print(f"RUNTIME_VERSION={version}")
    print(f"PREVIOUS_VERSION={previous}")


if __name__ == "__main__":
    main()
