"""A scripted stand-in model for offline tests: replays fixed steps through the real Strands agent loop.
Steps: ("tool", short_name, args) calls a tool by name suffix; ("text", str) answers; ("struct", dict) gives
the structured output; ("fail", ExceptionClass) raises, as a failing model would."""
import json
import uuid

from strands.models.model import Model


class ScriptedModel(Model):
    def __init__(self, steps, input_tokens=1000, output_tokens=50):
        self.steps, self.i, self.seen_specs = list(steps), 0, []
        self.usage = {"inputTokens": input_tokens, "outputTokens": output_tokens, "totalTokens": input_tokens + output_tokens}

    def get_config(self):
        return {}

    def update_config(self, **kwargs):
        pass

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        yield {"output": output_model(**self._next()[1])}

    def _next(self):
        step = self.steps[min(self.i, len(self.steps) - 1)]
        self.i += 1
        return step

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        specs = [s["name"] for s in (tool_specs or [])]
        self.seen_specs.append(specs)
        step = self._next()
        if step[0] == "fail":
            raise step[1]("scripted failure")
        yield {"messageStart": {"role": "assistant"}}
        if step[0] in ("text", "filtered"):   # filtered: what Nova's built-in content filter returns
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step[1]}}}
            yield {"contentBlockStop": {}}
            stop = "end_turn" if step[0] == "text" else "content_filtered"
        elif step[0] == "guardrail":   # what a Bedrock Guardrail intervention looks like
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step[1]}}}
            yield {"contentBlockStop": {}}
            stop = "guardrail_intervened"
        else:
            if step[0] == "tool":
                name = next(n for n in specs if n.split("___")[-1] == step[1])
                args = step[2]
            else:   # struct: the structured-output tool is the one that is not a BPADemo tool
                name = next(n for n in specs if "___" not in n and n not in (
                    "search_listings", "price_history", "buybox_history", "seller_authorisation", "seller_profile", "search_evidence",
                    "ask_context"))
                args = step[1]
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "t" + uuid.uuid4().hex[:8], "name": name}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(args)}}}}
            yield {"contentBlockStop": {}}
            stop = "tool_use"
        yield {"messageStop": {"stopReason": stop}}
        yield {"metadata": {"usage": self.usage, "metrics": {"latencyMs": 5}}}
