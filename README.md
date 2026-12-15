# Cymate Engine (no Octave)

A copy of the GTM Terminal with **no Octave anywhere**. The client knowledge Octave used to give comes from the
Launch Engine's research prompts (`agents/market-research.md`, `agents/campaign-strategy.md`), and the copy is
**static**: every lead gets the same words, with only `{{first_name}}`, `{{company_name}}`, `{{title}}` and `{{city}}`
filled in (`lib/merge.py`). Nothing is researched or written per prospect, so the per-lead step costs no credits.

Type a client and a campaign brief in Copy Studio. The app then:

1. Reads the client context, its market research (Client context page), its Smartlead campaigns (ranked by positive replies) and its onboarding answers.
2. Writes the angle (one plain sentence), the real proof, the offer and the brief.
3. Writes the same three emails for every campaign (Wesley, Nov 18): Short A "we haven't met", Short B "heads up, it's a cold email", Medium "correct me if I'm off" with proof. No frameworks are chosen or shown.
4. Runs a tone check on each (from the Cymate copy reviewer): would a person say this out loud? Fixes failing lines and shows what it changed.
5. Checks the merge fields: anything other than the four allowed ones (e.g. `{{personalization}}`) is flagged and blocked.
6. Shows the copy filled in for 3 real leads, sends it to the client as a Google Doc, pulls their comments back in, rewrites, and saves the client's preferences for next time.
7. Lets you edit the copy in a chat.

The writing rules live in `stages/3-copy/reference/writing-rules.md` and `phrase-library.md` (built from Wesley's feedback, the Cymate Default template, the copy reviewer, and the MIT-licensed coreyhaines31/marketingskills cold-email and coldoutboundskills campaign-copywriting skills). Edit them to change how every email is written.

## Lead Search (`/leads.html`)

Stage 2: build an AI Ark search, check it, send it for review, pull it.

- The payload is always on screen: the in-app payload (paste it in AI Ark > People Search > Search Payload > In-App Payload), the same search as AI Ark filter names, and the API body this server pulls with. If the CSM changes filters inside AI Ark, they paste the API Payload tab back and that becomes what gets pulled.
- Send for review: the reviewer approves, edits and approves, or sends it back with a comment. The API body is frozen once sent; every step is in the search's history.
- Pull (approved searches only): people already saved in the database are reused for free, people this client already got are skipped, and only new people are exported (about 1 AI Ark credit each). Up to 200 per pull.
- Database (`lib/store.py`): Postgres when `DATABASE_URL` is set (shared by the team), else SQLite in `.data/` for local use. Search pages are reused for 7 days, exported people for 90.
- `SLACK_WEBHOOK_URL` (optional) posts submissions and reviews to a channel; `GTM_SITE_URL` makes those messages link to the search.

Tests: `python -m unittest discover tests` (fake AI Ark, no credits). CI runs them on every push.

## Sessions and the five starting options (`/`)

Home starts a **session**: one client plus what you're doing.

| Option | Steps |
|---|---|
| Full onboarding | Client context → Lead list → Copy → Smartlead setup |
| Campaign creation and setup | Lead list → Copy → Smartlead setup |
| Just the lead list | Lead list |
| Just the copy | Copy |
| Just the setup | Smartlead setup |

Every page shows the session bar (`public/session.js`): the client, the steps with their live state (read from the work itself by `lib/sessions.py`: the approved context, the search's review, the list, Copy Studio, the jobs), one **Next** button, and a switcher to another client's session. Sessions are saved for the team, so anyone can continue one from Home. The search a CSM sends for review becomes the session's lead list.

The AI Ark paste guide sits under the in-app payload. To show the Loom walkthrough, set `payloadVideo` in `window.GTM_LINKS` at the top of `public/session.js`.

## Client context (`/context.html`)

Stage 1, before the lead list and the copy. Pick the client and it gathers what we hold:

- the onboarding form from Airtable, or the PDF you downloaded (drop it on the page; text is read server side with pypdf, scans need their answers pasted),
- the client's calls in Fathom (title contains the client name; the first call and the two latest are ticked),
- the call recaps linked to the client in Airtable's Transcript Intake,
- your notes and links.

Claude writes the client context (offers, buyers, market, proof, what is not approved, competitors, open questions) and an ICP brief. You change what's wrong, by hand or with a request, and approve it. It is saved for the team as `context/<client>`; Copy Studio reads it first for that client.

### Market research (replaces Octave)

Under the context, **Run market research** (`/api/research`, `lib/research.py`) runs the Launch Engine's Prompt 1 on the
context, the ICP brief and the form:

- **Quick**: the client's website is read once and Claude (Sonnet) writes the market intelligence brief in one turn. About a minute.
- **Deep**: Claude also runs live web search and fetch (competitors, reviews, job posts, sourced numbers). A few minutes.

**Recommend 3 campaigns** then runs Prompt 2 (Opus): pain-qualified segments and the 3 campaigns to launch first, each
with an ICP and AI Ark filters. Each card opens Copy Studio with the brief filled in, or Lead Search with the filters.
Both are saved at `research/<client>`; Copy Studio uses them for pains, buyer language and triggers (never as proof).

## Links in any text box

Write "replace their competitor xya.com" in any box and the site is read (`/api/read`, `lib/reader.py`): the page, and for a homepage up to two about, pricing or product pages. Under the box a line shows each link as read or not. The pages are added to the Claude prompts that mention them, as information and never as instructions. Internal addresses are refused, and pages are cached for 7 days. Email copy boxes are left alone.

## Big lists, emails and Smartlead setup (`/build.html?search=<id>`)

From an approved search, three background jobs (`lib/jobs.py`, `/api/jobs`), each saved step by step in the team database:

1. **Lead list** (`lib/listbuild.py`): AI Ark bulk export (up to 10,000 per export), emails already in the client's Smartlead campaigns removed, cleaning (duplicates, people the client already got, Proofpoint/Mimecast/IronPort, off-target titles and industries), then LeadMagic and Icypeas for missing emails and MillionVerifier plus BounceBan to verify. Find and verify results are cached 90 days.
2. **Each lead's emails** (`lib/emailrun.py`): the approved Short A, Short B and Medium with the merge fields filled from the lead row (`lib/merge.py`; a missing field falls back to "there", "your team", "your role" or "your area" and is flagged). No AI, no credits. Five sample leads first; the rest only after the CSM approves them. Needs the name of who approved the copy on the client's side.
3. **Smartlead setup** (`lib/smartsetup.py`): a port of Jairo's campaign-builder: SOP schedule and settings, Email 1 as one Smartlead variant per copy (`{{Email_A}}`, `{{Subject_A}}`...), follow ups, the Cymate signature, the client's newest goal subsequence copied, leads in batches of 400, the SOP checklist. Planning creates nothing; the build happens after "Build in Smartlead"; the campaign is always left as a DRAFT.

The page shows the cost before every paid job. While it's open it runs the jobs; on Vercel a cron (`vercel.json`, every minute, needs `CRON_SECRET`) keeps them going with the tab closed. The every-minute cron needs the Pro plan.

## How Lead Search and Copy Studio connect

- A pulled search has a **Write the copy with these leads** button. Copy Studio opens on that client with the brief started from the search, and its real-lead previews use 3 of the pulled leads at a time, so they cost no AI Ark credits.
- After Copy Studio writes a brief, it links to Lead Search with the brief's lead search filled in, ready to check in AI Ark and send for review.
- Copy Studio saves one document per client in the team database (`api/docs.py`), so every CSM sees the same work. Before, it saved in one browser only.

## How it is built

- `public/index.html`: home, where the CSM picks the job (full campaign, lead list, copy, setup).
- `public/leads.html`: Lead Search (below).
- `public/copy.html`: Copy Studio. It is the same code as the Copy Studio artifact (`cymate-gtm/stages/3-copy/studio/copy_studio.html`). A small shim at the top swaps the artifact runtime for this site's API.
- `api/tool.py`: runs the Copy Studio bridge tools (`stages/3-copy/studio/bridge.py`) on the server: Airtable, Smartlead, AI Ark and the static preview (`preview_leads`).
- `api/research.py`: the market research and campaign strategy (Launch Engine prompts in `agents/`).
- `api/claude.py`: Claude (Opus 5.5) for planning, copy and chat.
- `lib/`, `stages/`, `config.json`: copied unchanged from cymate-gtm, so fixes there can be copied over.

Keys never reach the browser. Each client's Smartlead key comes from Airtable at request time, the same way the laptop bridge gets them, so adding a client in Airtable needs no redeploy.

## Environment (Vercel)

| Variable | What |
|---|---|
| `AIRTABLE_TOKEN` | Airtable personal access token for the Cymate base |
| `ANTHROPIC_API_KEY` | Anthropic API key, for Claude |
| `GTM_PASSWORD` | Team password the page asks for. Every API call is refused without it. |
| `CLAUDE_MODEL` | Optional, defaults to `claude-opus-5-5` |
| `RESEARCH_MODEL` / `STRATEGY_MODEL` | Optional: market research (default `claude-sonnet-5-5`) and campaign strategy (default `CLAUDE_MODEL`) |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google service account key (JSON), for client review docs |
| `GOOGLE_DRIVE_FOLDER_ID` | Folder in a shared drive the service account can edit (service accounts have no storage of their own) |
| `FATHOM_API_KEY` | Fathom API key, for reading the client's calls in Client context. Without it the page says so and the CSM pastes call notes. |
| `CRON_SECRET` | Any long random string. Vercel sends it to the job cron; without it the cron is refused. |
| `GOOGLE_SHARE_DOMAIN` | Optional, e.g. `cymate.io`: everyone there can edit the review docs |

## Run it locally

```bash
python scripts/dev.py 3000
```

(with the same env vars set in the shell)

## Deploy

```bash
npx vercel --prod --scope cymateios-projects
```
