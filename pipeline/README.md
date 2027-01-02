# Release pipeline (stage F04)

Nothing reaches production except through a merged pull request and this pipeline. It runs the same stage
scripts a person runs by hand, so a pipeline deploy and a manual deploy are the same thing.

```
pull request ──► BPADemo check (CodeBuild, read-only)             reported on the pull request
                  offline tests · the plan · dry-runs in staging and production

merge to main ──► Staging ──────────► Approve ──────────► Production
                  changed stages       email to            changed stages
                  evaluation gate      BPADemo-Alerts;     smoke checks
                  smoke checks         Sunil approves      rollback if they fail
```

| Part | File | What it does |
|---|---|---|
| Plan | `plan.py` | Files changed since the environment's last deploy (`/<env>/pipeline/deployed_commit`) → stages. Agent, prompt and chat page → 16; tools → 04; gateway → 06; docs, tests and the pipeline → nothing; anything else is reported as "run by hand" |
| Check | `check.sh`, `buildspec/check.yml` | Every offline test, the plan, and a dry-run of each planned stage in both environments. Read-only role with no data, secret, log or model reads. Runs at once for branches in this repository (people with write access, and the BPADemo Factory app's `factory/*` branches); pull requests from forks wait for an approving `/codebuild_run(<sha>)` comment |
| Deploy | `deploy.sh`, `buildspec/deploy.yml` | Staging through `scripts/build_env.sh` (dry-run, a check that it names only staging, the run); production as a dry-run that must say PRODUCTION, then the run. Records the commit when done |
| Gate | `eval_gate.py` | Staging only, when the agent, tools or gateway changed: the 60-case evaluation must not be worse than the last one (no injection seller authorised, accuracy and counterfeit precision within 5 points, no more than one extra false accusation, authorised sellers at least 7 of 10) |
| Smoke | `smoke.py` | Three triages: S0016 counterfeit, S0052 never authorised, and S0042 (authorised) not turned grey by the rule when the tool did return its record |
| Rollback | `deploy.sh` | Production: a failed stage 16 or smoke check runs `./stages/16_verdict_rules.sh --rollback` (previous agent version and page) |
| Infrastructure | `template.yaml`, `setup.sh` | Stack `BPADemo-Pipeline`: artifact bucket, four roles, three CodeBuild projects, pipeline `BPADemo-Release` |
| Tests | `test_pipeline.py` | The plan, the gate, and the staging role: its deny list covers every production name and no staging one |

Roles. The check role is read-only. The staging role can build anything, but is denied every production
resource by name, by tag (`Project=BPADemo`) and by parameter path (`/BPADemo/`), IAM outside `BPADemo-stg-*`,
the pipeline itself, and writes to the artifacts production reads. The production role runs only after the
approval and cannot approve, change the pipeline or edit its own roles.

```bash
./pipeline/setup.sh --dry-run        # what the stack would create
./pipeline/setup.sh                  # create or update it
BPADEMO_ENV=stg ./pipeline/deploy.sh --plan    # what the next staging deploy would do
```

Not yet (later stages): staging deploys of a pull request before it merges (label `deploy-staging`), automatic
rollback for stages 04 and 06, AWS Security Agent review as a required check (F09), and a record of every release in
the audit bucket (F05).
