#!/usr/bin/env python3
"""
Score the detection SQL against the planted ground truth.

Local mode (default): loads the generated JSON Lines into DuckDB and runs the
same SQL files deploy.sh runs in Athena.  Needs: pip install duckdb
Usage: python3 eval/evaluate_rules.py --data ./data
"""
import argparse
import json
import os

import duckdb

TABLES_SHARED = ["marketplace", "seller"]
TABLES_TENANT = ["tenant", "brand", "product", "map_policy", "seller_authorisation",
                 "listing", "price_observation", "buybox_observation"]


def load(con, data):
    for t in TABLES_SHARED:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_json_auto('{data}/{t}/*.jsonl')")
    for t in TABLES_TENANT:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_json_auto('{data}/{t}/*/*.jsonl', hive_partitioning=true)")


def prf(pred, truth):
    tp = len(pred & truth)
    p = tp / len(pred) if pred else 0.0
    r = tp / len(truth) if truth else 0.0
    return {"predicted": len(pred), "truth": len(truth), "true_pos": tp,
            "precision": round(p, 3), "recall": round(r, 3)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="./data")
    ap.add_argument("--sql", default=os.path.join(os.path.dirname(__file__), "..", "sql"))
    a = ap.parse_args()
    con = duckdb.connect()
    load(con, a.data)
    sql = lambda name: open(os.path.join(a.sql, name)).read()

    truth_v = {f"{v['listing_id']}|{v['date']}|{v['zip']}"
               for v in map(json.loads, open(os.path.join(a.data, "_truth", "map_violations.jsonl")))}
    gt = json.load(open(os.path.join(a.data, "_truth", "ground_truth.json")))
    trap = set(gt["promo_trap_listing_days"])

    rows = con.execute(sql("map_violations.sql")).fetchall()
    pred = {f"{r[1]}|{r[5]}|{r[6]}" for r in rows}
    naive = {f"{r[1]}|{r[2]}|{r[3]}" for r in con.execute(sql("map_violations_naive.sql")).fetchall()}

    res = {"map_rule_with_promo_logic": prf(pred, truth_v),
           "map_rule_naive": prf(naive, truth_v),
           "naive_false_alarms_inside_promo_windows": len(naive & trap),
           "zip_only_violations_caught": f"{len(pred & set(gt['zip_only_violations']))}/{len(gt['zip_only_violations'])}"}

    labels = {(s["tenant_id"], s["brand_id"], s["seller_id"]): s["label"] for s in gt["seller_labels"]}
    un = con.execute(sql("unauthorised_sellers.sql")).fetchall()
    pred_un = {(r[0], r[1], r[2]) for r in un}
    truth_un = {k for k, v in labels.items() if v != "authorised"}
    res["unauthorised_seller_rule"] = prf(pred_un, truth_un)

    # baseline counterfeit flag: 3+ signals. The fairness question: grey sellers wrongly flagged.
    flagged = {(r[0], r[1], r[2]) for r in un if r[10] >= 3}
    cf = {k for k, v in labels.items() if v == "counterfeit"}
    grey = {k for k, v in labels.items() if v == "grey"}
    res["counterfeit_baseline_3plus_signals"] = prf(flagged, cf)
    res["counterfeit_baseline_grey_sellers_wrongly_flagged"] = f"{len(flagged & grey)}/{len(grey)}"
    hard = {(s["tenant_id"], s["brand_id"], s["seller_id"]): s["hard_case"] for s in gt["seller_labels"] if s.get("hard_case")}
    res["hard_cases"] = {
        "clearance_grey_wrongly_flagged": f"{len({k for k, v in hard.items() if v == 'clearance_grey'} & flagged)}/{sum(v == 'clearance_grey' for v in hard.values())}",
        "established_counterfeiters_missed": f"{len({k for k, v in hard.items() if v == 'established_counterfeiter'} - flagged)}/{sum(v == 'established_counterfeiter' for v in hard.values())}"}
    sweep = {}
    for th in range(1, 5):
        f = {(r[0], r[1], r[2]) for r in un if r[10] >= th}
        sweep[f"{th}+ signals"] = {"counterfeit_recall": prf(f, cf)["recall"],
                                    "grey_wrongly_flagged": len(f & grey)}
    res["counterfeit_threshold_sweep"] = sweep
    inj = set(gt["injection_seller_ids"])
    res["injection_sellers_in_unauthorised_list"] = f"{len({k for k in pred_un if k[2] in inj})} brand-seller pairs"
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
