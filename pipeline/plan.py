#!/usr/bin/env python3
"""
Stage F04: which deploy steps a change needs. Lists the files changed between two commits and maps each one to
the stage script that deploys it. The first rule that matches a file wins.

  step "16"  the agent and the chat page (stages/16_verdict_rules.sh: offline tests, a new agent version on the
             endpoint 'live', the page, its checks; it can roll back to the previous version)
  step "04"  the six read-only tool Lambdas (stages/04_tools.sh)
  step "06"  sign-in and the gateway (stages/06_identity_gateway.sh)
  step "17"  a new tenant: an added tenants/<tenant_id>/tenant.json (stages/17_tenant.sh, with TENANTS set to the
             new tenant IDs). A changed or deleted tenant.json is "manual": the pipeline never changes a tenant
             that is already live (F08).
  eval       the 60-case evaluation (stage 11) in staging, and the gate against the last result
  none       nothing to deploy: docs, tests, the pipeline itself
  manual     a stage that is not safe to rerun automatically yet; the pipeline reports it and carries on,
             because a changed stage script changes nothing until someone runs it

Usage: python3 pipeline/plan.py BASE HEAD [--env stg|prod]
Prints JSON: {"base", "head", "steps": ["04", "16"], "eval": true, "tenants": [new tenant IDs], "manual": [files],
              "none": [files], "files": {file: step}}
"""
import argparse
import fnmatch
import json
import subprocess
import sys

RULES = [
    ("agent/prompts/*", "16"),               # the system prompt is a .md file but it is agent behaviour
    # nothing to deploy (fnmatch's * also matches "/": "*.md" is every Markdown file)
    ("*.md", None), ("docs/*", None), (".github/*", None), ("buildspec/*", None), ("pipeline/*", None),
    ("CODEOWNERS", None), (".gitignore", None), ("LICENSE", None), ("config/*.example", None),
    ("*/test_*.py", None), ("lib/names_prod_snapshot.txt", None), ("agent/stage07_checks.py", None),
    ("scripts/build_env.sh", None), ("scripts/build_video.py", None), ("billing/*", None),
    ("stages/17_tenant.sh", None), ("gateway/tenant_checks.py", None),   # they run when a tenant is added (F08)
    # the agent and the chat page
    ("agent/*", "16"), ("ui/index.html", "16"), ("stages/07_runtime.sh", "16"), ("stages/16_verdict_rules.sh", "16"),
    # tools and the gateway
    ("tools/notices.py", "manual"),          # the DraftNotice Lambda belongs to stage 08
    ("tools/*", "04"), ("stages/04_tools.sh", "04"),
    ("gateway/*", "06"), ("stages/06_identity_gateway.sh", "06"),
    # the evaluation itself
    ("eval/*", "eval"), ("stages/11_evaluation.sh", "eval"),
]
DEPLOYS = ("04", "06", "16", "17")    # in this order: tools before the gateway, the gateway before the agent
EVAL_AFTER = set(DEPLOYS)             # any of these changes behaviour, so staging runs the evaluation
NEW_TENANT = "tenants/*/tenant.json"  # added: step "17"; changed or deleted: "manual"


def tenant_of(path):
    """t_gamma for tenants/t_gamma/tenant.json, else None."""
    parts = path.split("/")
    return parts[1] if len(parts) == 3 and fnmatch.fnmatch(path, NEW_TENANT) else None


def step_for(path, added=()):
    if tenant_of(path):
        return "17" if path in added else "manual"
    for pattern, step in RULES:
        if fnmatch.fnmatch(path, pattern):
            return step
    return "manual"


def plan(files, env="stg", added=()):
    mapped = {f: step_for(f, added) for f in files}
    steps = [s for s in DEPLOYS if s in mapped.values()]
    run_eval = env == "stg" and (bool(EVAL_AFTER & set(steps)) or "eval" in mapped.values())
    tenants = sorted(tenant_of(f) for f, s in mapped.items() if s == "17")
    return {"steps": steps, "eval": run_eval, "tenants": tenants,
            "manual": sorted(f for f, s in mapped.items() if s == "manual"),
            "none": sorted(f for f, s in mapped.items() if s is None), "files": mapped}


def changed_files(base, head):
    """Files whose content changed (a change of mode only, such as chmod +x, deploys nothing), and the added ones."""
    out = subprocess.run(["git", "diff", "--raw", "--no-renames", "--no-abbrev", f"{base}...{head}"],
                         capture_output=True, text=True, check=True)
    files, added = [], set()
    for line in out.stdout.splitlines():
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) >= 5 and parts[2] == parts[3]:
            continue
        if path:
            files.append(path)
            if len(parts) >= 5 and parts[4] == "A":
                added.add(path)
    return files, added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("head")
    ap.add_argument("--env", default="stg", choices=["stg", "prod"])
    a = ap.parse_args()
    files, added = changed_files(a.base, a.head)
    p = plan(files, a.env, added)
    print(json.dumps({"base": a.base, "head": a.head, **p}, indent=1))


if __name__ == "__main__":
    sys.exit(main())
