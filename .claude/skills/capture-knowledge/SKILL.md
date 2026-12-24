---
name: capture-knowledge
description: Check whether a change is reflected in the repo's knowledge, and record what is still missing for the next agent, including the plan that was worked from and the lessons that were costly to learn. Use when asked if there is repo knowledge to record, whether the docs reflect a change, what gotchas a new agent should know, or to wrap up a plan, before or after merging work that introduced a new pattern, control or trap.
---

# Capture what a change taught

Answer two questions: would a new agent **find, understand and apply** this, and what did the work teach that the repo does not say yet?
Where a fact belongs is defined in `docs/README.md` (*Words we use for context*): one home, in the narrowest tier that loads when needed.

1. **Read what is already recorded.** `git fetch`, then search `origin/main`, not your checkout. Never record a fact twice.
2. **Memorialize the plan, if there was one**: a plan doc, an issue, a task brief, or only the conversation. Keep what was chosen and why,
   what was rejected and why, and what is left. Move each part into the existing file that owns it, and create a new one only where none
   does. A plan doc in `docs/` is retired as `docs/README.md` (*Retiring a finished plan*) says.
3. **Think hard about what was expensive to learn**, and summarize it so the next agent does not pay again. Go back through the work for a
   belief that turned out wrong, a step that took several attempts, a fact only a live test could settle, a doc that misled, an assumption
   that had gone stale. Write the short version that would have saved the time (symptom, cause, what to do), costliest first.
4. **Walk the new agent's path.** Start where someone making the next such change would start: the area's `AGENTS.md`, the `docs/README.md`
   row, the onboarding doc or runbook, the scaffold task, the comment beside the setting they would edit. Does each lead to the change?
   Does any say the opposite?
5. **Look for these:**
   - a statement the change made false ("the only", "none yet", "does not need"), including in docs about *other* apps
   - a command or method that was proven here and exists only in the PR or the conversation
   - a fact that stops a wrong next step (why one address is enough, why a port differs from the Service's)
   - an open follow-up the doc mentions with no issue to point at
6. **Check before writing.** Confirm "it works" against the live cluster, read-only. Date live claims. Say what is still untested.
7. **Leave out** one-off test results, unreviewed drafts (the PR or an issue holds those), the blow-by-blow of the session (keep the
   decision and the lesson), and quirks of one machine (local memory). The repo is public: do not spell out a hole that is still open.
8. **Report, then ask.** A table of *what*, *where* and *why it matters*; if there is nothing, say so. Write only on a yes, in its own
   docs PR rather than the branch that has already merged.
