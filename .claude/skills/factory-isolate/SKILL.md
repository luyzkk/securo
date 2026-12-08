---
name: factory-isolate
description: Use before editing files in a factory-managed repository. Puts your work in a detached git worktree at the latest origin/<trunk> (trunk-based, no branches) without touching other agents' checkouts.
---

# Isolate (trunk-based)

The `pre-commit` hook refuses commits in the repository's main checkout, so this is not optional.
Work lands on the trunk: `<trunk>` is the resolved factory's `trunk` (main or master). Branches are not used, except where the product's factory names an exception. When it sets `enforce_trunk: true`, the `pre-push` hook refuses pushing anything but the trunk and tags.

1. If this task already has a worktree of yours, reuse it. Never edit a checkout another agent or the owner is
   using, and never discard someone else's uncommitted work.
2. Otherwise:

   ```bash
   git fetch origin
   git worktree add --detach ../<repo>-<task-slug> origin/<trunk>
   ```

3. Check that it is clean (`git status --short` prints nothing) and that `git config core.hooksPath` is `.githooks`
   (set it if not: without it the risk gate doesn't run).
4. Before starting a server, check that the port is free and that it answers your process. Worktrees share
   databases and ports.

When the task ends and your commits are on `origin/<trunk>`, remove the worktree with `git worktree remove <path>`
(never `--force`). Keep it if it holds uncommitted work or unpushed commits, and say so in the report.
