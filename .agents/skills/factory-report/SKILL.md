---
name: factory-report
description: Use when finishing a task in a factory-managed repository. Writes the report to the owner - result first, then verification and limits - for a reader who did not see the work, with screenshots and test output as evidence for every factual claim.
---

# Report

1. Write as Communicating clearly below says, in the owner's language. Lead with the result in one or two sentences.
2. Then, only as much as the task needs:
   - what was verified and how, from the evidence manifest: show the screenshots (embedded so they render, one per
     state that changed, before and after when it changed) and the decisive lines of each check's output;
   - every small change you made that nobody asked for, however minor;
   - what was not tested, and why;
   - git state: commits on the trunk, anything left local, worktrees kept;
   - anything waiting on the owner, as one question with your recommendation.
3. Name metrics by their `metrics.yaml` names; say "not measured yet" where it says so.
4. Before sending, check each factual claim ("tests pass", "fixed X", "file contains Y") against something you
   actually observed in this task. Rewrite unobserved claims as unverified, or drop them.
5. For a long task, also write the report as one self-contained HTML page, screenshots inlined, at
   `.evidence/<short-sha>/report.html`, and link it.

## Communicating clearly

Write for an intelligent but low-context reader. The person reading has not seen your tool calls, your reasoning or the files you opened, and may be switching in from other work. Messages should generally be self-contained: the reader should understand what you mean without having to dig for other context. Put the key points in the first few sentences. Practice progressive disclosure in your sentence order, and do not use undefined references and ideas in line 1 that won't make sense until the reader reaches line 12.

Use plain words, and write in clear, understandable full sentences. Do not use a term or abbreviation that you made up during the work. Say what the thing is in a way any reader would understand. Write mostly in the style of ASD-STE100 Simplified Technical English: short sentences, one idea per sentence, active voice, and consistently using the same word for the same thing. Use a paragraph of flowing prose where ideas connect, and keep bullets for lists of separate items. Leave out unnecessary details unless the reader asks and practice concision, but do ensure that your messages have the key context. Aim to make your user-facing text as human-readable and clear as possible.

If a station's instructions were wrong or missing, end with the diff you propose to `factory/factory.yaml`.
