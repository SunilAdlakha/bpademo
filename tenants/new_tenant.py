#!/usr/bin/env python3
"""
Create a new tenant folder, tenants/<tenant_id>/, ready for review in a pull request.

Writes tenant.json (validated before it is written) and brief.md, the onboarding brief a person or
the customer success agent fills in. It creates nothing in AWS: the tenant goes live only when the
pull request is merged and the stages run.

Usage:
  python3 tenants/new_tenant.py --id t_gamma --name "Gamma Outdoor" --notice-name "Gamma Outdoor Ltd" \
      --brand "Fjell Trail: Tent, Sleeping Bag, Head Torch, Rucksack, Trekking Pole" \
      --brand "Tundra Wear: Parka, Fleece, Base Layer, Gloves, Beanie"
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tenants as tenant_config  # noqa: E402

BRIEF = """# Onboarding brief: {name}

Tenant `{tid}`. Everything about this tenant is fictional.

## Brands and product types
{brands}

## Authorised resellers
<!-- Which sellers may sell each brand. The demo data generator picks these from its seller pool. -->

## Floor (MAP) prices
<!-- The data generator sets a MAP for each product; note any rules to check in the demo. -->

## Marketplaces
MKT-A, MKT-B, MKT-C (the demo's three fictional marketplaces).

## People
- Analyst test user: `{analyst}` (no password shown; set by script)
- Approver: a named person with MFA, added after the merge

## Demo questions
<!-- Three questions this customer will ask in the demo, with the answer expected from the data. -->

## Acceptance criteria
- A {short} user sees only {brand_names} data.
- Other tenants see no {tid} rows, and {tid} sees none of theirs.
- The evaluation for {tid} is not worse than the existing tenants.
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True, help="tenant ID, like t_gamma")
    ap.add_argument("--name", required=True, help="company name; '(fictional)' is added")
    ap.add_argument("--notice-name", help="the name notices are signed with (default: --name)")
    ap.add_argument("--brand", action="append", required=True,
                    help="'Brand Name: product, product, product, product, product' (exactly five)")
    ap.add_argument("--customer-agent", action="store_true", help="this tenant's own agent calls BPADemo over MCP")
    ap.add_argument("--no-context", action="store_true", help="do not build an AWS Context graph for this tenant")
    ap.add_argument("--root", default=tenant_config.ROOT)
    a = ap.parse_args()

    existing = tenant_config.load_all(a.root)
    brands = []
    for spec in a.brand:
        if ":" not in spec:
            sys.exit(f"--brand {spec!r}: write it as 'Brand Name: product, product, ...'")
        bname, prods = spec.split(":", 1)
        brands.append({"name": bname.strip(), "products": [p.strip() for p in prods.split(",") if p.strip()]})
    short = a.id.split("_", 1)[-1]
    name = a.name if "(fictional)" in a.name else f"{a.name} (fictional)"
    t = {"tenant_id": a.id,
         "order": max([x["order"] for x in existing] or [0]) + 1,
         "name": name,
         "notice_name": a.notice_name or a.name.replace(" (fictional)", ""),
         "brands": brands,
         "users": {"analyst": f"bpademo-{short}", "approver_test": f"bpademo-approver-{short}"},
         "customer_agent": bool(a.customer_agent),
         "context": not a.no_context}
    folder = os.path.join(a.root, a.id)
    if os.path.exists(folder):
        sys.exit(f"{folder} already exists")
    errs = tenant_config.validate(existing + [{**t, "_folder": a.id}])
    if errs:
        sys.exit("not written, the new tenant is invalid:\n  " + "\n  ".join(errs))
    os.makedirs(folder)
    with open(os.path.join(folder, "tenant.json"), "w", encoding="utf-8") as f:
        json.dump(t, f, indent=2)
        f.write("\n")
    with open(os.path.join(folder, "brief.md"), "w", encoding="utf-8") as f:
        f.write(BRIEF.format(name=name, tid=a.id, short=short.capitalize(), analyst=t["users"]["analyst"],
                             brand_names=" and ".join(b["name"] for b in brands),
                             brands="\n".join(f"- **{b['name']}** (`{tenant_config.brand_id(b['name'])}`): "
                                              + ", ".join(b["products"]) for b in brands)))
    print(f"  OK    {folder}/tenant.json and brief.md written; brand IDs "
          + ", ".join(tenant_config.brand_id(b["name"]) for b in brands))


if __name__ == "__main__":
    main()
