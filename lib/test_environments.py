#!/usr/bin/env python3
"""
Offline checks for the two environments in lib/names.sh (stage F03). No AWS calls: a stub stands in for the
AWS CLI, with the placeholder account 111122223333.

  1. Production: every name is exactly as it was before staging existed (lib/names_prod_snapshot.txt).
  2. Staging: no resource name is shared with production; only settings, header names and names that live
     inside each environment's own Cognito pool (groups, test users, the OAuth scope) may be equal.
  3. Staging names fit AWS's length and character rules.
  4. Wildcards in IAM policies never reach the other environment.
  5. An unknown environment stops the stage.

Usage: python3 lib/test_environments.py
"""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
# Equal in both environments on purpose.
SHARED_OK = {
    "ACCOUNT", "EXPECTED_ACCOUNT", "EXPECTED_REGION", "REGION", "AWS_REGION", "AWS_DEFAULT_REGION",
    "APPROVER_GROUP", "TENANT_GROUP_PREFIX", "RESOURCE_SERVER", "TENANT_HEADER", "USER_HEADER",
    "TEST_USERS", "APPROVER_TEST_USERS", "TENANT_IDS", "TENANT_USERS", "CUSTOMER_TENANT", "KILL_SWITCH_KEY",
    "PROMPT_VERSION_PARAM", "MODEL_PRIMARY", "MODEL_FALLBACK", "MODEL_JUDGE", "MODEL_CHEAP", "EMBED_MODEL",
    "TOOL_TIMEOUT_SECONDS", "TOOL_MAX_RETRIES", "TOOL_MAX_ROWS", "LATENCY_FIRST_TOKEN_SECONDS",
    "LATENCY_ANSWER_SECONDS", "LOG_RETENTION_DAYS", "ATHENA_RESULTS_EXPIRY_DAYS", "AUDIT_RETENTION_DAYS",
    "RATE_LIMIT_PER_MINUTE",
}
RULES = {  # name: (max length, allowed pattern), with the account filled in
    "DATA_BUCKET": (63, r"^[a-z0-9.-]+$"), "AUDIT_BUCKET": (63, r"^[a-z0-9.-]+$"), "UI_BUCKET": (63, r"^[a-z0-9.-]+$"),
    "VECTOR_BUCKET": (63, r"^[a-z0-9-]+$"), "COGNITO_DOMAIN": (63, r"^[a-z0-9-]+$"), "ECR_REPO": (256, r"^[a-z0-9._/-]+$"),
    "GLUE_DB": (255, r"^[a-z0-9_]+$"), "RUNTIME_NAME": (48, r"^[a-zA-Z][a-zA-Z0-9_]*$"),
    "MCP_RUNTIME": (48, r"^[a-zA-Z][a-zA-Z0-9_]*$"), "CUSTOMER_RUNTIME": (48, r"^[a-zA-Z][a-zA-Z0-9_]*$"),
    "GATEWAY_NAME": (100, r"^([0-9a-zA-Z][-]?)+$"), "KB_NAME": (100, r"^[0-9a-zA-Z_-]+$"),
    "GUARDRAIL_NAME": (50, r"^[0-9a-zA-Z_-]+$"),
}
ROLES_AND_FUNCTIONS = ("TOOLS_ROLE", "INTERCEPTOR_ROLE", "APPROVAL_ROLE", "STEPS_ROLE", "NOTICES_ROLE", "APPROVE_ROLE",
                       "UI_ROLE", "MCP_ROLE", "AGENT_ROLE", "GATEWAY_ROLE", "KB_ROLE", "INTERCEPTOR_FN", "CHAT_FN",
                       "STEPS_FN", "APPROVE_FN", "DRAFT_FN")
DUMP = r'''
cd "$1"
before=$(compgen -v | sort)
source lib/names.sh
for v in $(comm -13 <(echo "$before") <(compgen -v | sort)); do
  case "$v" in before|_*|BASH_*|PIPESTATUS|FUNCNAME|v|PATH|OLDPWD|PWD|BPADEMO_ENV) continue;; esac
  printf '%s=%s\n' "$v" "${!v}"
done
'''
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(f"  {'OK  ' if cond else 'FAIL'}  {name}" + ("" if cond else f"  {detail}"))


def base_tenants():
    """A copy of tenants/ with only Alpha and Beta: the names the snapshot pins, whatever tenants are onboarded (F08)."""
    d = os.path.join(tempfile.gettempdir(), f"bpademo-base-tenants-{os.getpid()}")
    if not os.path.isdir(d):
        import shutil
        for t in ("t_alpha", "t_beta"):
            shutil.copytree(os.path.join(REPO, "tenants", t), os.path.join(d, t))
    return d


def names(env, stub):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BPADEMO_", "AWS_"))}
    e.update(PATH=f"{stub}:{os.environ['PATH']}", BPADEMO_ACCOUNT="", BPADEMO_TENANTS_DIR=base_tenants())
    if env is not None:
        e["BPADEMO_ENV"] = env
    r = subprocess.run(["bash", "-c", DUMP, "dump", REPO], capture_output=True, text=True, env=e)
    out = {}
    for line in r.stdout.splitlines():
        if "=" in line and re.match(r"^[A-Za-z_]\w*=", line):
            k, v = line.split("=", 1)
            out[k] = v
    return r.returncode, out, r.stderr


def main():
    stub = tempfile.mkdtemp(prefix="bpademo-stub-")
    with open(os.path.join(stub, "aws"), "w") as f:
        f.write("#!/usr/bin/env bash\necho 111122223333\n")
    os.chmod(os.path.join(stub, "aws"), 0o755)

    print("== 1. Production names unchanged")
    snapshot = dict(l.rstrip("\n").split("=", 1) for l in open(os.path.join(HERE, "names_prod_snapshot.txt"))
                    if re.match(r"^[A-Za-z_]\w*=", l))
    for env in (None, "prod"):
        rc, prod, err = names(env, stub)
        # EXPECTED_ACCOUNT is the account from config/local.env, not a name: it differs on every machine.
        changed = {k: (snapshot[k], prod.get(k)) for k in snapshot if k != "EXPECTED_ACCOUNT" and prod.get(k) != snapshot[k]}
        check(f"BPADEMO_ENV={env or '(unset)'}: all {len(snapshot)} production names as before", rc == 0 and not changed,
              err or changed)

    print("== 2. Staging shares no resource name with production")
    rc, stg, err = names("stg", stub)
    check("BPADEMO_ENV=stg loads", rc == 0, err)
    same = sorted(k for k in snapshot if stg.get(k) == snapshot[k] and k not in SHARED_OK)
    check("no resource name is the same in both", not same, same)
    check("staging names start with BPADemo-stg / bpademo-stg / BPADemo_stg / bpademo_stg",
          all(re.match(r"^(/?BPADemo[-_]stg|bpademo[-_]stg)", stg[k]) for k in snapshot
              if k not in SHARED_OK and stg.get(k) and not k.startswith(("CUSTOMER_", "ALERT"))),
          [k for k in snapshot if k not in SHARED_OK and stg.get(k) and not re.match(r"^(/?BPADemo[-_]stg|bpademo[-_]stg)", stg[k])])
    check("tags: Project=BPADemo-stg, so listing and teardown never mix environments", stg.get("TAG_PROJECT") == "BPADemo-stg")
    check("parameters under /BPADemo-stg/", stg.get("PARAM_ROOT") == "/BPADemo-stg")

    print("== 3. Staging names fit AWS's rules")
    for k, (mx, rx) in RULES.items():
        v = stg[k].replace("111122223333", "123456789012")   # a different placeholder of the same length
        check(f"{k} {v}", len(v) <= mx and re.match(rx, v), f"{len(v)} characters")
    check("role and function names are 64 characters or fewer", all(len(stg[k]) <= 64 for k in ROLES_AND_FUNCTIONS))

    print("== 4. IAM wildcards stay in their environment")
    for k in ("TOOL_FN_PREFIX", "CTX_GLUE_PREFIX", "ALARM_PREFIX"):
        p_, s_ = prod_names()[k], stg[k]
        check(f"{k}: {p_}* does not match {s_}..., and {s_}* does not match {p_}...",
              not s_.startswith(p_) and not p_.startswith(s_))

    print("== 5. A wrong environment stops")
    rc, _, err = names("production", stub)
    check("BPADEMO_ENV=production is refused", rc != 0 and "must be prod or stg" in err, err)

    print(f"\n  {passed}/{passed + failed} passed")
    return 1 if failed else 0


_PROD = {}


def prod_names():
    if not _PROD:
        stub = os.path.join(tempfile.gettempdir(), "bpademo-stub-prod")
        os.makedirs(stub, exist_ok=True)
        with open(os.path.join(stub, "aws"), "w") as f:
            f.write("#!/usr/bin/env bash\necho 111122223333\n")
        os.chmod(os.path.join(stub, "aws"), 0o755)
        _PROD.update(names("prod", stub)[1])
    return _PROD


if __name__ == "__main__":
    sys.exit(main())
