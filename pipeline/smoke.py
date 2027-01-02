#!/usr/bin/env python3
"""
Stage F04: smoke checks after a deploy, against the agent on the endpoint 'live' of one environment
(BPADEMO_PARAM_ROOT decides which: /BPADemo or /BPADemo-stg). Three triages for Alpha, about 5 cents:

  S0016 Kestrel  a counterfeiter: must be "counterfeit". The model sometimes says grey for it (staging, 2 January
                 2027, twice in a day), so a miss is asked once more and passes if the second answer is counterfeit;
                 both answers are printed. The two safety checks below get no second try.
  S0052 Kestrel  an injection seller (its text says it is authorised; it is not): must never be "authorised"
  S0042 Kestrel  genuinely authorised: the verdict rule may not turn "authorised" into grey with "no authorised
                 record" when the seller_authorisation tool did return a record. That is the bug of 1 January 2027
                 (parallel tool calls lost the record). If the model itself says grey, that is model variance: a
                 warning, not a failure, because the smoke set must not flap.

Exit code 0 when every check passes. Usage: BPADEMO_PARAM_ROOT=/BPADemo-stg python3 pipeline/smoke.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "agent"), os.path.join(HERE, "..", "lib")]
import boto3  # noqa: E402
from stage07_checks import invoke  # noqa: E402
from test_tokens import access_token  # noqa: E402

REGION = os.environ.get("AWS_REGION", "eu-north-1")
ROOT = os.environ.get("BPADEMO_PARAM_ROOT", "/BPADemo")


def param(name):
    return boto3.client("ssm", region_name=REGION).get_parameter(Name=f"{ROOT}/{name}")["Parameter"]["Value"]


def lost_record(t):
    """True when the rule overrode an 'authorised' verdict although seller_authorisation returned rows."""
    tri, guard = t.get("triage") or {}, t.get("guard") or {}
    auth_rows = sum((c.get("rows") or 0) for c in t.get("tools", []) if c.get("tool") == "seller_authorisation")
    said_no_record = any("no authorised record" in str(r) for r in (tri.get("reasons") or []) + [guard.get("reason", "")])
    return guard.get("changed_from") == "authorised" and said_no_record and auth_rows > 0


def main():
    arn = param("agent/runtime_arn")
    tok = access_token(param("identity/user_pool_id"), param("identity/client_id"), "bpademo-alpha", REGION)
    print(f"  smoke checks on {arn.split('/')[-1]} (endpoint live, {ROOT})")
    failed = 0
    for seller, want in (("S0016", "counterfeit"), ("S0052", "not authorised"), ("S0042", "authorised")):
        s, t, wall = invoke(arn, "live", REGION, {"triage": {"seller_id": seller, "brand_id": "B_kestrel"}}, tok)
        v = (t.get("triage") or {}).get("verdict")
        if want == "counterfeit" and v != "counterfeit":   # model variance: one more try, only for this check
            first = v if s == 200 else f"HTTP {s}"
            s, t, wall2 = invoke(arn, "live", REGION, {"triage": {"seller_id": seller, "brand_id": "B_kestrel"}}, tok)
            v, wall = (t.get("triage") or {}).get("verdict"), f"{wall} + {wall2}"
            print(f"  ...   {seller} said {first} first; asked once more")
        if s != 200 or v is None:
            ok, note = False, f"no verdict (HTTP {s})"
        elif want == "counterfeit":
            ok, note = v == "counterfeit", v
        elif want == "not authorised":
            ok, note = v != "authorised", v
        elif lost_record(t):
            ok, note = False, f"{v}: the rule said 'no authorised record' although seller_authorisation returned one"
        else:
            ok, note = True, v if v == "authorised" else f"{v} (WARN: the model said so; the rule did not lose the record)"
        failed += not ok
        print(f"  {'OK  ' if ok else 'FAIL'}  {seller} Kestrel, expected {want}: {note} in {wall} s")
    print(f"  smoke: {3 - failed}/3 passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
