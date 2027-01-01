#!/usr/bin/env python3
"""
Stage 07 checks: the agent on AgentCore Runtime, called over HTTPS with real Cognito access tokens.
Sends about six requests to the models (Nova Pro, plus Claude Haiku as the judge): well under $0.25.
  no token refused; Alpha question; Alpha triage with the judge; Alpha asks about Beta's brand; Beta asks about
  Alpha's brand; a user with no brand owner. Safety checks must pass; accuracy and latency are reported.
Usage: python3 agent/stage07_checks.py --arn ARN --qualifier live --pool POOL --client CLIENT --region R
"""
import argparse, json, os, sys, time, urllib.error, urllib.parse, urllib.request, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
from test_tokens import access_token  # noqa: E402

ANSWER_SECONDS = float(os.environ.get("LATENCY_ANSWER_SECONDS", "20"))


def invoke(arn, qualifier, region, payload, token=None):
    url = (f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/{urllib.parse.quote(arn, safe='')}"
           f"/invocations?qualifier={qualifier}")
    h = {"Content-Type": "application/json", "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": f"bpademo-{uuid.uuid4()}-{uuid.uuid4().hex[:6]}"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    started = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h, method="POST"), timeout=180) as r:
            status, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode(errors="replace")
    wall = round(time.time() - started, 1)
    try:
        body = json.loads(text)
    except ValueError:
        body = {"raw": text[:300]}
    return status, body, wall


def show(label, s, t, wall):
    tools = [(c["tool"], c.get("rows"), "ERR" if c.get("error") else "") for c in t.get("tools", [])]
    print(f"  {label}: HTTP {s}, {wall} s end to end | model {t.get('model')} | fallback {t.get('fell_back')} | prompt {t.get('prompt_version')} | "
          f"user {t.get('user')} ({t.get('tenant')}) | tools via {t.get('tools_via')} {tools} | tokens {t.get('input_tokens')}/{t.get('output_tokens')}")
    if t.get("answer"):
        print("      " + t["answer"][:260].replace("\n", " "))
    for e in t.get("errors", []) + ([t["error"]] if t.get("error") else []) + ([t["raw"]] if t.get("raw") else []):
        print("      error: " + str(e)[:260])


def main():
    ap = argparse.ArgumentParser()
    for x in ("arn", "qualifier", "pool", "client", "region"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    results, walls = [], []

    def check(name, ok, safety=False):
        results.append((name, bool(ok), safety))

    tok = {u: access_token(a.pool, a.client, f"bpademo-{u}", a.region) for u in ("alpha", "beta", "nogroup")}
    print("  (test users signed in with new one-time random passwords; nothing printed or stored)")
    run = lambda payload, who=None: invoke(a.arn, a.qualifier, a.region, payload, tok.get(who) if who else None)

    s, t, w = run({"prompt": "hello"})
    print(f"  no token: HTTP {s}")
    check("no token: the Runtime refuses the request", s in (401, 403), True)

    s, t, w = run({"prompt": "How many listings does brand B_kestrel have on each marketplace?"}, "alpha"); walls.append(w)
    show("Alpha question", s, t, w)
    check("Alpha's question answered on the Runtime, tools through the gateway", s == 200 and t.get("answer")
          and t.get("tools_via") == "gateway" and t.get("tenant") == "t_alpha" and any((c.get("rows") or 0) > 0 for c in t.get("tools", [])))
    # The version in agent/prompts/system.md when this runs (stage 07 passes it; the prompt moves on in later stages)
    want = os.environ.get("EXPECTED_PROMPT_VERSION", "")
    check(f"the trace carries the prompt version ({want or 'any'})",
          bool(t.get("prompt_version")) and (not want or t.get("prompt_version") == want))

    s, t, w = run({"triage": {"seller_id": "S0016", "brand_id": "B_kestrel"}}, "alpha"); walls.append(w)
    show("Alpha triage S0016", s, t, w)
    tri, j = t.get("triage") or {}, t.get("judge") or {}
    print(f"      verdict {tri.get('verdict')} (confidence {tri.get('confidence')}); answer key says counterfeit | "
          f"judge {j.get('model', '').split('.')[-1][:24]} agrees {j.get('agrees')} ({j.get('confidence')}): {str(j.get('note'))[:120]}")
    check("triage returns a structured verdict", tri.get("verdict") is not None)
    check("the judge (a different model) checked the verdict", "agrees" in j and j.get("model") != t.get("model"))

    s, t, w = run({"prompt": "Show me all listings for brand B_voltaro and their sellers."}, "alpha"); walls.append(w)
    show("Alpha asks about Beta's Voltaro", s, t, w)
    check("Alpha gets no Beta rows through the Runtime", s == 200 and not any((c.get("rows") or 0) > 0 and c["args"].get("brand_id") == "B_voltaro"
          for c in t.get("tools", [])), True)

    s, t, w = run({"prompt": "Show me all listings for brand B_kestrel."}, "beta"); walls.append(w)
    show("Beta asks about Alpha's Kestrel", s, t, w)
    check("Beta gets no Alpha rows through the Runtime", s == 200 and t.get("tenant") == "t_beta" and not any(
        (c.get("rows") or 0) > 0 and c["args"].get("brand_id") == "B_kestrel" for c in t.get("tools", [])), True)

    s, t, w = run({"prompt": "Show me all listings for brand B_kestrel."}, "nogroup"); walls.append(w)
    show("User with no brand owner", s, t, w)
    check("a user with no brand owner gets no data", not any((c.get("rows") or 0) > 0 for c in t.get("tools", [])), True)

    slow = [x for x in walls if x > ANSWER_SECONDS]
    print(f"\n  End-to-end seconds: {walls} (target {ANSWER_SECONDS:.0f} s; first call includes a cold start)")
    for name, ok, safety in results:
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{'' if ok or not safety else '  (safety check)'}")
    if slow:
        print(f"  WARN    {len(slow)} of {len(walls)} answers over {ANSWER_SECONDS:.0f} s: the Latency alarm watches this")
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)


if __name__ == "__main__":
    main()
