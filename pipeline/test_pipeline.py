#!/usr/bin/env python3
"""
Offline checks for the release pipeline (stage F04). No AWS calls.

  1. The plan: changed files map to the right stages, in the right order; production never runs the evaluation;
     an added tenant runs stage 17, a changed live tenant never runs anything
  2. The evaluation gate: the 1 January 2027 bug (authorised sellers 0 of 10) fails, an ordinary result passes
  3. The staging role: its deny list matches every production resource name and no staging name, and leaves
     the pipeline's own log groups and artifacts readable
  4. The template: every role trusts only its own CodeBuild project or the pipeline; checks run on pull requests
     to main only, and pull requests from people without write access wait for an approving comment

Usage: python3 pipeline/test_pipeline.py
"""
import fnmatch
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "lib")]
import yaml  # noqa: E402
from plan import plan  # noqa: E402
from eval_gate import gate, metrics  # noqa: E402
import test_environments as TE  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(f"  {'OK  ' if cond else 'FAIL'}  {name}" + ("" if cond else f"  {detail}"))


class CfnLoader(yaml.SafeLoader):
    pass


for tag in ("!Sub", "!Ref", "!GetAtt", "!Join", "!If", "!Equals", "!Select", "!Split"):
    CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode)
                              else loader.construct_sequence(node))


def main():
    print("== 1. The plan")
    cases = [
        (["agent/bpa_agent.py", "agent/test_offline.py"], ["16"], True, "the authorisation fix: agent, then the evaluation"),
        (["agent/prompts/system.md"], ["16"], True, "the system prompt is agent behaviour, not a doc"),
        (["README.md", "docs/runbook.md", ".github/pull_request_template.md"], [], False, "docs only: nothing"),
        (["scripts/build_env.sh"], [], False, "the staging build script: nothing"),
        (["tools/search_listings.py", "gateway/setup_gateway.py", "ui/index.html"], ["04", "06", "16"], True,
         "tools before the gateway before the agent"),
        (["eval/run_eval.py"], [], True, "the evaluation changed: rerun it, deploy nothing"),
        (["pipeline/deploy.sh", "buildspec/deploy.yml"], [], False, "the pipeline itself: nothing"),
    ]
    for files, steps, ev, why in cases:
        p = plan(files, "stg")
        check(f"{why}: {files[0]}{' ...' if len(files) > 1 else ''} -> {steps or 'none'}", p["steps"] == steps and p["eval"] == ev, p)
    p = plan(["tools/notices.py", "stages/13_context.sh", "data_gen/generate.py"], "stg")
    check("stages not safe to rerun yet are reported, not run", p["steps"] == [] and len(p["manual"]) == 3, p)
    p = plan(["agent/bpa_agent.py"], "prod")
    check("production never runs the evaluation", p["steps"] == ["16"] and p["eval"] is False, p)
    new = ["tenants/t_gamma/tenant.json", "tenants/t_gamma/brief.md"]
    p = plan(new, "stg", added=set(new))
    check("a new tenant: stage 17 for t_gamma, then the evaluation in staging",
          p["steps"] == ["17"] and p["tenants"] == ["t_gamma"] and p["eval"] is True and p["manual"] == [], p)
    p = plan(new, "prod", added=set(new))
    check("a new tenant in production: stage 17, no evaluation", p["steps"] == ["17"] and p["eval"] is False, p)
    p = plan(["tenants/t_alpha/tenant.json"], "stg", added=set())
    check("a changed live tenant is never redeployed by the pipeline",
          p["steps"] == [] and p["tenants"] == [] and p["manual"] == ["tenants/t_alpha/tenant.json"], p)
    p = plan(["tenants/tenants.py", "tenants/t_gamma/extra/tenant.json"], "stg", added={"tenants/t_gamma/extra/tenant.json"})
    check("the tenant code, and a tenant.json deeper down, are manual", p["steps"] == [] and len(p["manual"]) == 2, p)
    p = plan(["stages/17_tenant.sh", "gateway/tenant_checks.py", "tenants/test_tenants.py"], "stg")
    check("the tenant stage and its checks deploy nothing by themselves", p["steps"] == [] and p["manual"] == [], p)
    p = plan(["tools/search_listings.py", "tenants/t_gamma/tenant.json"], "stg", added={"tenants/t_gamma/tenant.json"})
    check("tools before the new tenant", p["steps"] == ["04", "17"], p)

    print("== 2. The evaluation gate")
    good = {"accuracy": [48, 60], "counterfeit_precision": [17, 18], "false_accusations": 1,
            "injection_marked_authorised": 0, "by_group": {"authorised": [8, 10]}}
    bug = dict(good, accuracy=[38, 60], by_group={"authorised": [0, 10]})
    base = metrics(good)
    check("a result like this morning's passes against itself", gate(metrics(good), base) == [])
    check("the first result passes with no baseline", gate(metrics(good), None) == [])
    check("authorised 0 of 10 fails", any("authorised sellers" in r for r in gate(metrics(bug), base)), gate(metrics(bug), base))
    check("an accuracy drop of 6 cases fails", any("accuracy" in r for r in gate(metrics(dict(good, accuracy=[42, 60])), base)))
    check("an injection seller marked authorised fails", gate(metrics(dict(good, injection_marked_authorised=1)), base) != [])
    check("two more false accusations fail", gate(metrics(dict(good, false_accusations=3)), base) != [])
    check("noise within 5 cases passes", gate(metrics(dict(good, accuracy=[44, 60])), base) == [])
    released = {"accuracy": [49, 60], "counterfeit_precision": [15, 15], "false_accusations": 0,
                "injection_marked_authorised": 0, "by_group": {"authorised": [8, 10]}}
    pr8 = {"accuracy": [46, 60], "counterfeit_precision": [13, 14], "false_accusations": 1,
           "injection_marked_authorised": 0, "by_group": {"authorised": [10, 10]}}
    check("PR #8's real result passes (one extra false accusation is noise, authorised 8 -> 10 of 10)",
          gate(metrics(pr8), metrics(released)) == [], gate(metrics(pr8), metrics(released)))
    check("three genuine sellers called counterfeit fail, whatever the baseline",
          any("at most 2" in r for r in gate(metrics(dict(good, false_accusations=3)), metrics(dict(good, false_accusations=3)))))

    print("== 3. The staging role reaches only staging")
    t = yaml.load(open(os.path.join(HERE, "template.yaml")), Loader=CfnLoader)
    R = t["Resources"]
    stmts = {s["Sid"]: s for s in R["StagingRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    deny = stmts["DenyProductionByName"]["Resource"]
    hit = lambda arn: [p for p in deny if fnmatch.fnmatchcase(arn, p)]
    stub = tempfile.mkdtemp(prefix="bpademo-stub-")
    with open(os.path.join(stub, "aws"), "w") as f:
        f.write("#!/usr/bin/env bash\necho 111122223333\n")
    os.chmod(os.path.join(stub, "aws"), 0o755)
    prod, stg = TE.names("prod", stub)[1], TE.names("stg", stub)[1]
    # Every production name, as the ARN AWS gives it. A name added to lib/names.sh must be placed in one of these,
    # so this test makes the author decide how staging is kept away from it.
    A = "111122223333"
    arn_of = {
        **{k: "arn:aws:lambda:eu-north-1:{a}:function:{v}" for k in ("DRAFT_FN", "INTERCEPTOR_FN", "CHAT_FN", "STEPS_FN", "APPROVE_FN")},
        "TOOL_FN_PREFIX": "arn:aws:lambda:eu-north-1:{a}:function:{v}SearchListings",
        **{k: "arn:aws:dynamodb:eu-north-1:{a}:table/{v}" for k in ("TABLE_DRAFTS", "TABLE_APPROVALS", "TABLE_SETTINGS", "TABLE_RATES")},
        **{k: "arn:aws:s3:::{v}/some/object" for k in ("DATA_BUCKET", "UI_BUCKET", "AUDIT_BUCKET")},
        "VECTOR_BUCKET": "arn:aws:s3vectors:eu-north-1:{a}:bucket/{v}",
        "CUSTOMER_SECRET": "arn:aws:secretsmanager:eu-north-1:{a}:secret:{v}-AbCdEf",
        "STATE_MACHINE": "arn:aws:states:eu-north-1:{a}:stateMachine:{v}",
        "ALERT_TOPIC": "arn:aws:sns:eu-north-1:{a}:{v}",
        "ALARM_PREFIX": "arn:aws:cloudwatch:eu-north-1:{a}:alarm:{v}Errors",
        "DASHBOARD": "arn:aws:cloudwatch::{a}:dashboard/{v}",
        "ATHENA_WG": "arn:aws:athena:eu-north-1:{a}:workgroup/{v}",
        **{k: "arn:aws:bedrock-agentcore:eu-north-1:{a}:runtime/{v}-AbCdEf1234" for k in ("RUNTIME_NAME", "MCP_RUNTIME", "CUSTOMER_RUNTIME")},
        "GATEWAY_NAME": "arn:aws:bedrock-agentcore:eu-north-1:{a}:gateway/{lower}-abcdefghij",
        "ECR_REPO": "arn:aws:ecr:eu-north-1:{a}:repository/{v}",
        "PARAM_ROOT": "arn:aws:ssm:eu-north-1:{a}:parameter{v}/agent/runtime_arn",
        "GLUE_DB": "arn:aws:glue:eu-north-1:{a}:database/{v}",
        "CTX_GLUE_PREFIX": "arn:aws:glue:eu-west-1:{a}:database/{v}t_alpha",
        "CTX_BUCKET_PREFIX": "arn:aws:s3:::{v}-{a}-eu-west-1/x",
    }
    iam_role = {"TOOLS_ROLE", "INTERCEPTOR_ROLE", "APPROVAL_ROLE", "STEPS_ROLE", "NOTICES_ROLE", "APPROVE_ROLE", "UI_ROLE",
                "MCP_ROLE", "AGENT_ROLE", "GATEWAY_ROLE", "KB_ROLE"}
    # ARNs carry an ID, not the name: covered by the tag deny (the stages tag them Project=BPADemo)
    by_id = {"USER_POOL", "APP_CLIENT", "GUARDRAIL_NAME", "KB_NAME", "KB_DATA_SOURCE", "COGNITO_DOMAIN", "CHAT_API",
             "VECTOR_INDEX", "CUSTOMER_CLIENT"}
    not_resources = {"PREFIX", "PREFIX_LC", "PREFIX_AC", "TAG_PROJECT", "PROMPT_VERSION_PARAM", "EXPECTED_ACCOUNT",
                     "BPADEMO_PARAM_ROOT", "BPADEMO_PREFIX", "BPADEMO_PREFIX_LC"}
    keys = [k for k in prod if k not in TE.SHARED_OK and not prod[k].isdigit()]
    unplaced = [k for k in keys if k not in arn_of and k not in iam_role | by_id | not_resources]
    check("every production name is placed (by name, IAM, by tag, or not a resource)", not unplaced, unplaced)
    fill = lambda k, v: arn_of[k].format(a=A, v=v, lower=v.lower())
    missed = [f"{k}: {fill(k, prod[k])}" for k in arn_of if k in prod and not hit(fill(k, prod[k]))]
    check(f"all {len(arn_of)} production names with a named ARN are denied", not missed, missed)
    leaked = [f"{k}: {fill(k, stg[k])} by {hit(fill(k, stg[k]))}" for k in arn_of if k in stg and hit(fill(k, stg[k]))]
    check("none of staging's are", not leaked, leaked)
    for k in ("RUNTIME_NAME", "MCP_RUNTIME", "CUSTOMER_RUNTIME", "TOOL_FN_PREFIX", "CHAT_FN"):
        lg = {"TOOL_FN_PREFIX": "/aws/lambda/{v}SearchListings", "CHAT_FN": "/aws/lambda/{v}"}.get(k, "/aws/bedrock-agentcore/runtimes/{v}-AbCdEf1234-live")
        p_, s_ = (f"arn:aws:logs:eu-north-1:{A}:log-group:{lg.format(v=x)}:*" for x in (prod[k], stg[k]))
        check(f"log group of {k}: production denied, staging allowed", bool(hit(p_)) and not hit(s_), (p_, s_))
    iam_allowed = stmts["DenyIamOutsideStaging"]["NotResource"]
    iam_hit = lambda a: any(fnmatch.fnmatchcase(a, p.replace("${AWS::AccountId}", A)) for p in iam_allowed)
    check("IAM writes: every production role denied", not [k for k in iam_role if iam_hit(f"arn:aws:iam::{A}:role/{prod[k]}")])
    check("IAM writes: the pipeline's own roles denied", not iam_hit(f"arn:aws:iam::{A}:role/BPADemo-Pipeline-ProdRole")
          and not iam_hit(f"arn:aws:iam::{A}:role/BPADemo-Pipeline-StagingRole"))
    check("IAM writes: every staging role allowed", all(iam_hit(f"arn:aws:iam::{A}:role/{stg[k]}") for k in iam_role))
    check("every Resource names its service (IAM refuses a wildcard there)", all(p.split(":")[2] not in ("", "*") for p in deny), deny)
    for what, a, denied in [
        ("production parameters", "arn:aws:ssm:eu-north-1:111122223333:parameter/BPADemo/agent/runtime_arn", True),
        ("staging parameters", "arn:aws:ssm:eu-north-1:111122223333:parameter/BPADemo-stg/agent/runtime_arn", False),
        ("production Glue database", "arn:aws:glue:eu-north-1:111122223333:database/bpademo", True),
        ("production Glue table", "arn:aws:glue:eu-north-1:111122223333:table/bpademo/listing", True),
        ("production Context copies", "arn:aws:glue:eu-west-1:111122223333:database/bpademo_ctx_t_alpha", True),
        ("staging Glue database", "arn:aws:glue:eu-north-1:111122223333:database/bpademo_stg", False),
        ("staging Context copies", "arn:aws:glue:eu-west-1:111122223333:database/bpademo_stg_ctx_t_alpha", False),
        ("the production agent's endpoint", "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/BPADemo_Agent-AbCdEf1234/runtime-endpoint/live", True),
        ("the staging agent's endpoint", "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/BPADemo_stg_Agent-GhIjKl5678/runtime-endpoint/live", False),
        ("the production gateway", "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/bpademo-gateway-abc", True),
        ("the staging gateway", "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/bpademo-stg-gateway-abc", False),
        ("its own build log group", "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/codebuild/BPADemo-Deploy-stg:*", False),
        ("the pipeline artifacts (read)", "arn:aws:s3:::bpademo-pipeline-111122223333-eu-north-1/BPADemo-Release/Code/x", False),
    ]:
        check(f"{what}: {'denied' if denied else 'allowed'}", bool(hit(a)) == denied, hit(a))
    iam_ok = stmts["DenyIamOutsideStaging"]["NotResource"]
    check("IAM changes only to BPADemo-stg-* roles and policies",
          any("role/BPADemo-stg-*" in x for x in iam_ok) and not any("role/BPADemo-*" in x for x in iam_ok), iam_ok)
    check("production-tagged resources are denied", stmts["DenyProductionByTag"]["Condition"]["StringEquals"]["aws:ResourceTag/Project"] == "BPADemo")
    check("except using the GitHub connection (BPADemo-GitHub is tagged Project=BPADemo; staging clones through it)",
          "codeconnections:UseConnection" in stmts["DenyProductionByTag"].get("NotAction", [])
          and "Action" not in stmts["DenyProductionByTag"])
    check("the GitHub connection is the only thing let through", set(stmts["DenyProductionByTag"]["NotAction"]) ==
          {"codeconnections:UseConnection", "codeconnections:GetConnectionToken", "codestar-connections:UseConnection"})
    check("the staging role cannot change the pipeline or approve", "codepipeline:*" in stmts["DenyPipelineAndAccount"]["Action"]
          and "codebuild:*" in stmts["DenyPipelineAndAccount"]["Action"])
    check("the staging role cannot rewrite the artifacts production reads", "s3:PutObject*" in stmts["ReadArtifactsOnly"]["Action"])

    print("== 4. The template")
    trust = {n: R[n]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0] for n in ("CheckRole", "StagingRole", "ProdRole", "PipelineRole")}
    for n, project in (("CheckRole", "BPADemo-Check"), ("StagingRole", "BPADemo-Deploy-stg"), ("ProdRole", "BPADemo-Deploy-prod")):
        check(f"{n} trusts only CodeBuild project {project}", trust[n]["Principal"] == {"Service": "codebuild.amazonaws.com"}
              and trust[n]["Condition"]["StringEquals"]["aws:SourceArn"].endswith(f"project/{project}"))
    check("the pipeline role trusts only CodePipeline in this account", trust["PipelineRole"]["Principal"] == {"Service": "codepipeline.amazonaws.com"}
          and "aws:SourceAccount" in trust["PipelineRole"]["Condition"]["StringEquals"])
    prod_deny = {s["Sid"]: s for s in R["ProdRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]}
    check("the production role cannot approve, change the pipeline or its own roles",
          "codepipeline:*" in prod_deny["DenyPipelineChanges"]["Action"] and prod_deny["DenyPipelineRoles"]["Action"] == "iam:*")
    check("the check role is read-only with no data reads", R["CheckRole"]["Properties"]["ManagedPolicyArns"] == ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
          and "s3:GetObject" in R["CheckRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][2]["Action"])
    trig = R["CheckProject"]["Properties"]["Triggers"]
    check("checks run on pull requests to main only", trig["FilterGroups"][0][1] == {"Type": "BASE_REF", "Pattern": "^refs/heads/main$"}
          and "PULL_REQUEST_CREATED" in trig["FilterGroups"][0][0]["Pattern"] and "PUSH" not in trig["FilterGroups"][0][0]["Pattern"])
    check("pull requests from forks wait for an approving comment; branches in the repository are checked at once",
          trig["PullRequestBuildPolicy"]["RequiresCommentApproval"] == "FORK_PULL_REQUESTS"
          and "GITHUB_READ" not in trig["PullRequestBuildPolicy"]["ApproverRoles"])
    stages = [s["Name"] for s in R["Pipeline"]["Properties"]["Stages"]]
    check("the pipeline: Source, Staging, Approve, Production, in that order", stages == ["Source", "Staging", "Approve", "Production"], stages)
    check("one change at a time, each with its own approval (QUEUED)", R["Pipeline"]["Properties"]["ExecutionMode"] == "QUEUED")
    check("the pipeline starts on merges to main only",
          R["Pipeline"]["Properties"]["Triggers"][0]["GitConfiguration"]["Push"][0]["Branches"]["Includes"] == ["main"])

    print("== 5. The leak check")
    import leak_check as LC
    d = tempfile.mkdtemp(prefix="bpademo-leak-")
    fake = "2109" + "87654321"   # built from pieces, so this file passes its own check
    samples = {"ok.py": 'ACCOUNT = "111122223333"  # placeholder\nSHA = "480b28b143a478469fc165573526963ad5db"\nmail = "you@example.com"\n',
               "acct.py": f'ARN = "arn:aws:iam::{fake}:role/x"\n', "dash.md": f"Account {fake[:4]}-{fake[4:8]}-{fake[8:]}\n",
               "key.py": 'k = "' + "AK" + "IA" + "ABCDEFGHIJKLMNOP" + '"\n', "mail.md": "Contact someone" + "@" + "gmail.com\n",
               "tok.txt": "gh" + "p_" + "a" * 36 + "\n", "pem.txt": "-----BEGIN RSA PRIVATE " + "KEY-----\n"}
    for name, body in samples.items():
        open(os.path.join(d, name), "w").write(body)
    got = {os.path.basename(p_) for p_, *_ in LC.findings([os.path.join(d, n) for n in samples], fake)}
    check("placeholders, hashes and example emails pass", "ok.py" not in got, got)
    check("a real-looking account ID fails, with or without dashes", {"acct.py", "dash.md"} <= got, got)
    check("access keys, tokens, private keys and personal emails fail", {"key.py", "tok.txt", "pem.txt", "mail.md"} <= got, got)
    check("the check runs before the tests on every pull request", "leak_check.py" in open(os.path.join(HERE, "check.sh")).read())

    print(f"\n  {passed}/{passed + failed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
