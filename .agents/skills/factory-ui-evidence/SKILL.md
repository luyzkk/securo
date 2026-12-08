---
name: factory-ui-evidence
description: Use at the prove station when a change alters what a user sees or does in a browser UI (a flow, a layout, a control). Records the agent driving the affected flow, with each step and check on screen, before the fix and after it, at desktop and narrow widths, into videos the evidence manifest references.
---

# UI evidence

The recording is the proof the owner watches: your own run of the flow, every step captioned and every check marked
pass or fail. It records the product's running app with the product's own Playwright.

1. Write a flow for the change, the shortest one a user would take to reach it, in your worktree outside the
   product's code (for example `.evidence/flows/<name>.yaml`; `.evidence/` is never committed):

   ```yaml
   name: select an uploaded image
   claim: selecting an image shows its toolbar
   start: /
   steps:
     - step: Create a project
       click: role=button[name="New project"]
       check: { url: /projects/ }
     - step: Upload an image
       upload: { into: "input[type=file]", files: [room.png] }
       check: { count: { of: "[data-testid=image-node]", is: 1 } }
     - step: Select it
       click: "[data-testid=image-node]"
       check: { visible: "[data-testid=image-toolbar]" }
   ```

   One action per step (`goto`, `click`, `hover`, `fill`, `press`, `upload`, `wait`) and a check where the claim
   shows (`url`, `visible`, `hidden`, `text`, `count`). The header of `.factory-core/scripts/ui-evidence.ts` lists
   every field; `upload` paths are relative to the flow file. Selectors are Playwright selectors; prefer roles and
   test ids. What is broken goes in a check, never in an action: a missing button is `check: { visible: ... }`, so
   the before run fails at a check, not at an error.

2. Commit the change, then start the app twice on free ports, with throwaway data and fake providers (the product's
   AGENTS.md says how): the unfixed app from a second detached worktree at origin/<trunk>, and yours.

3. Record from your worktree:

   ```bash
   bun .factory-core/scripts/ui-evidence.ts .evidence/flows/<name>.yaml --url http://127.0.0.1:<old-port> --phase before
   bun .factory-core/scripts/ui-evidence.ts .evidence/flows/<name>.yaml --url http://127.0.0.1:<new-port> --phase after
   ```

   Each run records desktop (1440×900) and narrow (390×844) by default and writes to `.evidence/<short-sha>/ui/`.
   `before` exits 0 only when a check fails, `after` only when every check passes; any other exit is a broken flow,
   app or setup, so fix that and record again. Skip `before` when the flow didn't exist before (a new screen) and
   say so. If Playwright, a browser or its ffmpeg is missing, the script names the command; run it in the product,
   never in factory-core.

4. Watch both videos, or at least open the screenshot at each check, and confirm they show what the manifest says.
   A passing check on a screen that looks wrong is a failure: tighten the check and record again.

5. Copy the entry the `after` run prints into `evidence` in `.evidence/<short-sha>/manifest.json`. After a rebase,
   record again under the new sha. Stop both servers and remove the second worktree.

Done when the manifest's `ui/` entry reads `fail -> pass` (or `pass`, with the reason there is no before) at both
widths, and you have looked at the recordings.
