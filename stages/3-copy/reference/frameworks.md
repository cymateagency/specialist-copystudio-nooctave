# Copy frameworks (v2)

Source docs: [v2 map](https://docs.google.com/document/d/1rfZSWsJn7yI4NMupawxFA4WxQEUEzWH2MSDP2cP70UU/edit) · [v1 with Jairo's comments](https://docs.google.com/document/d/1DNZEYQpjiOJSAUNHOHvFC89sz5vfV4dKcj1RXHrTbHc/edit) · [FGC Email Template Mixtape](https://app.notion.com/p/cymateclients/FGC-Email-Template-Mixtape-17877b9c0a628352a14c818bf63e49cf) · [Intent Signals SOP](https://docs.google.com/document/d/1uerKILLzpamKLYHpdo_MnFGfw3piHI8sXSJ3I26hVq4/edit)

Each campaign uses **one** framework, picked from the context (the group, the offer and the signal) with the rules below. The PMF matrix tests groups x offers; the email structure is not a test variable. Every lead in the campaign gets that framework, so `campaign_spec.json` has a single slot.
The slot labels (LONG, MEDIUM, SHORT, SHORT_B) only describe a framework's length. A multi-slot spec still works if a test of frameworks is ever wanted, but each lead then pays for one email per slot.

## How to pick

1. Signal campaign: the matching signal copy. Number plus $ value: add Trigger > Quick Pitch > Calculation.
2. Local business owner: Local Business.
3. Buyer unaware of the problem: TFKD (MEDIUM), Poke The Bear (SHORT_B).
4. Same pain across a niche: Talking To Other Folks (MEDIUM), 2 Sentence Pain Focus or 2 Step (SHORT).
5. C-level: Short w/ Impact, PWJ, Feedback Only opt 2.
6. Uses a competitor: Feedback Only opt 1.
7. Client has an asset: Lead Magnet.
8. Strong same-niche case study: Pain Point + Case Study.
9. Default: TFKD, with Standard Go-To as the LONG.

Default with no signal and no same-niche case study: TFKD.

## Cymate frameworks

- **TFKD** (Think, Feel, Know, Do) | MEDIUM | default
  `Hey {{first_name}}, since you're {{personalization}}, I'm curious if {{poke-the-bear question}}?` / `This is difficult because {{pain point}}.` / `We help {{offer/claim}} using our {{unique mechanism}}, {{risk reduction}}.` / `{{soft CTA}}`
- **Talking To Other Folks** | MEDIUM | same pain across a niche plus a case study
- **2 Sentence Pain Focus** | SHORT | get a reply before pitching. No claim, no CTA.
- Soft CTAs: "Open to learning more?" / "Mind if I send over more info?" / "If we could do the same for you, would that be worth exploring?"
- Signal copy (SOP): Hiring (LONG, one role, tie to pain, offer + case study) · Job Changes (MEDIUM, lead with the move and what they inherit, never congratulate) · Funding (MEDIUM, state the round, what it lets them do now, proof from a similar stage, never "now that you have budget") · Ad Library (LONG, reference the activity, marketing/growth offers only).

## Mixtape templates (kept, cleaned to house style)

Local Business (MEDIUM) · Trigger > Quick Pitch > Calculation > CTA (MEDIUM) · Trigger > Agitation > Social Proof > CTA (MEDIUM) · Ask Before Pitch (SHORT_B) · Pain Point + Case Study (MEDIUM) · 2 Step (SHORT) · Poke The Bear (SHORT_B) · Short w/ Impact (SHORT, CTA: "Hey {{first_name}}, curious if you're open to new ideas on [topic]? [case study, impact, KPI]. Open to learning more?") · PWJ Pattern Interrupt (SHORT) · Selling Software to Sales (MEDIUM) · Insight Validation (MEDIUM) · Feedback Only opt 1 (SHORT_B) · Feedback Only opt 2 (SHORT_B) · Lead Magnet (MEDIUM) · Standard Go-To Sequence (LONG) · Neutral Insight (follow-up only) · Bullets + Referral (follow-up only). The MEME follow-up is removed (images break plain text).

## House style (every agent follows it)

Plain text. No hyphens or dashes (open question: TFKD and Talking To Other Folks as sent open with a dash after the name; until Jairo answers, use a comma). No intensifiers. Lowercase subject lines. No tracked URLs, no calendar links in Email 1. Reply-for-link CTA. Conversational, below 6th-grade reading level. No compliment-forward openers, no bump-style follow-ups. Email 1 says plainly what the client company is and the outcome for the reader. Under 110 words.
