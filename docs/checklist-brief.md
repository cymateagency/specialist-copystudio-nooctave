# Brief: add Wesley's ship checklist to the GTM Terminal (Octave version)

## What to build
Before Copy Studio writes any copy, it must have a **4-item checklist** for the campaign, approved by the CSM. Wesley (Dec 2): *"For every client we really just need these variables with an actual number. If we have all of it, we ship. Octave plays as a personalization layer, not copy."*

| Item | Rule | Example |
|---|---|---|
| **Pain** | ONE result the reader is missing, in their words; fits "Not sure if ___". Never an action ("skipping weekly emails") and never two pains. | founders running sales themselves |
| **Outcome, with a real number** | What the client gets them, with an **actual number** from a real source. This is the offer. Never invent the number. | 20 to 40 meetings a month |
| **What we do** | 1 to 5 words, no leading "with". Appears nowhere else in the email. | outbound |
| **Case study** (optional) | Who got the result, described so a stranger recognizes them. Only from real sources. | over 150 YC and a16z backed startups |

## The flow (both start paths)
**1. The CSM writes a brief, then clicks "Build the copy":**
- Pull each item from the brief first, then from the client's saved checklist. Octave's library (offerings, proof points, value props) can also be used here.
- Anything still missing is left **empty** and the studio asks for it, e.g. *"Hey, before I write the copy I need this from you: pain, outcome, what we do."*
- Each field is tagged: "from your brief", "saved for this client", "from Octave", or "missing: I need this from you".
- Never guess a missing item in this path.

**2. The CSM uses "Find the best campaign" and picks one:**
- Suggest **all four** items from the research and the picked campaign, plus one line on why.
- Tag every item "suggested from the research: approve or edit". The CSM approves or edits.

**Both paths:**
- No copy is written until the CSM clicks **"Approve and build the copy"**.
- The approve button refuses until all of these are present:
  - a pain;
  - an outcome containing a number (digits or number words such as "twenty", "double", "half");
  - what we do in 1 to 5 words.
- Its error message names what's missing: *"I still need the pain, an outcome with a real number, what we do in 1 to 5 words."*
- The case study stays optional.
- **Save the approved checklist per client** (`pain`, `outcome`, `what_we_do`, `case_study`). The next campaign for that client starts from it.
- Rebuilding with the same brief doesn't ask again; a new brief or a new pick does.

## How the approved checklist drives the copy
- It overrides whatever the planner wrote:
  - Short A's pain = the checklist pain.
  - Short B and Medium test other pains on the same buyer.
  - **Every** variant's outcome = the checklist outcome.
  - The core line uses what_we_do and case_study.
- **The core line in every Email 1:** "Not sure if [PAIN], but we've helped [CASE STUDY] [OUTCOME] with [WHAT WE DO]." Without a case study, it's "...but we [OUTCOME] with [WHAT WE DO]".
- **Pain first:** the first sentence after "Hey {{first_name}}," is their pain. Nothing comes before it: no sender intro, no "we haven't met", no mention of the client. At most 2 sentences per email are about us.
- **The offer repeats:** the outcome with its number is the offer. It's said in every email, follow-ups included. The follow-ups restate the same offer in fresh words and don't invent a new angle. The offer should be big enough to matter to a company that can afford the client.
- **Not outcomes:** "we take it off your plate", "we handle it", "done for you".
- **Octave's role:** Octave stays the per-prospect personalization layer on top, e.g. an opening observation about the lead. It never replaces the checklist's pain, offer or number.

## Checklist status in the angle panel
- Show the four items as ✓ / ✗ / ○ (optional), with a "ready to ship" or "not ready" chip.
- Add a "Save as [client]'s checklist" button.
- The outcome is checked for a number on every variant.

## QA chips to add
- "no number: say the offer with its number": shown on any email with no number.
- "doesn't open with their pain": shown on an Email 1 whose first sentence isn't the pain.

## Done when
1. A brief missing all four items gets the "I need this from you" prompt, and the studio doesn't write until the items are filled.
2. An outcome without a number is refused at approval.
3. "Find the best campaign" then "Write the copy" shows all four items pre-filled from the research for approval.
4. After approval, every email, including both follow-ups, states the same outcome number.
5. A second campaign for the same client opens with the saved checklist.

## Reference implementation (Octave-free engine)
Repo `cymateio/cymate-engine-no-octave`:
- `public/copy.html`:
  - Gate: `draftChecklist`, `askChecklist`, `applyChecklist`, `CK_FIELDS`, `NUM`.
  - Status panel: `checklist()`.
  - Wiring: the `$("go").onclick` gate, the follow-up prompt in `writeFollowups`, and the "no number" chip in `qa`.
- `lib/clients.py` and `api/clients.py`: the per-client `checklist` field.
- `stages/3-copy/reference/writing-rules.md`: the "The checklist" section.
