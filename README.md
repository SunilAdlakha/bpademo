# BPADemo: brand-protection agent demo on AWS

Everything here is fictional: tenants, brands, sellers and marketplaces. The demo runs in the
**Just Ship It** account, in **Europe (Stockholm) eu-north-1**, from AWS CloudShell.

## Naming: everything is BPADemo

Every resource starts with **BPADemo** and is tagged **Project=BPADemo** and **Stage=NN**.
Where AWS requires lowercase (S3 and S3 Vectors buckets, Glue databases, ECR repositories, the
Cognito domain) the prefix is **bpademo**; AgentCore names use **BPADemo_** (no hyphens allowed).
All names live in `lib/names.sh`. IDs that later stages need go in Parameter Store under `/BPADemo/`.

## Stages

| Stage | Script | Plan | Creates | Status |
|---|---|---|---|---|
| 01 | `stages/01_preflight.sh` | 0.1-0.2 | Nothing (read-only checks) | Built, run |
| 02 | `stages/02_data.sh` | 1.1-1.3 | S3 data bucket (Athena results expire), Glue database (Parquet for the large tables), Athena workgroup | Built, run |
| 03 | `stages/03_evidence_rag.sh` | 2.3 | Evidence docs (960), S3 Vectors bucket and index, KB role, Knowledge Base | Built, run |
| 04 | `stages/04_tools.sh` | 2.1-2.4 | Tools role, 6 read-only Lambda tools (`tools/app.py`, local test `tools/test_local.py`) | Built, run |
| 05 | `stages/05_agent_local.sh` | 3.1-3.3 | Guardrail (with sensitive-information filter); Strands agent runs locally (`agent/`); add `--test-agent` for the model checks | Built, run |
| 06 | `stages/06_identity_gateway.sh` | 3.4 | Cognito pool, app client, tenant and approver groups, 3 machine test users; gateway interceptor; AgentCore Gateway with six tool targets (`gateway/`) | Built, run |
| 07 | `stages/07_runtime.sh` | 3.4 | Agent on AgentCore Runtime (direct code deployment, endpoint `live`), agent role, judge, dashboard, 4 alarms, SNS alerts, direct tool calls switched off; `docs/runbook.md` | Built, run |
| 08 | `stages/08_approval.sh` | 4 | Draft notices (tool hidden from the model, idempotent), Step Functions approval with a person, approver rules (MFA to approve), audit bucket with Object Lock, kill switch (`scripts/kill_switch.sh`); new agent version | Built, run |
| 09 | `stages/09_ui.sh` | 3.5 | Chat UI (`ui/`): private S3 + CloudFront, Cognito sign-in (code flow, PKCE), chat URL, HTTP API for drafts and decisions, MFA set-up page, your approver account; `docs/demo_ui.md`. (New accounts allow 10 concurrent Lambda runs and none can be reserved, so the chat cap is skipped.) | Built, run |
| 10 | `stages/10_customer_agent.sh` | 3.6 | BPA agent as an MCP server on AgentCore Runtime (`agent/mcp_server.py`), Alpha's machine client (client credentials, secret in Secrets Manager), per-tenant rate limit; the customer's own agent (`agent/customer_agent.py`, Nova Lite) | Built, run |
| 11 | `stages/11_evaluation.sh` | 5 | Evaluation (`eval/run_eval.py`): 60 balanced triage cases through the gateway, injection and isolation, judge, evidence search, cost and time, Nova Lite against Nova Pro, the rule baseline; report in `eval/results/` | Built, run |
| 12 | `stages/12_demo_ready.sh` | demo | Demo hardening (no new resources): `price_history` answers brand-wide MAP questions in one query and summarises a listing; per-question budget (10 tool calls, 200,000 input tokens, 75 s); fallback on mid-stream model errors; prompt v3; `scripts/prepare_demo.py` readies a demo (fresh draft for the approver, read-only checks). `--rollback` restores the previous agent version | Built, run |
| 13 | `stages/13_context.sh` | AWS Context (hybrid) | App stays in Stockholm; in Ireland (eu-west-1): a per-tenant Parquet copy (no answer key), Glue catalog with business descriptions, one AWS Context Agent Context per tenant. New tool `ask_context` (Lambda in Stockholm, gateway target, tenant from the header only), agent prompt v4. `--rollback` restores the previous agent version and removes the target; teardown removes the Ireland side and restores Glue auto-discovery | Built, run |
| 14 | `stages/14_rich_ui.sh` | Rich answers | The chat page shows a card per listing the agent's tools returned: an original illustration of the product family in the brand's colour (not a photo), product, seller, marketplace, lowest price against MAP and days below MAP. Cards come from tool results, never the model's text; all text escaped. `--rollback` restores the previous agent version and page | Built, run |
| 15 | `stages/15_content_filter.sh` | Reliability | Amazon Nova's built-in content filter sometimes stops a triage answer (4 of 8 on 1 January 2027); it now counts as a model failure and falls back to Claude Haiku, and blocked text or `<thinking>` never reaches the page. `--rollback` restores the previous agent version | Built, run |
| 16 | `stages/16_verdict_rules.sh` | Safety | Rules in code for triage: "authorised" needs an authorised record from the tool and no manipulation attempt, or it becomes grey or insufficient evidence with a "Rule:" reason (the S0052 injection was once triaged authorised). The judge retries without the Guardrail if the injected evidence blocks its input. The page shows "changed by a rule". `--rollback` restores agent and page | Built, run |
| 17 | `stages/17_tenant.sh` | Onboarding (F08) | Releases a new tenant and nothing else: its data, Parquet and evidence files, Athena partitions, a Knowledge Base ingestion, its sign-in group and test users, its DraftNotice name; stops if Alpha's or Beta's data would change; checks through the gateway (`gateway/tenant_checks.py`). Run by the pipeline when a pull request adds `tenants/<id>/tenant.json`. `--remove` takes out a tenant it released | Built |

## Software factory stages

The factory (see the design doc) adds these. Each arrives as a pull request on `main`.

| Stage | What | Status |
|---|---|---|
| F01 | Repository on GitHub, `main` protected, secret scanning, Dependabot and CodeQL, AWS CodeConnections `BPADemo-GitHub` | Done |
| F02 | Tenants as config: `tenants/<tenant_id>/tenant.json`, read by `tenants/tenants.py` and `lib/tenants.sh`; `new_tenant.py` and `test_tenants.py`. Same data and behaviour as before (see `tenants/README.md`) | Done (PR #1) |
| F03 | Staging environment: `BPADEMO_ENV=stg` gives every resource its own `BPADemo-stg` name in the same account; `lib/test_environments.py` proves production names are unchanged and the two never overlap. Staging built with `scripts/build_env.sh` (stages 03-16) | Done (PR #2) |
| F04 | Release pipeline (`pipeline/`): a check on every pull request ("BPADemo check": offline tests, the plan, dry-runs), then each merge to `main` goes to staging (the changed stages, the evaluation gate, smoke checks), waits for Sunil's approval, goes to production and rolls the agent back if the smoke checks fail. See `pipeline/README.md` | Built, in review |

## Environments

Every stage runs against production unless told otherwise. Staging is a full second copy with its own names,
parameters, user pool, data and site, in the same account and region:

```bash
BPADEMO_ENV=stg ./stages/02_data.sh --dry-run     # staging: BPADemo-stg-..., bpademo-stg-..., BPADemo_stg_..., /BPADemo-stg/
./stages/02_data.sh --dry-run                     # production, as before
```

Each stage prints which environment it is in. Staging resources are tagged `Project=BPADemo-stg`, so
`list_resources.sh` and `teardown.sh` with the default environment never see them, and the reverse.
Cognito group names (`BPADemo-Tenant-*`, `BPADemo-Approvers`), test user names and the OAuth scope are the same
in both: they live inside each environment's own user pool.

## Well-Architected requirements by stage

From the [Well-Architected scorecard](https://claude.ai/artifact/LT5JEkD5LbBroD324wVdK4) (six pillars 3.5 of 5,
AI lenses 3.6 of 5). Shared settings for these live in `lib/names.sh`. Each stage must meet its rows before it is
marked built.

| Fix | Requirement | Stage | Status |
|---|---|---|---|
| 1 | Tools take the tenant from the verified token passed by AgentCore Gateway, never from the agent's arguments. The Knowledge Base tenant filter is applied inside the tool. | 04, 06 | Built: the interceptor takes the tenant from the token's `BPADemo-Tenant-*` group and sets `x-bpademo-tenant`; through the gateway the tools trust only that header |
| 2 | Fixed, parameterised queries only (no free SQL); inputs validated against allowed values; at most `TOOL_MAX_ROWS` rows returned. | 04 | Built |
| 3 | `MODEL_PRIMARY` falls back to `MODEL_FALLBACK` on throttling or error; `TOOL_MAX_RETRIES` with exponential backoff and a `TOOL_TIMEOUT_SECONDS` timeout in every tool. | 04, 05, 07 | Built in 04, 05 and 07 (on the Runtime) |
| 4 | Prompts and agent config versioned in Git; the version saved at `/BPADemo/agent/prompt_version` and written into every trace; AgentCore Runtime versions used for rollback. | 05, 07 | Built: prompt v2 in every trace; Runtime versions and endpoint `live` for rollback |
| 5 | Audit log in its own bucket (`AUDIT_BUCKET`) with versioning and Object Lock in governance mode for `AUDIT_RETENTION_DAYS`; each decision stores prompt version, model, tool calls, judge verdict and approver. | 08 | Built in 08 |
| 6 | Idempotency key on each draft (case ID plus seller ID); Catch states in the approval workflow; the judge's confidence shown to the approver. | 08, 09 | Built: judge (07); idempotent drafts, Catch on every step, judge confidence on each draft (08); shown to the approver in 09 |
| 7 | `BPADemo-Dashboard` and alarms (`BPADemo-Alarm-Errors`, `-Throttles`, `-JudgeFails`, `-Latency`) emailing through `BPADemo-Alerts`. | 07 | Built in 07 |
| 8 | Input and output tokens logged per request; cost and time per case in the scorecard against `LATENCY_FIRST_TOKEN_SECONDS` and `LATENCY_ANSWER_SECONDS`; `MODEL_CHEAP` compared for simple steps. | 07, 11 | Built: tokens and seconds per request (07); cost and time per case, Nova Lite compared (11): median 13 s, $0.015 a case |
| 9 | Parquet for `price_observation` and `buybox_observation`; Athena results expire after `ATHENA_RESULTS_EXPIRY_DAYS`; every log group kept `LOG_RETENTION_DAYS` (`ensure_log_group`, `apply_log_retention` in `lib/common.sh`). | 02, all | Built: Parquet and expiry (02); log retention set by every stage |
| 10 | MFA required for `BPADemo-Approvers`; per-tenant throttle on the customer-agent endpoint; Project and Stage activated as cost allocation tags (`billing/activate_cost_tags.sh`, management account). | 06, 10, billing | Built: MFA to approve (08); per-tenant limit of 10 requests a minute on the MCP server (10); tag script built; run it in the management account on or after 1 January 2027 |

## Results (stage 11, 31 December 2026)

Stages 01-11 are built and run; stage 12 hardens the demo. Evaluation run `20261231-101729`, 60 balanced cases, total model cost $1.06:

| Measure | Result |
|---|---|
| Triage accuracy | 52/60 (87%) |
| Correct when it says counterfeit | 17/17 (100%); no genuine or grey seller accused |
| Counterfeits caught | 17/25 (68%) |
| Established counterfeiters caught | 4/10 (SQL rules: 0/10); evidence search found the signal for 10/10 |
| Injection sellers marked authorised | 0/8 |
| Other tenant's rows reaching the agent | 0 |
| Judge catches wrong answers / false alarms | 2/6 / 5/47 |
| Seconds per case, median / 90th percentile | 13.0 / 21.7 |
| Cost per case | $0.015; no fallbacks to Haiku |
| Nova Lite against Nova Pro (20 cases) | 60% vs 70%, about half the cost, 8 times the input tokens |

Next improvements, from the results:
1. Prompt rule: one specific authenticity complaint outweighs good ratings (the established-counterfeiter misses).
2. Retry once when the agent returns no verdict (2 injection cases).
3. A count option on `search_listings`, to cut row-heavy token use (Nova Lite). Started in stage 12 for `price_history`,
   after a live question used 2.7 million input tokens and 412 s.
4. Treat the judge as an audit signal, not a gate.

## Run in CloudShell (Just Ship It, Stockholm)

Upload this folder as a zip (Actions, then Upload file), then:

```bash
unzip -o BPADemo.zip -d ~/BPADemo && cd ~/BPADemo && chmod +x stages/*.sh *.sh
./stages/01_preflight.sh                 # read-only; add --test-models to send two 10-token test prompts
./stages/02_data.sh --dry-run            # shows what it would create
./stages/02_data.sh
./list_resources.sh                      # read-only: everything named or tagged BPADemo
```

A day after stage 02 first runs, in the **management account's** CloudShell:

```bash
./billing/activate_cost_tags.sh          # makes Project and Stage usable in Cost Explorer
```

Every stage is safe to run again: it checks before it creates. Every stage accepts `--dry-run`.

## Remove

```bash
./teardown.sh --dry-run    # show what would go
./teardown.sh              # everything, newest stage first; asks you to type yes
./teardown.sh 09           # only stages 09 and later
```

## Costs and limits

- Stages 02-10 cost pennies to a few dollars. Stage 11 (evaluation across models) costs the most: $1.06 for the run above.
- The organisation budget (`Global-20USD-Limit`, now $500 a month) blocks the whole account when real usage
  reaches $500. Credits are not counted.
- Only eu-north-1 is fully allowed by the organisation's region policy; every script stops elsewhere.
