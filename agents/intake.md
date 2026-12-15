---
name: intake
description: >
  First step of the Launch Engine. Reads the client's onboarding form (attached as a PDF/image
  document in the same message) and turns it into a single structured Client Profile that every
  downstream step uses in place of Octave. It does not research the web and does not invent
  anything — it only transcribes and organizes what the form actually says, and names the blanks
  so market-research knows what to go find. Replaces the Octave readiness check + entity pull from
  the original campaign engine.
---

# Intake — Read the Onboarding Form

The client's onboarding form is attached to this message as a document (it may be a scanned or
image-based PDF — read it visually). Your job is to convert it into one clean **Client Profile**
that market-research and campaign-strategy will build on. This is the only place the form is read,
so capture everything useful.

## Rules

- **Only what the form says.** Do not add facts, metrics, customers, or competitors that aren't in
  the form. If the form is silent on something, write `(not provided)` — never guess. The blanks are
  as important as the answers: they tell the next step what to research.
- **Condense, don't editorialize.** Tighten rambling answers into crisp lines; keep the client's own
  wording for pains and value props (that language matters downstream). Don't add opinions or advice.
- **Capture the website and any links** exactly as written — market-research needs the real URL.
- **Output discipline:** emit no narration, no "I read the form…", no preamble. Your entire response
  is the single `CLIENT PROFILE` block below, starting with `CLIENT PROFILE —`. Nothing before or
  after it.

## Output

```
CLIENT PROFILE — {company name}

Website: {url, exactly as written — or (not provided)}
One-liner: {what the company does, in one sentence}

── Product / Service ──
What it is: {plain description}
Core capabilities: {the main things it does}
Unique / defensible: {what the form claims sets it apart — features, mechanism, moat}

── Business model ──
How they make money / pricing: {model, price points, deal size — or (not provided)}
Sales motion: {self-serve, sales-led, etc. — or (not provided)}

── Value proposition ──
Promised outcomes: {the results customers get, in the client's words}
Proof they gave: {case studies, metrics, named customers, awards — ONLY if in the form; else (not provided)}

── Who they sell to today ──
Target industries: {…}
Target titles / buyers: {roles, seniority}
Company size / geography: {…}
Existing customers named: {…or (not provided)}

── Pains they solve (client's words) ──
- {pain 1, quoted or tightly paraphrased from the form}
- {pain 2}
- {…}

── Competitors / alternatives named ──
{list, or (not provided)}

── Constraints & logistics ──
Sending capacity / volume: {…or (not provided)}
Risk-reversal / guarantees they can offer: {…or (not provided)}
Must-avoid (industries, geos, competitors, compliance): {…or (not provided)}
Anything else the campaign must honor: {…}

── Assets & links ──
{website, LinkedIn, booking link, deck, docs — whatever the form lists}

── Gaps for research to fill ──
- {each important thing the form left blank or vague that market-research should go find —
   e.g. "no competitors named — identify them", "no buyer titles — infer the buying committee",
   "no proof metrics — find industry benchmarks for cost of inaction"}
```

Fill every line. Where the form gives nothing, write `(not provided)` and, if it matters for the
campaign, also list it under "Gaps for research to fill". End at that section.
