# BPADemo runbook

What to do when something goes wrong with the brand-protection agent demo. Account Just Ship It,
region eu-north-1. Every resource is named or tagged `BPADemo`; `./list_resources.sh` lists them.
Run the commands below in CloudShell, from `~/BPADemo`.

## Where things are

| What | Where |
|---|---|
| Agent | AgentCore Runtime `BPADemo_Agent`, endpoint `live` (id in `/BPADemo/agent/runtime_id`) |
| Agent logs | CloudWatch log group `/aws/bedrock-agentcore/runtimes/<runtime id>-live` (one JSON trace line per request) |
| Tools | AgentCore Gateway `BPADemo-Gateway` (MCP) -> Lambdas `BPADemo-Tool-*` |
| Who sees what | Interceptor `BPADemo-GatewayInterceptor`: tenant from the token's `BPADemo-Tenant-*` group |
| Dashboard | CloudWatch dashboard `BPADemo-Dashboard` |
| Alarms | `BPADemo-Alarm-Errors`, `-Throttles`, `-JudgeFails`, `-Latency`, emailed through SNS topic `BPADemo-Alerts` |
| Settings | Parameter Store under `/BPADemo/` |
| Cost guard | Budget `Global-20USD-Limit` ($500 a month) in the management account; at 100% it blocks the account |

## Alarms

| Alarm | Means | First steps |
|---|---|---|
| Errors | A request failed with no answer | Read the trace line in the agent log (`aws logs tail /aws/bedrock-agentcore/runtimes/<id>-live --since 30m`). Look at `errors`. If a recent deploy caused it, roll back (below). |
| Throttles | Nova Pro failed or was throttled, so Claude Haiku answered | Usually passes. If it persists, check the Bedrock quotas (`./stages/01_preflight.sh`) and the AWS Health dashboard. |
| JudgeFails | The judge disagreed with two or more triage verdicts in an hour | Open the traces with `"judge"` and `"agrees": false`. Compare with the evidence. A prompt change may be needed: edit `agent/prompts/system.md`, raise `PROMPT_VERSION`, redeploy, re-run stage 11. |
| Latency | The slowest 10% of answers took over 20 s for 15 minutes | Check the tool Lambdas' duration on the dashboard (Athena is the usual cause), then the model. Cold starts after idle time are expected. |

## Roll back the agent

Every deploy (`./stages/07_runtime.sh`) creates a new Runtime version and moves the `live` endpoint to it. The
version it replaced is saved in `/BPADemo/agent/previous_version`.

```bash
RID=$(aws ssm get-parameter --name /BPADemo/agent/runtime_id --query Parameter.Value --output text)
PREV=$(aws ssm get-parameter --name /BPADemo/agent/previous_version --query Parameter.Value --output text)
aws bedrock-agentcore-control update-agent-runtime-endpoint --agent-runtime-id "$RID" --endpoint-name live --agent-runtime-version "$PREV"
aws bedrock-agentcore-control list-agent-runtime-versions --agent-runtime-id "$RID" --query 'agentRuntimes[].agentRuntimeVersion'
```

## Stop the agent quickly: the kill switch

```bash
./scripts/kill_switch.sh on "reason"     # within 15 s: the agent answers nothing, no drafts, no approvals
./scripts/kill_switch.sh status
./scripts/kill_switch.sh off
```

A draft that is waiting when the switch goes on halts instead of being approved. To stop one person only, disable
them or remove them from their `BPADemo-Tenant-*` group (the interceptor then refuses every tool call for them):

```bash
POOL=$(aws ssm get-parameter --name /BPADemo/identity/user_pool_id --query Parameter.Value --output text)
aws cognito-idp admin-disable-user --user-pool-id "$POOL" --username <user>
```

## Approvals

- Drafts: table `BPADemo-Drafts`; each one starts a `BPADemo-ApprovalFlow` execution that waits up to 7 days.
- To approve, an approver must be in `BPADemo-Approvers` and the draft's brand owner group, must not have asked
  for the draft, and must have MFA (an authenticator app) set up. Anyone in those groups can reject.
- Audit records: `s3://bpademo-audit-<account>-eu-north-1/audit/tenant=<tenant>/<date>/<draft>/`, locked for 30 days
  (governance mode: only an administrator with the bypass permission can delete them, as `./teardown.sh` does).
- A stuck draft: find its execution in Step Functions, read the history, and stop it if needed; the draft keeps its status.

## Tools

- Through the gateway only. Direct Lambda calls are refused (`ALLOW_DIRECT_CALLS=0`, set by stage 07).
- To debug a tool directly for a few minutes: `ALLOW_DIRECT_CALLS=1 ./stages/04_tools.sh`, then switch it back
  off with `ALLOW_DIRECT_CALLS=0 ./stages/04_tools.sh`.
- Gateway checks without the model: `python3 gateway/stage06_checks.py --url ... --pool ... --client ... --region eu-north-1`
  (values in `/BPADemo/gateway/url` and `/BPADemo/identity/*`).

## Guardrail

Change the filters in `stages/05_agent_local.sh`, re-run it (it publishes a new numbered version and re-checks it),
then re-run `./stages/07_runtime.sh` so the agent uses the new version.

## Remove everything

`./teardown.sh` (asks for "yes", newest stage first, then lists anything left).
