# Cymate Engine without Octave: the copy terminal, run from Claude Code

This repo is the Cymate Engine without Octave (https://cymate-engine-no-octave.vercel.app). The website stays live as it
is. Next to it, CSMs can write copy **here, in Claude Code**: the CSM says what campaign they want, you write the copy, and
`scripts/terminal.py` fetches the data, runs Copy Studio's checks and saves the copy. It uses the same team database as
the website, so copy saved here opens in Copy Studio there (and the other way round).

Only the copy step lives here. Lead lists and the Smartlead setup stay on the website.

No Octave, ever. Never change the Octave GTM Terminal (gtm-terminal) from here.

## Your Claude plan, never the Anthropic API

The terminal runs on the CSM's Claude plan. **You** (Claude Code) do all the writing and thinking: the checklist, the
copy, the rewrites. `scripts/terminal.py` never calls the Anthropic API: it drops any Anthropic key it finds. Never set an
Anthropic key, and never call the website's `/api/claude`. If the client has no saved research, read the client's website
yourself.

## Setup (once per laptop)

CSMs don't need GitHub or Vercel. Jairo builds the zip with `python scripts/package.py` (`dist/cymate-copy-terminal.zip`)
and sends it, plus the team database link (`DATABASE_URL`) separately through a password manager. The CSM unzips it and
double-clicks **Install on Windows.cmd** or, on a Mac, **Install on Mac.command** (if the Mac blocks it: right-click >
Open > Open). It installs Python packages into `.venv`, asks for the database link once (saved in `.env.copystudio`;
Enter skips it, and copy is then saved on that laptop only), and on a Mac adds a "Copy Terminal" desktop shortcut and
installs Claude Code if it's missing. Then they open the folder in Claude Code. On a Mac, `.venv/Scripts/python.exe`
points at `.venv/bin/python`, so the commands below work as written.

With repo access instead: clone, run `setup.ps1`, or pull the link with
`npx vercel env pull .env.copystudio --environment production --scope cymateios-projects`.

If `context` reports `"db": {"kind": "sqlite"}`, the database link is missing: work is saved on this laptop only and the
team won't see it, so tell the CSM to run `setup.ps1` again.

Run every command from the repo root:

```
.venv/Scripts/python.exe scripts/terminal.py <command> ...
```

Each command prints JSON. Read it and tell the CSM what it means in plain words. Never paste raw JSON at them.

## Keep it simple (Wesley, Dec 4)

- Ask the fewest questions possible. Don't offer menus.
- Copy is always **two short emails: Short A and Short B**. There is no Medium. Show both, and the CSM picks one or both.
- Never show frameworks, scores or internal names. Show the emails.
- The copy is **static**: the same words for every lead, only the merge fields change.

## The flow (`/copy`)

1. **Client and campaign.** Run `clients` if the name is unclear. Every copy belongs to a client **and a campaign name**
   (Copy Studio keeps one copy per campaign). Ask for the campaign name if the CSM didn't give one. Run
   `context "<client>" --campaign "<campaign>"`. It returns the client (website, notes, saved checklist), the approved
   client context and research from the Client context page, the client's Smartlead results (best and worst copy) when a
   Smartlead key is saved, the client's campaigns and any copy already saved for this one.
2. **Checklist.** Before writing anything, settle these in ONE short message:
   - **pain:** the one revenue result they're missing, in their words
   - **outcome:** with a real number, never a percentage
   - **what we do:** 1 to 5 words
   - **case study:** optional
   - **follow ups:** 1 or 2. Use the saved checklist's number, else 2. One follow up is the offer, a proof point and a
     soft close. Two is a proof follow up, then a soft breakup.

   Take each item from the CSM's brief first, then the saved checklist, then the client context. Otherwise suggest the
   best fit from the client's best Smartlead campaigns. Say where each one came from. If an item has no source, ask for
   it. Never invent a number or a case study.
3. **Copy.**
   - Read `stages/3-copy/reference/writing-rules.md` and `phrase-library.md` first. They are the rules, word for word.
   - Write Short A and Short B, plus the follow ups the checklist says, as a copy file (format below). Each Email 1
     tests a different problem statement (`pains`).
   - Run `lint <file>`. Fix every item in `blocking` and every warning you agree with, then lint again until it passes.
   - Run `example <file>`. It takes ONE real lead from the client's own Smartlead campaigns (free) and fills the copy for
     that person. No Smartlead key: ask the CSM for one real prospect and pass `--lead '{"first","last","title","company","location"}'`.
     Always show the copy this way, never as a template with merge fields:
     - first who it is: "As Jeff Kramer, Head of Growth at CredCore, gets it"
     - each email as that person reads it: the subject, then the body
     - the follow ups

     If the person is a poor fit for the campaign, run `example <file> --another`.
   - Then ask: "Use A, B or both?"
4. **Save and the client doc.** When the CSM approves:
   - Run `save <file> --who "<CSM name>"`, then `doc "<client>" --campaign "<campaign>"` right away, without asking.
   - `save` writes a new version of both emails and the follow ups into Copy Studio's record for this campaign, adds the
     campaign to the client's list and saves the checklist on the client. It returns `open_in_copy_studio`: the link that
     opens this copy on the website.
   - `doc` opens the client version in the CSM's browser with **Copy as Markdown** and **Copy formatted** (pastes
     straight into Google Docs), and returns the Markdown: show it in the chat too. Tell the CSM: "The copy is open in
     your browser. Click Copy as Markdown and paste it into a Google Doc named <title>."
   - If they only want one email, still save both, and tell them which one to keep live.
   - For the next draft after client feedback, use `doc "<client>" --campaign "<campaign>" --draft 2`.
5. **Next steps** (lead list, each lead's email, the Smartlead draft) are on the website: give the CSM the
   `open_in_copy_studio` link.

## Copy rules that never bend

- Allowed merge fields: `{{first_name}}`, `{{company_name}}`, `{{title}}`, `{{city}}`, `{{sender_first_name}}`. Nothing
  else, never `{{personalization}}`.
- Every sentence must be true for every lead in the campaign.
- Lead with the pain. Give the outcome as a real number, said as what we did for others ("we've helped teams ..."),
  never a promise to the reader. Describe what we do in 1 to 5 words.
- Emails are under 80 words. Follow up 1 is under 50 words and follow up 2 under 40.
- No $, %, dashes, links or spam words.

## Copy file (`copy.json`; write it in the scratchpad or `runs/`, never commit it)

```json
{
  "client": "Exact client name from `clients`",
  "campaign": "Campaign name (one saved copy per campaign)",
  "brief": "CLIENT: <name> - <what the company is, one line>\nBUYER: ...\nPAIN: ...\nOUTCOME: ...\nWHAT WE DO: ...\nCASE STUDY: ...",
  "checklist": {"pain": "...", "outcome": "...", "what_we_do": "...", "case_study": "..."},
  "pains": ["the problem Short A tests", "the problem Short B tests"],
  "emails": [
    {"tag": "SHORT A", "subject": "lowercase subject", "subject_alts": ["two", "more"], "body": "Hey {{first_name}}, not sure if ...\n\n<what it costs them>\n\nWe've helped ..."},
    {"tag": "SHORT B", "subject": "lowercase subject", "subject_alts": ["two", "more"], "body": "Hey {{first_name}}, not sure if ..., but we've helped ...\n\n<one line back on their side>\n\nWould love to get your thoughts on it, if you're open to connecting?"}
  ],
  "followups": [{"delay_days": 3, "body": "Btw, ..."}, {"delay_days": 4, "body": "..."}],
  "prefs": ["optional client preferences to remember"]
}
```

## When the rules change

The checks in `lib/copylint.py` mirror `qa()` in `public/copy.html`. Change both together, and bump `RULES_VERSION` in
`public/copy.html` (`save` stamps it on the copy).

## Safety

- Never print, paste or commit a key. `.env.copystudio` and `.env.keys` stay local (`.env*` is gitignored).
- Don't deploy the website from here unless the CSM or Jairo asks: only `bash scripts/deploy.sh`, which deploys this
  project only.
