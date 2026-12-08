---
name: factory-risk-review
description: Use before pushing to the trunk (main or master) in a factory-managed repository. Runs the risk gate, produces the evidence each touched risk area asks for, and gets the owner's OK before recording the approval trailer.
---

# Risk review

Comes after the `review` station: bring its record from the evidence manifest, and show the owner any finding it left
open.

1. Run the gate on what you will push:

   ```bash
   bun .factory-core/scripts/risk-check.ts origin/<trunk> HEAD
   ```

   "no risk area touched" means continue to integrate. The gate is a floor, not the whole review: a change that
   alters customer-facing behavior, money, data or security still goes to the owner even when no area matches.
2. For each area it names, gather the `evidence` the area asks for. If `risk_evidence.<area>.skill` exists in the
   factory, run that skill to produce it.
3. Show the owner the diff (or its summary with the risky hunks), the evidence, and what changes for customers.
   Ask for an OK to that diff. Approval for an earlier diff, another area or another task does not count.
4. Only after the owner's OK, record it on the last commit you will push (HEAD):

   ```bash
   git commit --amend --trailer "Risk-approved: <area>, <area> (<owner>)"
   ```

   `<owner>` is risk.yaml's `owner`, spelled exactly. If the diff changes after the OK, ask again: the gate counts an
   approval only for changes made up to the commit that carries it.

Never add the trailer on your own, never push with `--no-verify`, and never edit `factory/risk.yaml` to make a
change pass: that edit is itself in the `factory` area.
