---
description: Write the copy for a client campaign (Short A and Short B plus follow ups), no Octave, on your Claude plan
argument-hint: <client> <campaign name and brief>
---

Write the copy for: $ARGUMENTS

Follow CLAUDE.md. You write everything yourself on the CSM's Claude plan; the script only fetches data, checks and saves.

1. Run `context "<client>" --campaign "<campaign>"`.
2. Confirm the checklist with the CSM in one short message: pain, outcome (a real number), what we do (1 to 5 words), case study (optional), follow ups (1 or 2). Say where each item came from.
3. Read the writing rules and the phrase library, then write Short A, Short B and the follow ups into a copy file. Run `lint` until it passes.
4. Run `example <file>` to fill the copy for one real lead. Show it as that person gets it (who they are, then each subject and body, then the follow ups), and ask "Use A, B or both?"
5. Once the CSM approves, run `save <file> --who "<CSM name>"`, then `doc "<client>" --campaign "<campaign>"`, which opens the copy in their browser with Copy as Markdown.

Done: the copy is saved for the team (it opens in Copy Studio on the website), and the client copy page is open.
