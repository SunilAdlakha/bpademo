#!/usr/bin/env python3
"""
Stage 09 checks against the real site, API and chat URL (test users' tokens; one model request).
Signing in through the page itself is done by a person (you), so these checks call the same endpoints the page uses.
Usage: python3 ui/stage09_checks.py --site https://... --bucket B --auth-domain https://... --client C --api URL --chat URL
         --pool POOL --region R
"""
import argparse, json, os, sys, urllib.error, urllib.parse, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from test_tokens import access_token  # noqa: E402


def http(url, method="GET", headers=None, body=None, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode(errors="replace")


def main():
    ap = argparse.ArgumentParser()
    for x in ("site", "bucket", "auth-domain", "client", "api", "chat", "pool", "region"):
        ap.add_argument("--" + x, required=True)
    a = ap.parse_args()
    res = []

    def check(name, ok, detail=""):
        res.append(bool(ok))
        print(f"  {'OK     ' if ok else 'FAIL   '} {name}{('  [' + str(detail)[:200] + ']') if detail and not ok else ''}")

    s, h, body = http(a.site + "/")
    check("the site loads over HTTPS through CloudFront", s == 200 and "Brand-protection agent" in body, s)
    s, h, body = http(a.site + "/config.json")
    cfg = json.loads(body) if s == 200 else {}
    check("config.json points at this API, chat URL and sign-in", cfg.get("apiUrl") == a.api and cfg.get("chatUrl") == a.chat and cfg.get("clientId") == a.client, cfg)
    s, h, body = http(f"https://{a.bucket}.s3.{a.region}.amazonaws.com/index.html")
    check("the bucket itself is private (403)", s == 403, s)
    q = urllib.parse.urlencode({"response_type": "code", "client_id": a.client, "redirect_uri": a.site + "/", "scope": "openid aws.cognito.signin.user.admin",
                                "code_challenge_method": "S256", "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "state": "x"})
    s, h, body = http(f"{a.auth_domain}/oauth2/authorize?{q}")
    check("the sign-in page accepts this site as the place to come back to", s == 200 and "error" not in h.get("Location", "") and "redirect_mismatch" not in body, s)

    tok = {u: access_token(a.pool, a.client, u, a.region) for u in ("bpademo-alpha", "bpademo-beta", "bpademo-approver-alpha")}
    print("  (test users signed in with new one-time random passwords; nothing printed or stored)")
    auth = lambda u: {"Authorization": f"Bearer {tok[u]}", "Origin": a.site, "Content-Type": "application/json"}

    s, h, body = http(a.api + "/drafts")
    check("drafts without signing in: refused (401)", s == 401, s)
    s, h, body = http(a.api + "/drafts", headers=auth("bpademo-alpha"))
    ids = [d["draft_id"] for d in json.loads(body).get("drafts", [])] if s == 200 else []
    check("Alpha sees Alpha's drafts, including the demo draft", "CASE-DEMO-S0016#S0016" in ids, (s, body[:200]))
    s, h, body = http(a.api + "/drafts", headers=auth("bpademo-beta"))
    check("Beta does not see Alpha's drafts", s == 200 and "CASE-DEMO-S0016#S0016" not in body, s)
    s, h, body = http(a.api + "/decision", "POST", auth("bpademo-approver-alpha"), {"draft_id": "CASE-DEMO-S0016#S0016", "decision": "approve"})
    check("an approver without MFA cannot approve through the API (403)", s == 403 and "MFA" in body, (s, body[:200]))
    s, h, body = http(a.api + "/drafts", "OPTIONS", {"Origin": a.site, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"})
    check("the API allows this site (CORS)", h.get("access-control-allow-origin") == a.site or h.get("Access-Control-Allow-Origin") == a.site, h)
    s, h, body = http(a.api + "/drafts", "OPTIONS", {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    check("the API does not allow other sites", not (h.get("access-control-allow-origin") or h.get("Access-Control-Allow-Origin")), h)

    s, h, body = http(a.chat, "POST", {"Origin": a.site, "Content-Type": "application/json"}, {"prompt": "hello"})
    check("chat without signing in: refused (401)", s == 401, s)
    s, h, body = http(a.chat, "POST", auth("bpademo-alpha"), {"prompt": "How many listings does brand B_lumen have?"})
    t = json.loads(body) if s == 200 else {}
    print(f"  chat answer: {str(t.get('answer'))[:160]!r} ({t.get('seconds')} s, {t.get('model')})")
    check("Alpha chats with the agent through the chat URL", s == 200 and t.get("answer") and t.get("tenant") == "t_alpha", (s, body[:200]))
    print(f"\n  {sum(res)}/{len(res)} checks passed")
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()
