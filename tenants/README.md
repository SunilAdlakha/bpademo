# Tenants

Each brand owner BPADemo serves is one folder here: `tenants/<tenant_id>/tenant.json`.
A tenant is data, not code. Stage scripts read the list through `lib/tenants.sh`, and Python
through `tenants/tenants.py`, so no other file lists tenants by hand.

| Field | Meaning |
| --- | --- |
| `tenant_id` | `t_<name>`, the same as the folder name |
| `order` | Position in the data generator. Existing tenants keep their order, so adding one never changes their data |
| `name` | Company name; must say `(fictional)` |
| `notice_name` | The name draft notices are signed with |
| `brands` | Each brand with exactly five product types. The brand ID is `B_` + the first word, lower case, and must be unique |
| `users.analyst` | The machine test user for this tenant (random password, never stored) |
| `users.approver_test` | Optional: a test approver without MFA, who can reject but not approve |
| `customer_agent` | `true` for the one tenant whose own agent calls BPADemo over MCP (stage 10) |
| `context` | `true` to build an AWS Context graph for the tenant in Ireland (stage 13) |
| `demo` | Optional: the seller and brand the demo script uses |

## Add a tenant

```bash
python3 tenants/new_tenant.py --id t_gamma --name "Gamma Outdoor" \
  --brand "Fjell Trail: Tent, Sleeping Bag, Head Torch, Rucksack, Trekking Pole" \
  --brand "Tundra Wear: Parka, Fleece, Base Layer, Gloves, Beanie"
python3 tenants/tenants.py validate
python3 tenants/test_tenants.py
```

This writes `tenant.json` and `brief.md` only. Nothing changes in AWS until the pull request is
merged. The release pipeline then runs `stages/17_tenant.sh` for the new tenant, in staging first and in
production after approval (F08): its data, Parquet and evidence files, Athena partitions, a Knowledge Base
ingestion, its sign-in group and test users, its notice name, and checks through the gateway that it sees only
its own data. Nothing of Alpha's or Beta's is uploaded or changed. AWS Context (`"context": true`, stage 13) is
still run by hand. Changing a live tenant's `tenant.json` is not deployed by the pipeline.

## Checks

`python3 tenants/test_tenants.py` (no AWS calls):
the tenants validate; the validator catches common mistakes; the generator sees exactly the
tenants it had before F02; seed 42 gives byte-identical data; a third tenant made with
`new_tenant.py` leaves Alpha's and Beta's data and evidence unchanged; seed 7 gives the evidence staging holds.
