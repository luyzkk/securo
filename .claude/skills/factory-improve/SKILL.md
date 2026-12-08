---
name: factory-improve
description: Use for the scheduled factory review of a factory-managed product, or when asked to improve its factory. Reads what happened since the last review and proposes at most three diffs to factory/, applied only with the owner's OK.
---

# Improve the factory

1. Collect what happened since the previous review (default: the last 7 days):
   - `bun .factory-core/scripts/factory-check.ts` (errors and stale entries);
   - risk-gate stops: `<git common dir>/risk-check.log`, and approvals: `git log --since=<date> --format=%B origin/<trunk> | grep Risk-approved`;
   - reverts and red-trunk fixes: `git log --since=<date> --oneline origin/<trunk> | grep -i revert`;
   - `bun .factory-core/scripts/risk-check.ts --history <date>` (how often areas fire);
     `<trunk>` is the resolved factory's `trunk` (main or master);
   - the agent sessions or traces the product records, when it does, looking for repeated failures: the same command
     guessed several times, the same question asked again, the same check forgotten.
2. Find patterns, not incidents: something that happened twice or cost the owner's time.
3. Propose at most three diffs to `factory/factory.yaml`, `factory/risk.yaml`, `factory/metrics.yaml` or a product
   skill. Each with: the evidence (dates, commits, counts), the diff, and what it would have changed.
   If the fix belongs in every product (a core station or skill), propose it to factory-core instead.
4. Never apply them yourself: the `factory` risk area needs the owner's OK. After the OK, commit locally, add
   the trailer, run factory-check, and integrate.

Nothing to propose is a valid outcome: say what you checked.
