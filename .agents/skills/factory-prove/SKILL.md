---
name: factory-prove
description: Use after building a change in a factory-managed repository and before integrating it. Runs the product's checks and records evidence proportional to the change, including before/after proof for changed behavior, in an evidence manifest.
---

# Prove

1. Read the `prove` station (from `factory-resolve.ts`): `checks` are the commands, `when_relevant` says when a check
   applies, `not_proof_of` says what a passing check does not prove, and `howto` says how to run them. Run every
   command in `checks`, plus each check `when_relevant` says applies to your change, on the commit you will push.
   A failing check caused by your change is yours to fix; one that fails on origin/<trunk> too is reported, not hidden.
2. Choose evidence by what changed:
   - behavior: show it failing before the fix and passing after (test output, a measured number, a screenshot pair);
   - UI: record the affected flow before and after at desktop and narrow widths with the `factory-ui-evidence`
     skill, and reference its `ui/` entry;
   - anything else a user can see (a page, a message, a CLI's output): a screenshot or the captured output after
     the change, and before it when it changed;
   - documentation only: links and runnable examples checked; no runtime evidence;
   - anything you could not run (another platform, a paid call, production), and anything in `not_proof_of` you
     didn't exercise for real: name it as not tested.
3. Write `.evidence/<short-sha>/manifest.json` in your worktree (never committed unless the product says so):

   ```json
   {
     "commit": "<full sha>",
     "checks": [{ "command": "bun test", "result": "pass", "summary": "212 pass, 0 fail",
                  "output": "the decisive lines, copied as printed" }],
     "evidence": [{ "claim": "export keeps EXIF", "how": "before/after test", "result": "fail -> pass", "files": [] },
                  { "claim": "selecting shows the toolbar", "how": "recorded UI flow (ui-evidence before/after)",
                    "result": "fail -> pass", "files": [".evidence/abc1234/ui/manifest.json", "..."] }],
     "not_tested": ["Windows packaged build"]
   }
   ```

4. Done when every check passes on the rebased commit and each claim you will make has a line in the manifest.

Next is the `review` station (factory-review skill), when the resolved factory has it; it adds its rounds to this manifest.
