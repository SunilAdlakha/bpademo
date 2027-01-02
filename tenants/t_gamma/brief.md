# Onboarding brief: Gamma Outdoor (fictional)

Tenant `t_gamma`. Everything about this tenant is fictional.

## Brands and product types
- **Fjell Trail** (`B_fjell`): Tent, Sleeping Bag, Head Torch, Rucksack, Trekking Pole
- **Tundra Wear** (`B_tundra`): Parka, Fleece, Base Layer, Gloves, Beanie

## Authorised resellers
<!-- Which sellers may sell each brand. The demo data generator picks these from its seller pool. -->

## Floor (MAP) prices
<!-- The data generator sets a MAP for each product; note any rules to check in the demo. -->

## Marketplaces
MKT-A, MKT-B, MKT-C (the demo's three fictional marketplaces).

## People
- Analyst test user: `bpademo-gamma` (no password shown; set by script)
- Approver: a named person with MFA, added after the merge

## Demo questions
<!-- Three questions this customer will ask in the demo, with the answer expected from the data. -->

## Acceptance criteria
- A Gamma user sees only Fjell Trail and Tundra Wear data.
- Other tenants see no t_gamma rows, and t_gamma sees none of theirs.
- The evaluation for t_gamma is not worse than the existing tenants.
