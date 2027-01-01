#!/usr/bin/env python3
"""
The tenants (brand owners) BPADemo serves, read from tenants/<tenant_id>/tenant.json.

A tenant is data, not code: adding one means adding a folder here, checked by `validate`.
Every script that needs the tenant list reads it through this module (Python) or through
lib/tenants.sh (the stage scripts), so nothing else lists tenants by hand.

Standard library only, so it runs unchanged in AWS CloudShell and in a Lambda.

Usage:
  python3 tenants/tenants.py validate          # check every tenant folder; exit 1 on a problem
  python3 tenants/tenants.py ids               # tenant IDs, one per line, in order
  python3 tenants/tenants.py get t_alpha users.analyst
  python3 tenants/tenants.py names-json        # {"t_alpha": "Alpha Consumer Group", ...} for notices
  python3 tenants/tenants.py users             # "<user> <tenant_id>" lines: the analyst test users
"""
import json
import os
import re
import sys

# BPADEMO_TENANTS_DIR points at another folder of tenants (tests, or a factory branch being checked).
ROOT = os.environ.get("BPADEMO_TENANTS_DIR") or os.path.dirname(os.path.abspath(__file__))
ID_RE = re.compile(r"^t_[a-z][a-z0-9]{1,20}$")
USER_RE = re.compile(r"^bpademo-[a-z0-9-]{2,40}$")
SELLER_RE = re.compile(r"^S\d{4}$")
PRODUCTS_PER_BRAND = 5          # the data generator cycles through exactly five product types per brand
FIELDS = {"tenant_id", "order", "name", "notice_name", "brands", "users", "customer_agent", "context", "demo"}
REQUIRED = {"tenant_id", "order", "name", "notice_name", "brands", "users"}


def brand_id(brand_name):
    """The brand's ID as the data, the tools and the evaluation use it: B_ and the first word, lower case."""
    return "B_" + brand_name.split()[0].lower()


def load_all(root=ROOT):
    """Every tenant, ordered by its 'order' field then ID."""
    out = []
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d, "tenant.json")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                t = json.load(f)
            t["_folder"] = d
            out.append(t)
    return sorted(out, key=lambda t: (t.get("order", 999), t.get("tenant_id", "")))


def as_generator_config(tenants):
    """The two maps data_gen/generate.py uses: TENANTS and PRODUCT_NOUNS."""
    t_map = {t["tenant_id"]: {"name": t["name"], "brands": [b["name"] for b in t["brands"]]} for t in tenants}
    nouns = {b["name"]: list(b["products"]) for t in tenants for b in t["brands"]}
    return t_map, nouns


def validate(tenants):
    """A list of problems; empty when every tenant is valid."""
    errs = []
    if not tenants:
        errs.append("no tenants found")
    ids, orders, brand_names, brand_ids, users = {}, {}, {}, {}, {}
    for t in tenants:
        where = f"tenants/{t.get('_folder', '?')}/tenant.json"
        missing = REQUIRED - set(t)
        if missing:
            errs.append(f"{where}: missing {', '.join(sorted(missing))}")
            continue
        extra = set(t) - FIELDS - {"_folder"}
        if extra:
            errs.append(f"{where}: unknown field(s) {', '.join(sorted(extra))}")
        tid = t["tenant_id"]
        if not ID_RE.match(str(tid)):
            errs.append(f"{where}: tenant_id {tid!r} must look like t_name (lower case letters and digits)")
        if t["_folder"] != tid:
            errs.append(f"{where}: the folder name must equal tenant_id {tid!r}")
        if tid in ids:
            errs.append(f"{where}: tenant_id {tid} is also used by {ids[tid]}")
        ids[tid] = where
        if not isinstance(t["order"], int) or t["order"] < 1:
            errs.append(f"{where}: order must be a whole number from 1")
        elif t["order"] in orders:
            errs.append(f"{where}: order {t['order']} is also used by {orders[t['order']]}")
        else:
            orders[t["order"]] = tid
        if "(fictional)" not in t["name"]:
            errs.append(f"{where}: name must say '(fictional)': BPADemo holds no real companies")
        if not str(t["notice_name"]).strip():
            errs.append(f"{where}: notice_name is empty")
        if not isinstance(t["brands"], list) or not t["brands"]:
            errs.append(f"{where}: brands must be a non-empty list")
            continue
        for b in t["brands"]:
            name = str(b.get("name", "")).strip()
            if len(name.split()) < 2:
                errs.append(f"{where}: brand {name!r} needs at least two words (the first word names its ID)")
                continue
            bid = brand_id(name)
            if name in brand_names:
                errs.append(f"{where}: brand {name!r} is also in {brand_names[name]}")
            if bid in brand_ids:
                errs.append(f"{where}: brand {name!r} gives ID {bid}, already used by {brand_ids[bid]}")
            brand_names[name] = tid
            brand_ids[bid] = f"{tid} ({name})"
            prods = b.get("products")
            if not isinstance(prods, list) or len(prods) != PRODUCTS_PER_BRAND or len(set(prods)) != len(prods):
                errs.append(f"{where}: brand {name!r} needs exactly {PRODUCTS_PER_BRAND} different product types")
        u = t["users"]
        if not isinstance(u, dict) or not USER_RE.match(str(u.get("analyst", ""))):
            errs.append(f"{where}: users.analyst must be a user name like bpademo-<name>")
        else:
            for role, name in u.items():
                if not USER_RE.match(str(name)):
                    errs.append(f"{where}: users.{role} {name!r} must look like bpademo-<name>")
                elif name in users:
                    errs.append(f"{where}: user {name} is also used by {users[name]}")
                users[name] = tid
        for flag in ("customer_agent", "context"):
            if flag in t and not isinstance(t[flag], bool):
                errs.append(f"{where}: {flag} must be true or false")
        demo = t.get("demo", {})
        if demo:
            for k in ("seller", "injection_seller"):
                if k in demo and not SELLER_RE.match(str(demo[k])):
                    errs.append(f"{where}: demo.{k} must look like S0016")
            if "brand" in demo and demo["brand"] not in {brand_id(b["name"]) for b in t["brands"] if "name" in b}:
                errs.append(f"{where}: demo.brand {demo['brand']} is not one of this tenant's brands")
    if sum(1 for t in tenants if t.get("customer_agent")) > 1:
        errs.append("only one tenant can have customer_agent true (stage 10 builds one machine client)")
    return errs


def get(tenant, path):
    v = tenant
    for k in path.split("."):
        v = v[k]
    return v


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "validate"
    tenants = load_all()
    if cmd == "validate":
        errs = validate(tenants)
        for e in errs:
            print("  FAIL ", e)
        if errs:
            return 1
        print(f"  OK    {len(tenants)} tenants valid: {', '.join(t['tenant_id'] for t in tenants)}")
        return 0
    errs = validate(tenants)
    if errs:
        sys.stderr.write("tenant config is invalid; run: python3 tenants/tenants.py validate\n")
        return 1
    if cmd == "ids":
        print("\n".join(t["tenant_id"] for t in tenants))
    elif cmd == "get":
        t = next((t for t in tenants if t["tenant_id"] == argv[2]), None)
        if t is None:
            sys.stderr.write(f"no tenant {argv[2]}\n")
            return 1
        v = get(t, argv[3])
        print(json.dumps(v) if isinstance(v, (dict, list, bool)) else v)
    elif cmd == "names-json":
        print(json.dumps({t["tenant_id"]: t["notice_name"] for t in tenants}))
    elif cmd == "users":
        print("\n".join(f"{t['users']['analyst']} {t['tenant_id']}" for t in tenants))
    else:
        sys.stderr.write(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
