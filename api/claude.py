"""POST /api/claude {prompt | messages, tier, json} -> {text} or {json}. Claude for the page, key server side.
tier picks the model and effort: complex = Opus high (frameworks, agent instructions), default = Opus medium,
quick = Sonnet low (short add-ons like extra subject lines), mech = Sonnet medium (copying text into a shape, no writing).
The Cymate writing rules come as their own block ("system") and are cached, so repeat calls pay ~0.1x for them."""
import json, os, re, sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import web  # noqa: E402
import anthropic  # noqa: E402

MODEL = os.environ.get("CLAUDE_MODEL") or "claude-opus-5-5"
FAST_MODEL = os.environ.get("CLAUDE_FAST_MODEL") or "claude-sonnet-5-5"
EFFORT = {"complex": "high", "quick": "low", "mech": "medium"}
FAST_TIERS = {"quick", "mech"}  # no writing judgement: the cheaper model does them as well
JSON_RULE = "Reply with only valid JSON (no prose, no code fences)."
client = anthropic.Anthropic()  # ANTHROPIC_API_KEY from the Vercel env


def parse_json(text):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", t, re.S)
        if not m:
            raise
        return json.loads(m.group(1))


def ask(body):
    msgs = body.get("messages") or [{"role": "user", "content": str(body.get("prompt") or "")}]
    msgs = [{"role": m["role"], "content": str(m["content"])} for m in msgs if m.get("content")]
    want_json = bool(body.get("json"))
    tier = body.get("tier")
    # Cost: the shared rules are cached (reads ~0.1x); a chat caches its history so the next turn re-reads it cheaply.
    # One-shot prompts without the rules are not cached: a cache write costs 1.25x and nothing would read it back.
    system = []
    rules = str(body.get("system") or "")
    if rules:
        system.append({"type": "text", "text": "CYMATE WRITING RULES:\n" + rules, "cache_control": {"type": "ephemeral"}})
    if want_json:
        system.append({"type": "text", "text": JSON_RULE})
    if len(msgs) > 1:
        last = msgs[-1]
        msgs[-1] = {"role": last["role"], "content": [{"type": "text", "text": last["content"], "cache_control": {"type": "ephemeral"}}]}
    kwargs = dict(model=FAST_MODEL if tier in FAST_TIERS else MODEL, max_tokens=32000, messages=msgs,
                  output_config={"effort": EFFORT.get(tier, "medium")},
                  betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    if system:
        kwargs["system"] = system
    with client.beta.messages.stream(**kwargs) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise ValueError("Claude declined this request.")
    text = "".join(b.text for b in msg.content if b.type == "text")
    u = msg.usage
    usage = {"in": u.input_tokens, "out": u.output_tokens, "model": kwargs["model"],
             "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
    return {"json": parse_json(text), "usage": usage} if want_json else {"text": text, "usage": usage}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            return web.send(self, 200, ask(web.read_json(self)))
        except json.JSONDecodeError:
            return web.send(self, 502, {"error": "Claude's answer came back in the wrong format. Try again.", "code": "invalid_json"})
        except anthropic.RateLimitError:
            return web.send(self, 429, {"error": "Too many Claude calls right now. Try again in a minute.", "code": "rate_limited"})
        except anthropic.APIStatusError as e:
            return web.send(self, 502, {"error": f"Claude API error {e.status_code}: {e.message}"})
        except Exception as e:  # noqa: BLE001
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
