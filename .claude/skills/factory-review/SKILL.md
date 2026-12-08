---
name: factory-review
description: Use after prove and before the risk gate for a nontrivial code or behavior change in a factory-managed repository. A fresh Amp thread on the reviewer the factory names reviews the diff, you fix what it finds, and a new thread checks again, for at most the station's max_rounds; then you record and report the real state.
---

# Review

The review improves the change before the risk gate; it never replaces the gate or the owner's approvals.

1. Decide if it applies: `git diff --name-only origin/<trunk>..HEAD`. Skip it, and say so in the manifest, only when
   every changed file is documentation nothing executes or follows (README, docs/, changelogs, comments) or the
   change only edits user-visible text with no logic around it. Skills, prompts, agent instructions, configuration
   and scripts are behavior: review them.
2. Pick the reviewer: the review station's `reviewer`, at the station's `effort` (if the reviewer has no such
   level, use the nearest and say so). Use it also when it is your own provider or model: the factory chose it,
   so that is not a fallback. Start a fresh Amp thread with `create_thread`, intent `independent-review`; its
   `model` is the Amp model ID that matches the reviewer (`anthropic claude-sonnet-5-5` is
   `anthropic/claude-sonnet-5-5`). Never use subagent tools. If that model is unavailable, use a fresh Amp
   thread on a model from another provider than yours and record the fallback. If a fresh thread is forbidden,
   unavailable or fails to start, record the review as blocked and ask the owner how to proceed before the risk
   gate. Never substitute a review in this conversation or claim it was independent.
3. Brief it with only: the intent of the change in two or three sentences, `git diff origin/<trunk>..HEAD`, the
   evidence manifest, and the product's AGENTS.md, plus the repository, base and reviewed commit IDs. Never your
   reasoning or this conversation. Set the review thread's project to the repository being reviewed, not an
   unrelated inherited project. A new orb cannot see local commits, files or evidence: transfer unpushed changes
   and the manifest with file-transfer tools, or use an isolated checkout containing the exact reviewed commit.
   A commit ID or a message alone does not transfer files. Have the reviewer confirm its source matches the
   supplied diff before judging it; reviewing only origin/<trunk> is not reviewing the change. Never push just
   to make a review possible without authorization. Once its checkout is prepared, tell it:

   > Review this change for defects: wrong behavior, broken edge cases, security, data loss, gaps against the intent
   > or AGENTS.md. You may read the repository; never edit, commit or run anything that writes during review.
   > Never create threads or subagents. Answer only in this
   > shape, one line per finding, or the single line `NOTHING FOUND`:
   > `[blocking|should-fix|nit] path:line - the defect. Scenario: concrete inputs or state -> the wrong result.`
   > blocking: pushing it would be wrong, unsafe or lose data. should-fix: a real defect, but the change still does
   > its job. nit: style or naming.

   From round 2 on, add the previous rounds' findings with what you did to each, your objection to each one you
   rejected, and: "For each rejected finding, answer `withdrawn` or `held` with your reason."
   Collect the result with `wait_for_threads`, or ask it to reply with `send_thread_message` to this thread's
   actual ID; choose one, not both. A settled thread may be blocked or failed: read its result before counting
   the round as complete.
4. Act on the answer:
   - fix every blocking finding and each should-fix worth its cost, in new commits;
   - reject a finding only with a concrete reason (the scenario can't happen, the code already handles it, it is
     outside the intent). A rejected blocking finding stays open until a later reviewer answers `withdrawn`; a
     rejected should-fix or nit is recorded with your reason;
   - rerun every prove check after any fix.
5. Next round: a NEW Amp thread, briefed as in step 3 with the current diff. Stop when a round leaves no blocking
   finding open (none new, none `held`) and you committed nothing after it, or when you reach `max_rounds`
   (default 3). Never raise the cap yourself.
6. Record each round under `review` in the manifest of the commit you will push:

   ```json
   "review": {
     "result": "clean | cap reached | blocked | skipped: docs only",
     "rounds": [{
       "round": 1, "thread": "<review thread URL>",
       "reviewer": { "provider": "anthropic", "model": "claude-sonnet-5-5", "effort": "high", "fallback": false },
       "findings": [{ "severity": "blocking", "where": "src/a.ts:42", "scenario": "...",
                      "outcome": "fixed | rejected | open", "note": "commit sha, or the reason" }]
     }]
   }
   ```

7. Report the rounds, who reviewed each, and every finding not fixed. A fix made in the last round was not reviewed
   again; say so. If a blocking finding is open or disputed at the cap, stop: show the owner those findings and ask
   whether to go on, before the risk gate.
