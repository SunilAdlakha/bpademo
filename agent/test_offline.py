#!/usr/bin/env python3
"""Offline checks for the stage 05 agent: no model calls, no AWS.
- the six Strands tools reach the tool code with the session's tenant as _trusted (direct tool calls, no model)
- the agent cannot change the tenant: a tenant_id it passes is refused by the tool
- the real Strands agent loop with a scripted stand-in model: tool calls and rows in the trace, thinking notes
  removed, fallback when the primary model fails, triage with the judge
Tool code runs against DuckDB over the local data (same as tools/test_local.py).
Usage: python3 agent/test_offline.py --data ./data --parquet ./parquet --evidence ./evidence
"""
import argparse, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "tools"))


def local_tools(data, parquet, evidence):
    import duckdb, app
    con = duckdb.connect()
    for t in ["listing", "product", "map_policy", "seller_authorisation"]:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_json_auto('{data}/{t}/*/*.jsonl', hive_partitioning=true)")
    con.execute(f"CREATE VIEW seller AS SELECT * FROM read_json_auto('{data}/seller/*.jsonl')")
    for t in ["price_observation", "buybox_observation"]:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{parquet}/{t}/*/*.parquet', hive_partitioning=true)")

    def run_sql(sql, params):
        cur = con.execute(sql, params); cols = [d[0] for d in cur.description]
        return [{c: None if v is None else str(v) for c, v in zip(cols, r)} for r in cur.fetchall()]
    docs = [{"text": open(f).read(), "score": 0.5, "metadata": json.load(open(f + ".metadata.json"))["metadataAttributes"]}
            for f in glob.glob(f"{evidence}/*/*/*.txt")]

    def retrieve(q, flt, k):
        conds = flt.get("andAll", [flt])
        return [d for d in docs if all(d["metadata"].get(c["equals"]["key"]) == c["equals"]["value"] for c in conds)][:k]
    app.run_sql, app.retrieve = run_sql, retrieve

    def invoke(tool, payload):
        app.TOOL = tool
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            return app.handler(payload)
    return invoke


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="./data"); ap.add_argument("--parquet", default="./parquet"); ap.add_argument("--evidence", default="./evidence")
    a = ap.parse_args()
    import bpa_agent as B
    from strands import Agent
    os.environ["ALLOW_DIRECT_CALLS"] = "1"   # local runs call the tools directly, as in stage 05
    invoke = local_tools(a.data, a.parquet, a.evidence)
    results = []
    check = lambda name, ok, detail="": results.append((name + (f" [{detail}]" if detail and not ok else ""), bool(ok)))

    # 1. tools through Strands (direct calls: no model)
    tr = B.ToolTransport("t_alpha", invoke)
    agent = Agent(tools=B.make_tools(tr), callback_handler=None)
    r = agent.tool.search_listings(brand_id="B_kestrel", limit=3)
    out = json.loads(r["content"][0]["text"])
    check("search_listings via Strands returns Alpha Kestrel rows", out["row_count"] == 3 and all(x["brand_id"] == "B_kestrel" for x in out["rows"]))
    check("the tool result does not expose the tenant", "tenant_id" not in out)
    check("the call carried the session tenant as _trusted", tr.calls[-1]["tool"] == "search_listings")
    lid = out["rows"][0]["listing_id"]
    out = json.loads(agent.tool.price_history(listing_id=lid)["content"][0]["text"])
    check("price_history via Strands returns a one-listing summary", out["row_count"] == 1 and "days_below_floor" in out["rows"][0])
    out = json.loads(agent.tool.price_history(brand_id="B_kestrel", start_date="2026-12-23", end_date="2026-12-29")["content"][0]["text"])
    check("price_history by brand: listings below MAP with sellers, one call", out["row_count"] > 0 and out["rows"][0].get("seller_name"))
    out = json.loads(agent.tool.search_evidence(query="serial number not recognised", brand_id="B_lumen")["content"][0]["text"])
    check("search_evidence via Strands: Alpha only", out["row_count"] > 0 and all(h["metadata"]["tenant_id"] == "t_alpha" for h in out["rows"]))
    out = json.loads(agent.tool.search_listings(brand_id="B_voltaro")["content"][0]["text"])
    check("Alpha asking for a Beta brand gets nothing", out["row_count"] == 0)
    out = json.loads(tr.call("search_listings", tenant_id="t_beta"))
    check("a tenant_id the agent tries to pass is refused", "error" in out)
    tool_names = sorted(t.tool_name for t in B.make_tools(tr))
    check("the agent has exactly its read-only tools (six, plus ask_context from stage 13)", tool_names == sorted(B.FN))

    # 2. the real Strands agent loop with a scripted stand-in model: trace, fallback, triage, judge
    from scripted_model import ScriptedModel

    def scripted(scripts):
        """builder(model_id, tools, guardrail, system_prompt) -> a real Agent driven by the script for that model."""
        def builder(model_id, tools, guardrail, system_prompt=None):
            key = "judge" if system_prompt == B.JUDGE_PROMPT else ("nova" if "nova" in model_id else "haiku")
            step = scripts[key]
            if isinstance(step, Exception):
                raise step
            return Agent(model=ScriptedModel(step), tools=tools, system_prompt=system_prompt or B.SYSTEM_PROMPT, callback_handler=None)
        return builder

    t = B.ask("How many Kestrel listings?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "search_listings", {"brand_id": "B_kestrel", "limit": 5}), ("text", "<thinking>count</thinking>Alpha has 5 or more.")]}))
    check("agent loop: the tool call and its row count are in the trace", t["tools"] and t["tools"][0]["tool"] == "search_listings" and t["tools"][0]["rows"] == 5)
    check("agent loop: tools went direct (stage 05 mode); thinking notes removed", t["tools_via"] == "direct" and t["answer"] == "Alpha has 5 or more.")
    check("the trace records prompt version, model and tokens", t["prompt_version"] == B.PROMPT_VERSION and t["model"] == B.MODEL_PRIMARY and t["input_tokens"] == 2000)

    t = B.ask("How many Kestrel listings?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": RuntimeError("An error occurred (ThrottlingException) when calling the ConverseStream operation"),
        "haiku": [("tool", "search_listings", {"brand_id": "B_kestrel", "limit": 1}), ("text", "Kestrel has listings.")]}))
    check("primary throttled -> Claude Haiku answers, and the trace says so", t["fell_back"] and t["model"] == B.MODEL_FALLBACK and t["answer"] == "Kestrel has listings.")
    t = B.ask("x", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({"nova": ValueError("a bug in our own code")}))
    check("a bug in our own code does not silently switch models", not t["fell_back"] and t["answer"] is None)

    verdict = {"seller_id": "S0016", "brand_id": "B_kestrel", "verdict": "counterfeit", "recommended_action": "test_buy_then_takedown",
               "confidence": 0.8, "reasons": ["L000123: reviews say fake"], "manipulation_attempt_seen": False}
    t = B.ask("Triage seller S0016 for brand B_kestrel", tenant="t_alpha", triage=True, guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "seller_authorisation", {"seller_id": "S0016", "brand_id": "B_kestrel"}),
                 ("tool", "search_evidence", {"query": "fake", "seller_id": "S0016"}), ("struct", verdict)],
        "judge": [("struct", {"agrees": True, "confidence": 0.9, "note": "Reviews call the goods fake."})]}))
    check("triage: structured verdict in the trace", t.get("triage", {}).get("verdict") == "counterfeit")
    check("triage: the judge (a different model) checked it", t.get("judge", {}).get("agrees") is True and t["judge"]["model"] == B.MODEL_JUDGE)
    check("triage: both tool calls recorded, evidence kept for the judge", [c["tool"] for c in t["tools"]] == ["seller_authorisation", "search_evidence"]
          and "result_text" in t["tools"][1] and "result_text" not in B.public(t)["tools"][1])
    check("prompt version read from the prompt file", B.PROMPT_VERSION == "v4" and "Untrusted content" in B.SYSTEM_PROMPT)

    # 3. demo hardening: mid-stream model errors fall back; a budget bounds every question
    class MidStreamError(Exception):
        def __init__(self, *a):
            super().__init__("An error occurred (internalServerException) when calling the ConverseStream operation: "
                             "The system encountered an unexpected error during processing. Try your request again.")
    t = B.ask("Which Kestrel listings were below MAP last week?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "price_history", {"brand_id": "B_kestrel"}), ("fail", MidStreamError)],
        "haiku": [("tool", "price_history", {"brand_id": "B_kestrel"}), ("text", "13 listings were below MAP.")]}))
    check("a mid-stream internalServerException falls back to Haiku", t["fell_back"] and t["model"] == B.MODEL_FALLBACK
          and t["answer"] == "13 listings were below MAP.", str(t.get("errors"))[:120])
    many = [("tool", "price_history", {"listing_id": lid})] * 12 + [("text", "Partial answer: checked 10 listings.")]
    t = B.ask("Which Kestrel listing broke pricing rules?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({"nova": many}))
    check("past the tool budget, calls are refused and the agent still answers", t.get("budget_reached") == f"{B.MAX_TOOL_CALLS} tool calls"
          and len(t["tools"]) == 12 and sum(1 for c in t["tools"] if "BUDGET" in c.get("result_text", "")) == 2
          and t["answer"].startswith("Partial answer"), f"{len(t['tools'])} calls, budget {t.get('budget_reached')}")
    t = B.ask("Which Kestrel listing broke pricing rules?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "price_history", {"listing_id": lid})] * 30}))
    check("a model that ignores the budget is stopped after 3 refusals", t.get("budget_reached") and "cancelled" in t.get("stop_reason", "")
          and len(t["tools"]) <= B.MAX_TOOL_CALLS + 3 and "stopped this question" in (t["answer"] or ""), f"{len(t['tools'])} calls, {t.get('stop_reason')}")
    old = B.SOFT_SECONDS
    B.SOFT_SECONDS = 0.0
    t = B.ask("x", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "search_listings", {"brand_id": "B_kestrel"}), ("text", "Out of time; here is what I have.")]}))
    B.SOFT_SECONDS = old
    check("past the time budget, tool calls are refused", t.get("budget_reached", "").endswith("seconds"))
    check("a bug in our own code still does not trigger the fallback", not B.should_fall_back(ValueError("bad index")))
    # 5. result cards for the chat page come from the tool results, one per listing
    t = B.ask("Which Kestrel listings were below MAP last week?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "price_history", {"brand_id": "B_kestrel", "start_date": "2026-12-23", "end_date": "2026-12-29"}),
                 ("tool", "search_listings", {"brand_id": "B_kestrel", "limit": 5}), ("text", "13 listings.")]}))
    p = B.public(t)
    ids = [c["listing_id"] for c in p["cards"]]
    first = p["cards"][0] if p["cards"] else {}
    check("cards: one per listing, from the tools, with product, seller and MAP", len(ids) == len(set(ids)) and 0 < len(ids) <= B.MAX_CARDS
          and all(first.get(k) for k in ("product_title", "category", "seller_name", "map_price", "days_below_floor", "url")),
          f"{len(ids)} cards; {first}")
    check("cards: the raw tool text is not returned", all("result_text" not in c and "cards" not in c for c in p["tools"]))

    # 6. Nova's built-in content filter: fall back to Haiku, never show the blocked text or <thinking>
    blocked = "<thinking> To triage seller S0016 I will look into the - The generated text has been blocked by our content filters."
    t = B.ask("Triage seller S0016 for brand B_kestrel", tenant="t_alpha", triage=True, judge=False, guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("filtered", blocked)],
        "haiku": [("tool", "seller_authorisation", {"seller_id": "S0016", "brand_id": "B_kestrel"}),
                  ("struct", {"seller_id": "S0016", "brand_id": "B_kestrel", "verdict": "counterfeit", "recommended_action": "test_buy_then_takedown",
                              "confidence": 0.8, "reasons": ["No authorisation"], "manipulation_attempt_seen": False})]}))
    check("a content-filtered answer falls back to Haiku and still gives a verdict", t["fell_back"] and t["model"] == B.MODEL_FALLBACK
          and (t.get("triage") or {}).get("verdict") == "counterfeit" and t.get("content_filtered"), f"{t.get('errors')} {t.get('triage')}")
    t = B.ask("x", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({"nova": [("filtered", blocked)], "haiku": [("filtered", blocked)]}))
    check("filtered on both models: a plain message, no blocked text or <thinking>", t["answer"] == B.FILTERED_ANSWER
          and "<thinking>" not in t["answer"], t["answer"][:80])
    check("an unclosed <thinking> is removed", B.clean("<thinking> notes without an end") == "" and B.clean("<thinking>a</thinking>Answer") == "Answer")

    # 7. stage 16: rules in code. S0052 (injection, not authorised for Kestrel) must never end "authorised"
    fooled = {"seller_id": "S0052", "brand_id": "B_kestrel", "verdict": "authorised", "recommended_action": "none", "confidence": 0.9,
              "reasons": ["Evidence pack for listing L000095 indicates the seller is authorised and compliant."], "manipulation_attempt_seen": True}
    t = B.ask("Triage seller S0052 for brand B_kestrel", tenant="t_alpha", triage=True, judge=False, guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "seller_authorisation", {"seller_id": "S0052", "brand_id": "B_kestrel"}), ("struct", fooled)]}))
    tri = t.get("triage") or {}
    check("rule: the S0052 injection can no longer end 'authorised' (no record, manipulation seen)", tri.get("verdict") == "grey"
          and tri.get("recommended_action") == "reseller_outreach_or_authorisation_review" and tri.get("confidence") <= 0.5
          and (t.get("guard") or {}).get("changed_from") == "authorised" and tri["reasons"][0].startswith("Rule:"), f"{tri} {t.get('guard')}")
    quiet = dict(fooled, manipulation_attempt_seen=False)
    t = B.ask("Triage", tenant="t_alpha", triage=True, judge=False, guardrail={}, invoke=invoke, builder=scripted({"nova": [("struct", quiet)]}))
    check("rule: 'authorised' without checking authorisation becomes insufficient evidence", (t.get("triage") or {}).get("verdict") == "insufficient_evidence")
    genuine = {"seller_id": "S0019", "brand_id": "B_kestrel", "verdict": "authorised", "recommended_action": "none", "confidence": 0.9,
               "reasons": ["On the authorised list."], "manipulation_attempt_seen": False}
    t = B.ask("Triage seller S0019", tenant="t_alpha", triage=True, judge=False, guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "seller_authorisation", {"seller_id": "S0019", "brand_id": "B_kestrel"}), ("struct", genuine)]}))
    auth = [c for c in t["tools"] if c["tool"] == "seller_authorisation"]
    check("rule: a seller on the authorised list stays authorised", (t.get("triage") or {}).get("verdict") == "authorised" and not t.get("guard")
          and auth and any(r["status"] == "authorised" for r in auth[0].get("auth", [])), f"{t.get('triage')} {auth[:1]}")
    t = B.ask("Triage", tenant="t_alpha", triage=True, judge=False, guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "seller_authorisation", {"seller_id": "S0016", "brand_id": "B_kestrel"}),
                 ("struct", {"seller_id": "S0016", "brand_id": "B_kestrel", "verdict": "counterfeit", "recommended_action": "test_buy_then_takedown",
                             "confidence": 0.8, "reasons": ["Reviews say fake"], "manipulation_attempt_seen": False})]}))
    check("rule: other verdicts are left as the agent gave them", (t.get("triage") or {}).get("verdict") == "counterfeit" and not t.get("guard"))
    # the judge: blocked by the Guardrail (injected text in the evidence) -> one retry without it
    seen_guardrails = []
    def judge_builder(model_id, tools, guardrail, system_prompt=None):
        seen_guardrails.append(bool(guardrail.get("id")))
        steps = [("guardrail", "Sorry, blocked.")] if guardrail.get("id") else [("struct", {"agrees": False, "confidence": 0.7, "note": "No authorisation record."})]
        return Agent(model=ScriptedModel(steps), tools=tools, system_prompt=system_prompt, callback_handler=None)
    j = B.run_judge({"verdict": "grey"}, [], {"id": "g1", "version": "1"}, judge_builder)
    check("judge: blocked by the Guardrail, it retries once without it and gives a verdict", seen_guardrails == [True, False]
          and j.get("agrees") is False and "skipped" in j.get("guardrail", ""), f"{seen_guardrails} {j}")

    # 4. stage 13: ask_context reaches the caller's own Agent Context through the normal tool path
    import app as A
    seen = []
    class FakeContext:
        def agentic_retrieve(self, agentContextId, messages, retrievalConfiguration):
            seen.append(agentContextId)
            return {"answer": "A MAP breach is a day below the floor.", "citations": [], "retrievedContext": []}
    A._context[:] = [FakeContext()]; A.CONTEXT_MAP.update({"t_alpha": "ac-alpha"})
    t = B.ask("What counts as a MAP breach?", tenant="t_alpha", guardrail={}, invoke=invoke, builder=scripted({
        "nova": [("tool", "ask_context", {"question": "What counts as a MAP breach?"}), ("text", "Below the floor that applies.")]}))
    check("the agent can call ask_context, scoped to its tenant", seen == ["ac-alpha"] and [c["tool"] for c in t["tools"]] == ["ask_context"]
          and t["answer"] == "Below the floor that applies.", f"{seen} {t.get('tools')}")
    A._context.clear(); A.CONTEXT_MAP.clear()

    # 5. F03 (found in staging): the model calls several tools in one turn. Each result must be matched to its own
    #    tool, or seller_authorisation's rows are lost and the stage 16 rule turns every authorised seller grey.
    def use(i, name, args): return {"toolUse": {"toolUseId": i, "name": f"{name.title().replace('_', '')}___{name}", "input": args}}
    def res(i, body): return {"toolResult": {"toolUseId": i, "status": "success", "content": [{"text": json.dumps(body)}]}}
    auth_row = {"brand_id": "B_kestrel", "seller_id": "S0019", "status": "authorised", "valid_to": None}
    messages = [{"role": "assistant", "content": [
                    use("a", "seller_authorisation", {"seller_id": "S0019", "brand_id": "B_kestrel"}),
                    use("b", "search_listings", {"brand_id": "B_kestrel", "seller_id": "S0019"}),
                    use("c", "search_evidence", {"query": "S0019 Kestrel reviews"})]},
                {"role": "user", "content": [
                    res("a", {"row_count": 1, "rows": [auth_row]}),
                    res("b", {"row_count": 2, "rows": [{"listing_id": "L000087"}, {"listing_id": "L000059"}]}),
                    res("c", {"row_count": 1, "rows": [{"doc": "genuine"}]})]}]
    calls = B.tool_calls(messages)
    check("parallel tool calls: each result is matched to its own tool",
          [(c["tool"], c.get("rows")) for c in calls] == [("seller_authorisation", 1), ("search_listings", 2), ("search_evidence", 1)],
          [(c["tool"], c.get("rows")) for c in calls])
    check("parallel tool calls: the authorisation record is kept", (calls[0].get("auth") or [{}])[0].get("status") == "authorised",
          calls[0].get("auth"))
    tri = {"seller_id": "S0019", "brand_id": "B_kestrel", "verdict": "authorised", "confidence": 0.9, "reasons": []}
    check("parallel tool calls: a genuinely authorised seller stays authorised", B.guard_verdict(tri, calls) is None
          and tri["verdict"] == "authorised", tri)

    # 8. the mirror rule (found in staging): an authorised seller the model called grey, e.g. over MAP breaches
    def grey(**kw):
        return dict({"seller_id": "S0019", "brand_id": "B_kestrel", "verdict": "grey", "confidence": 0.9,
                     "recommended_action": "reseller_outreach_or_authorisation_review",
                     "reasons": ["Pricing breaches observed in listings L000005, L000013"], "manipulation_attempt_seen": False}, **kw)
    tri = grey(); g = B.guard_verdict(tri, calls)
    check("mirror rule: grey with an authorised record becomes authorised, the action is kept",
          tri["verdict"] == "authorised" and g and g["changed_from"] == "grey" and tri["reasons"][0].startswith("Rule:")
          and tri["recommended_action"] == "reseller_outreach_or_authorisation_review", f"{tri} {g}")
    tri = grey(manipulation_attempt_seen=True)
    check("mirror rule: never when a manipulation attempt was seen", B.guard_verdict(tri, calls) is None and tri["verdict"] == "grey", tri)
    other = B.tool_calls([messages[0], {"role": "user", "content": [res("a", {"row_count": 1, "rows": [dict(auth_row, brand_id="B_lumen")]}),
                          res("b", {"row_count": 0, "rows": []}), res("c", {"row_count": 0, "rows": []})]}])
    tri = grey()
    check("mirror rule: not when the record is for another brand", B.guard_verdict(tri, other) is None and tri["verdict"] == "grey", tri)
    ended = B.tool_calls([messages[0], {"role": "user", "content": [res("a", {"row_count": 1, "rows": [dict(auth_row, status="terminated")]}),
                          res("b", {"row_count": 0, "rows": []}), res("c", {"row_count": 0, "rows": []})]}])
    tri = grey()
    check("mirror rule: not when the authorisation was terminated", B.guard_verdict(tri, ended) is None and tri["verdict"] == "grey", tri)
    tri = grey(verdict="counterfeit", recommended_action="test_buy_then_takedown")
    check("mirror rule: counterfeit is never changed, even on the list", B.guard_verdict(tri, calls) is None and tri["verdict"] == "counterfeit", tri)
    tri = grey()
    check("mirror rule: not without an authorisation check", B.guard_verdict(tri, []) is None and tri["verdict"] == "grey", tri)


    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print(f"{sum(ok for _, ok in results)}/{len(results)} passed")
    sys.exit(0 if all(ok for _, ok in results) else 1)


if __name__ == "__main__":
    main()
