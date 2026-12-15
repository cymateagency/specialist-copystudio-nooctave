"""Client research without Octave: the Launch Engine's prompts (agents/*.md) on what we hold about the client.

  market(profile, company, website, mode)  -> {brief, site_read, searches, usage}
      Prompt 1 (agents/market-research.md). mode "quick": the client's site is read once and Claude writes the brief
      in one turn (about a minute). mode "deep": Claude also runs live web search and fetch (a few minutes).
  strategy(profile, brief, company)        -> {text, campaigns: [3], usage}
      Prompt 2 (agents/campaign-strategy.md): pain-qualified segments and the 3 campaigns to launch first, each with
      an ICP and AI Ark filters. No AI Ark calls here: reach is checked when the list is built.

The profile is the client context the CSM approved (or the raw form, calls and notes), never Octave.
"""
import json, os, re, time
from pathlib import Path

import anthropic

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "agents"
MODEL_FAST = os.environ.get("RESEARCH_MODEL") or "claude-sonnet-5-5"
MODEL_STRATEGY = os.environ.get("STRATEGY_MODEL") or os.environ.get("CLAUDE_MODEL") or "claude-opus-5-5"
DEEP_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 10},
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 6, "max_content_tokens": 2500},
]
DEEP_NOTE = """

## DEEP MODE (overrides "You do not have live web-search tools" above)

This run HAS live `web_search` and `web_fetch`. Use them for a real research pass before you write: the company and its
recent news, its named competitors and how they position, customer reviews and forum threads in the buyers' own words,
job postings that show the buyer's priorities, and a sourced cost-of-inaction figure. Aim for 6 to 10 searches and a few
fetches of the best pages, then stop and write. Put the source URL next to every specific claim, quote or number that
came from the web. Anything you still can't substantiate goes under Open Gaps. The output format is unchanged, except
the Basis line names the web sources too."""
THOROUGH_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 14},  # cost: every result is re-read on each later turn
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 6, "max_content_tokens": 2500},
]
THOROUGH_NOTE = """

## THOROUGH MODE (overrides "You do not have live web-search tools" and the length limit above)

This run picks the client's best campaign, so the research has to be exhaustive, not a spot check. You HAVE live
`web_search` and `web_fetch`. Work through every facet below with real searches (aim for 10 to 14 focused searches and 4 to 6
fetches of the best pages; one search per facet, no repeats) before you write:
1. The company: what it sells, to whom, pricing, case studies and named customers ON ITS OWN SITE, recent news, funding, hiring.
2. Competitors: the named ones plus the category leaders; how each positions, prices and who it targets; where they are weak.
3. Buyer language: reviews (G2, Capterra, Trustpilot, app stores), Reddit and forum threads, in the buyers' own words.
   Quote them verbatim with the URL.
4. Buyer landscape: which titles own the problem, in which industries and company sizes it hurts most, how big each
   group is in the US, and what job postings say those buyers are hiring for.
5. Timing: triggers that make a company feel the pain NOW (regulation, seasons, funding, hiring, tool changes), with evidence.
6. Cost of inaction: sourced numbers.
7. Proof the client actually has: results, customer names, numbers it publishes. Say plainly if there is none.
Put the source URL next to every specific claim, quote or number from the web. Length: as long as the evidence needs
(about 1,200 to 1,800 words), still in the same sections. Anything you couldn't substantiate goes under Open Gaps."""
REVENUE_PICK = """

## REVENUE AND ROI (Jairo, Dec 8)
Rank and write every campaign around revenue: the pain is revenue the buyer is losing or leaving on the table, the
value prop and the outcome are the return they get (more revenue, deals, pipeline). #1 is the campaign with the clearest
ROI. Say outcomes as real amounts (meetings a month, deals, revenue or pipeline added), never percentages, and never
invent a number.
"""

THOROUGH_STRATEGY = """

## THOROUGH MODE: the operator asked "what is the best campaign to run?"

They will run ONE campaign first, so the choice must be argued, not asserted. Before the three cards, add a section:

── Why #1 is the best campaign to run first ──
A plain-English argument of 6 to 10 sentences: the evidence from the Market Intelligence (cite it, with its URLs) that
the pain is real and urgent for this group, why the client's offer and proof fit it better than the other two, the
reachable size of the list, why the message will land in the buyer's own words, and what would make you change the pick.

Then the three cards as specified. In the JSON, give every campaign these extra keys (keep all the standard ones):
  "reasoning": "4 to 6 sentences: why this campaign, in plain words, grounded in the research",
  "evidence": ["3 to 5 specific findings from the Market Intelligence that support it, each with its source URL when it has one"],
  "proof_to_use": "the client's real proof that fits this campaign, or 'none found: ask the client for X'",
  "list_size": "a rough estimate of reachable contacts in AI Ark and why (titles x companies)",
  "risks": ["2 or 3 honest risks or unknowns"],
  "first_test": "the first thing to A/B test in the copy",
  "vs_others": "for rank 1: why it beats #2 and #3; for the others: why it ranks lower"
Write the prose and the JSON with the same care: the operator reads the reasoning to decide."""


class ResearchError(Exception):
    pass


def _client():
    return anthropic.Anthropic(timeout=280, max_retries=2)


def _prompt(name, extra=""):
    p = (AGENTS / name).read_text(encoding="utf-8")
    p = re.sub(r"^---\n.*?\n---\n", "", p, flags=re.S)  # drop the front matter
    return p + extra


def _text(content):
    t = "".join(getattr(b, "text", "") for b in content if getattr(b, "type", "") == "text")
    return re.sub(r"</?cite[^>]*>", "", t)


def _usage(msgs):
    u = {"in": 0, "out": 0, "cache_read": 0}
    for m in msgs:
        u["in"] += m.usage.input_tokens or 0
        u["out"] += m.usage.output_tokens or 0
        u["cache_read"] += getattr(m.usage, "cache_read_input_tokens", 0) or 0
    return u


def site_text(website):
    """The client's own site, read once (lib/reader.py: cached 7 days, internal addresses refused)."""
    if not website:
        return "", None
    import reader
    url = website if re.match(r"https?://", website, re.I) else "https://" + website.strip().removeprefix("www.")
    p = reader.read_page(url)
    if p.get("error"):
        return "", url
    txt = f"{p.get('title') or ''}\n{p.get('text') or ''}"[:8000]
    txt += "".join(f"\n--- {x.get('url')}\n{(x.get('text') or '')[:1500]}" for x in (p.get("pages") or [])[:2])
    return txt, url


def market(profile, company, website="", mode="quick", budget=250):
    profile = (profile or "").strip()
    if not profile:
        raise ResearchError("The client context is empty. Find the client's sources (or write the context) first.")
    thorough = mode == "thorough"
    deep = mode == "deep" or thorough
    site, url = site_text(website)
    user = "\n".join([
        f"Company: {company or '(see the Client Profile)'}",
        "",
        "CLIENT PROFILE (the client context: onboarding form, calls, CSM notes):",
        profile[:30000],
        "",
        f"COMPANY WEBSITE (read from {url}, visible text excerpt):\n{site}" if site else
        f"COMPANY WEBSITE: couldn't be read{f' ({url})' if url else ' (no website given)'}. Work from the profile"
        + (" and live web research." if deep else " and your own market knowledge, and note web-only gaps."),
        "",
        "Write the MARKET INTELLIGENCE brief in the exact output format specified. Do not invent specifics: mark anything "
        "you can't substantiate as an open gap.",
    ])
    system = [{"type": "text", "text": _prompt("market-research.md", THOROUGH_NOTE if thorough else DEEP_NOTE if deep else "")
               + "\n\n" + _prompt("research-checklist.md"), "cache_control": {"type": "ephemeral"}}]
    msgs, out, t0 = [{"role": "user", "content": user}], [], time.time()
    kw = dict(model=MODEL_FAST, max_tokens=10000 if thorough else 6000 if deep else 3500, system=system)
    if deep:
        kw["tools"] = THOROUGH_TOOLS if thorough else DEEP_TOOLS
    while True:
        r = _client().messages.create(messages=msgs, **kw)
        out.append(r)
        if r.stop_reason == "pause_turn" and time.time() - t0 < budget:  # server tools hit their turn limit: continue
            msgs = msgs + [{"role": "assistant", "content": r.content}]
            continue
        break
    allt = "\n".join(_text(r.content) for r in out)
    i = allt.rfind("MARKET INTELLIGENCE")
    brief = re.sub(r"^```[a-z]*\n?|\n?```\s*$", "", (allt[i:] if i >= 0 else allt)).strip()
    if not brief:
        raise ResearchError("Claude didn't return the brief. Try again.")
    searches = sum(1 for r in out for b in r.content if getattr(b, "type", "") == "server_tool_use")
    return {"brief": brief, "mode": "thorough" if thorough else "deep" if deep else "quick", "site_read": bool(site), "website": url,
            "searches": searches, "usage": _usage(out), "seconds": round(time.time() - t0)}


def _campaigns(text):
    m = list(re.finditer(r"```json\s*(\[.*?\])\s*```", text, re.S))
    raw = m[-1].group(1) if m else (re.search(r"(\[\s*\{.*\}\s*\])\s*$", text, re.S) or [None, None])[1]
    if not raw:
        return []
    try:
        arr = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return [c for c in arr if isinstance(c, dict) and c.get("name")][:3]


def strategy(profile, brief, company, thorough=False, history=""):
    """thorough: the operator asked for the best campaign, so every pick is argued (THOROUGH_STRATEGY) and Claude
    thinks harder. history: the client's past Smartlead results, when we have them."""
    if not (brief or "").strip():
        raise ResearchError("Run the market research first: the strategy is built on it.")
    user = "\n".join([f"Company: {company}", "", "CLIENT PROFILE:", (profile or "")[:24000], "",
                      "MARKET INTELLIGENCE:", brief[:30000 if thorough else 16000], "",
                      *(["THE CLIENT'S PAST SMARTLEAD CAMPAIGNS (what already worked or didn't; weigh it):", history[:12000], ""] if history else []),
                      "Write the CAMPAIGN STRATEGY in the exact format specified, ending with the JSON array of exactly 3 campaigns."])
    system = [{"type": "text", "text": _prompt("campaign-strategy.md", (THOROUGH_STRATEGY if thorough else "") + REVENUE_PICK)}]  # one call: a cache write would cost 1.25x, never read
    kw = dict(model=MODEL_STRATEGY, max_tokens=16000 if thorough else 8000, system=system, messages=[{"role": "user", "content": user}])
    if thorough:
        kw["output_config"] = {"effort": "high"}
    r = _client().messages.create(**kw)
    text = _text(r.content).strip()
    camps = _campaigns(text)
    if not camps:
        raise ResearchError("The strategy came back without its 3 campaigns. Try again.")
    i = text.find("CAMPAIGN STRATEGY")
    prose = re.sub(r"```json.*$", "", text[i:] if i >= 0 else text, flags=re.S).strip()
    return {"text": prose, "campaigns": camps, "thorough": bool(thorough), "usage": _usage([r])}


def lead_spec(filters):
    """A strategy campaign's AI Ark filters -> the stage 2 list spec Copy Studio and Lead Search use."""
    f = filters or {}
    spec = {"titles": {"include": f.get("jobTitles") or [], "match": "WORD"},
            "person_location": {"include": [_place(c) for c in (f.get("companyLocations") or ["United States"])]}}
    if f.get("industries"):
        spec["industry"] = {"include": f["industries"], **({"exclude": f["excludeIndustries"]} if f.get("excludeIndustries") else {})}
    lo, hi = f.get("employeeSizeMin"), f.get("employeeSizeMax")
    if lo or hi:  # the headcount presets Lead Search and AI Ark use, covering the range
        import aiark_payload
        lo, hi = int(lo or 1), int(hi) if hi else None
        presets = [k for k, (a, b) in aiark_payload.EMPLOYEE_PRESETS.items() if (b is None or b >= lo) and (hi is None or a <= hi)]
        if presets:
            spec["employees"] = {"presets": presets}
    sen = [x for x in (f.get("seniorities") or []) if x in SENIORITY]
    if sen:
        spec["seniority"] = {"include": sen}
    return spec


SENIORITY = {"c_suite", "owner", "founder", "partner", "vp", "head", "director", "manager", "senior", "entry"}  # Lead Search's names


CONTINENT = {"united states": "North America", "canada": "North America", "mexico": "North America",
             "united kingdom": "Europe", "ireland": "Europe", "germany": "Europe", "france": "Europe", "netherlands": "Europe",
             "spain": "Europe", "italy": "Europe", "sweden": "Europe", "australia": "Oceania", "new zealand": "Oceania",
             "india": "Asia", "singapore": "Asia", "brazil": "South America"}


def _place(name):
    n = str(name or "").strip()
    c = CONTINENT.get(n.lower())
    return {"continent": c, "country": n} if c else {"country": n}
