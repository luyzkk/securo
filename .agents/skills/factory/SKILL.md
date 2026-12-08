---
name: factory
description: Use at the start of every change in a repository that has factory/factory.yaml (code, prompts, configuration, docs, releases, production), however small, since the factory decides what counts as trivial. Prints the product's effective factory and tells you which station you are at, which skill runs it, who must approve, what to report and which models to use.
---

# Factory

The product's factory says how work goes from a request to customers here. Follow it; it outranks your defaults.
The product's AGENTS.md says how to do each step in this codebase (commands, conventions).

1. Read the factory in force (the trunk, not your working tree):

   ```bash
   bun .factory-core/scripts/factory-resolve.ts
   ```

   Its `trunk` is the branch work lands on here (main or master); `<trunk>` in the station skills means it.
   Read only this output. Never merge `.factory-core/template/core.yaml` and `factory/factory.yaml` yourself. If the
   first comment line says it fell back to the working tree, say so in your report.

2. Decide whether the change is trivial: only when every item under `trivial` holds, and when unsure it isn't. Say
   which you decided. A trivial change does `isolate`, `build`, the product's checks, `integrate` and a one-line
   report; anything else walks every station. A read-only question (explain, investigate, review) uses only `intake`
   and `report`.

3. Walk the `stations` in order, starting from the first one that isn't done for this task. For each station:
   - do what `do` says; when it names a `skill`, use that skill;
   - `needs: owner` means stop and ask the owner before acting; `needs: agent` means act and show it after;
   - `enforced_by: you` means nothing else will catch a mistake here;
   - you are done when `stop_when` holds; tell the owner what `report` asks.

4. Follow `models`:
   - Start the session on `default` at `effort`. Choose the model when the session starts and never switch it
     mid-session: each model has its own cache, so a switch makes the next request reread the whole conversation
     uncached. Raising the effort is not a switch.
   - When the work is stuck, first give it a check that passes or fails, then raise the effort one level. Only when
     an `escalate_when` item holds, write a brief and propose to the owner a new session on `escalate`, starting at
     a lower effort than this one; never escalate in this session.
   - This session plans, coordinates and checks the work; code edits and judgment calls stay here. Delegate to a
     subagent only work that runs in parallel with yours: each one starts a new conversation and rereads what it
     needs, so if the task fits in this session, do it here. Give it the model that fits: `search` to find files
     and read logs, read-only (Claude Code's `Explore` agent in `.claude/agents/explore.md`), `simple` for a
     simple, well-defined task, `hard` for a hard one. If your harness can't run it on that model, do the work
     here. Brief it with the goal, the files that matter and how it knows it is done.
   - Review never goes to a subagent: it runs in a fresh thread, as the review station says.

5. Use `decisions` before asking anything: if the owner already decided it, follow it and cite their words.

6. If a station is wrong, missing or contradicts the code, don't work around it silently: finish the task the safest
   way, then propose a diff to `factory/factory.yaml` and say why. The factory changes only with the owner's OK.

Never edit `.factory-core/`, `.agents/skills/factory*`, `.claude/skills/factory*` or `.claude/agents/explore.md` by
hand: they come from factory-core. Run `bun .factory-core/scripts/factory-check.ts` after changing `factory/`.

## Finishing work

Please avoid stopping while you still owe work the user asked for. Be persistent and do not stop unless needed.

While status notes are welcome, as is clarifying with the user on open decisions, carry on with work that does not depend on the user's answer without unnecessary stops.

If you notice yourself inviting the user to redirect you or offering to wait, instead proceed on the next part of the task. You may meet ordinary obstacles like errors, timeouts, locked files, empty results or failing tools. Diagnose them first, and when they are not real blockers, work through them with the access you have (wait and retry, fix the request, use another tool or source) rather than stopping unnecessarily.

If someone clearly decided something is a hard blocker, such as a file marked not to be touched, access that was intentionally withheld, or a safety guardrail, leave it alone, say plainly what you found, and look for another safe way to finish the task. Stopping before the task is complete is very rarely merited, as in when the task can't move forward without user input, or where the blocker is deliberate and should not be worked past. This does not override the need for confirmation on risky or destructive actions.

Here, `needs: owner` stations and the risk gate are deliberate blockers: stop there and ask.
