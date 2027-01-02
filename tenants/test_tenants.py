#!/usr/bin/env python3
"""
Offline tests for the tenant config (stage F02). No AWS calls.

  1. The two tenants validate, and the validator catches each kind of mistake.
  2. The generator gets exactly the tenants, brands and product types it had when they were in its code.
  3. Generated data is the same as before F02 (same seed, same fingerprint).
  4. A third tenant, made with new_tenant.py, validates and leaves Alpha's and Beta's data and evidence unchanged.

Usage: python3 tenants/test_tenants.py
"""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import tenants as T  # noqa: E402

# What data_gen/generate.py had in its code before F02: the config must reproduce it exactly.
BEFORE_TENANTS = {
    "t_alpha": {"name": "Alpha Home Group (fictional)", "brands": ["Kestrel Kitchen", "Lumen Bath", "Otterly Pet"]},
    "t_beta": {"name": "Beta Devices Co (fictional)", "brands": ["Voltaro Audio", "Pixellane Home", "Arcfield Wear"]},
}
BEFORE_NOUNS = {
    "Kestrel Kitchen": ["Chef Knife", "Stand Mixer", "Cast Pan", "Kettle", "Blender"],
    "Lumen Bath": ["Shower Head", "Towel Rail", "Bath Mat", "Mirror Light", "Soap Dispenser"],
    "Otterly Pet": ["Dog Bed", "Cat Fountain", "Pet Camera", "Lead Set", "Feeder"],
    "Voltaro Audio": ["Earbuds", "Soundbar", "Speaker", "Headphones", "Turntable"],
    "Pixellane Home": ["Smart Plug", "Doorbell Cam", "Hub", "Smart Bulb", "Thermostat"],
    "Arcfield Wear": ["Fitness Band", "Smartwatch", "Ring Tracker", "Sport Strap", "Charger Dock"],
}
# Fingerprint of data_gen/generate.py --seed 42 --days 60 before F02 (all files, sorted by path).
BEFORE_DATA_SHA = "480b28b143a478469fc165573526963ad5db832c999034fcc98d7c2e7e63609d"
# Fingerprint of data_gen/evidence_gen.py --seed 7 on that data: what staging's Knowledge Base holds (F08 checked
# it against S3 file by file). Production's evidence was written by an earlier run and differs; see docs/F08.md.
BEFORE_EVIDENCE_SHA = "96ef93cfb9871f140941c5b5c0f220e74cd7e743521c749d4fa7807e6121fcf4"

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  OK    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def fingerprint(folder, only=None):
    h = hashlib.sha256()
    for root, _, files in os.walk(folder):
        for fn in files:
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, os.path.dirname(folder))
            if only and not only(rel):
                continue
            h.update(f"{hashlib.sha256(open(p, 'rb').read()).hexdigest()}  {rel}\n".encode())
    return h


def tree_sha(folder):
    """The same fingerprint as: cd <parent>; find <folder> -type f | sort | xargs sha256sum | sha256sum"""
    base = os.path.dirname(folder)
    rels = sorted(os.path.relpath(os.path.join(r, f), base) for r, _, fs in os.walk(folder) for f in fs)
    lines = "".join(f"{hashlib.sha256(open(os.path.join(base, r), 'rb').read()).hexdigest()}  {r}\n" for r in rels)
    return hashlib.sha256(lines.encode()).hexdigest()


def generate(out, tenants_dir=None):
    env = dict(os.environ)
    if tenants_dir:
        env["BPADEMO_TENANTS_DIR"] = tenants_dir
    subprocess.run([sys.executable, os.path.join(REPO, "data_gen", "generate.py"), "--out", out, "--seed", "42",
                    "--days", "60"], check=True, env=env, stdout=subprocess.DEVNULL)


def evidence(data, out, tenants_dir=None):
    env = dict(os.environ)
    if tenants_dir:
        env["BPADEMO_TENANTS_DIR"] = tenants_dir
    subprocess.run([sys.executable, os.path.join(REPO, "data_gen", "evidence_gen.py"), "--data", data, "--out", out],
                   check=True, env=env, stdout=subprocess.DEVNULL)


def rows_of(data, tenant):
    """Every row of a tenant, all tables, as sorted text: what the tenant sees."""
    out = []
    for root, _, files in os.walk(data):
        if f"tenant_id={tenant}" in root:
            for fn in files:
                out.append(os.path.relpath(os.path.join(root, fn), data) + "\n" + open(os.path.join(root, fn)).read())
    return "\n".join(sorted(out))


def main():
    print("== 1. Validation")
    tenants = T.load_all()
    check("the tenants validate", T.validate(tenants) == [], T.validate(tenants))
    check("t_alpha and t_beta come first, in order", [t["tenant_id"] for t in tenants][:2] == ["t_alpha", "t_beta"])
    base = [t for t in tenants if t["tenant_id"] in BEFORE_TENANTS]   # onboarded tenants (F08) come after them
    check("brand IDs as the data uses them", [T.brand_id(b["name"]) for t in base for b in t["brands"]] ==
          ["B_kestrel", "B_lumen", "B_otterly", "B_voltaro", "B_pixellane", "B_arcfield"])

    def broken(change):
        ts = copy.deepcopy(tenants)
        change(ts)
        return T.validate(ts)
    cases = {
        "a duplicate tenant ID": lambda ts: ts[1].update(tenant_id="t_alpha", _folder="t_alpha"),
        "a brand ID another tenant has": lambda ts: ts[1]["brands"].append({"name": "Kestrel Garden",
                                                                             "products": list("abcde")}),
        "four product types instead of five": lambda ts: ts[0]["brands"][0]["products"].pop(),
        "a name without (fictional)": lambda ts: ts[0].update(name="Alpha Home Group"),
        "a bad user name": lambda ts: ts[0]["users"].update(analyst="alice"),
        "an unknown field": lambda ts: ts[0].update(colour="blue"),
        "two tenants with the customer agent": lambda ts: ts[1].update(customer_agent=True),
        "a demo brand the tenant does not own": lambda ts: ts[0]["demo"].update(brand="B_voltaro"),
    }
    for name, change in cases.items():
        check(f"the validator catches {name}", broken(change) != [])

    print("== 2. The generator's view of the config")
    t_map, nouns = T.as_generator_config(base)
    check("tenants and brands as they were in the code", t_map == BEFORE_TENANTS, t_map)
    check("product types as they were in the code", nouns == BEFORE_NOUNS)

    work = tempfile.mkdtemp(prefix="bpademo-f02-")
    try:
        # Sections 3 and 4 use a copy of tenants/ with only Alpha and Beta, so they hold once more tenants are merged
        tbase = os.path.join(work, "tenants_base")
        os.makedirs(tbase)
        for t in BEFORE_TENANTS:
            shutil.copytree(os.path.join(HERE, t), os.path.join(tbase, t))
        print("== 3. Same data as before F02")
        generate(os.path.join(work, "data"), tbase)
        sha = tree_sha(os.path.join(work, "data"))
        check("seed 42 gives the same data as before F02", sha == BEFORE_DATA_SHA, sha)
        evidence(os.path.join(work, "data"), os.path.join(work, "evidence"), tbase)
        esha = tree_sha(os.path.join(work, "evidence"))
        check("seed 7 gives the evidence staging holds", esha == BEFORE_EVIDENCE_SHA, esha)

        print("== 4. A third tenant")
        tdir = os.path.join(work, "tenants")
        shutil.copytree(tbase, tdir)
        r = subprocess.run([sys.executable, os.path.join(HERE, "new_tenant.py"), "--root", tdir, "--id", "t_gamma",
                            "--name", "Gamma Outdoor", "--brand",
                            "Fjell Trail: Tent, Sleeping Bag, Head Torch, Rucksack, Trekking Pole",
                            "--brand", "Tundra Wear: Parka, Fleece, Base Layer, Gloves, Beanie"],
                           capture_output=True, text=True)
        check("new_tenant.py writes t_gamma", r.returncode == 0, r.stderr.strip())
        g = json.load(open(os.path.join(tdir, "t_gamma", "tenant.json")))
        check("t_gamma is fictional, third, with its own users",
              g["name"] == "Gamma Outdoor (fictional)" and g["order"] == 3 and g["users"]["analyst"] == "bpademo-gamma")
        check("the brief is written", os.path.isfile(os.path.join(tdir, "t_gamma", "brief.md")))
        check("three tenants validate", T.validate(T.load_all(tdir)) == [], T.validate(T.load_all(tdir)))
        r2 = subprocess.run([sys.executable, os.path.join(HERE, "new_tenant.py"), "--root", tdir, "--id", "t_delta",
                             "--name", "Delta", "--brand", "Kestrel Tools: a, b, c, d, e"], capture_output=True, text=True)
        check("new_tenant.py refuses a brand ID that is taken", r2.returncode != 0 and not os.path.exists(
            os.path.join(tdir, "t_delta")), r2.stdout)
        generate(os.path.join(work, "data3"), tdir)
        for t in ("t_alpha", "t_beta"):
            check(f"adding t_gamma leaves {t}'s rows unchanged",
                  rows_of(os.path.join(work, "data"), t) == rows_of(os.path.join(work, "data3"), t))
        check("t_gamma gets its own rows", rows_of(os.path.join(work, "data3"), "t_gamma") != "")
        evidence(os.path.join(work, "data3"), os.path.join(work, "evidence3"), tdir)
        for t in ("t_alpha", "t_beta"):
            check(f"adding t_gamma leaves {t}'s evidence unchanged",
                  tree_sha(os.path.join(work, "evidence", t)) == tree_sha(os.path.join(work, "evidence3", t)))
        check("t_gamma gets its own evidence", os.path.isdir(os.path.join(work, "evidence3", "t_gamma", "listings")))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"\n  {passed}/{passed + failed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
