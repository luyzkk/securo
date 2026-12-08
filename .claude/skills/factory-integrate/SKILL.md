---
name: factory-integrate
description: Use to land proven, risk-reviewed commits on the trunk (main or master) in a factory-managed repository. Rebases on the trunk, reruns the checks, pushes HEAD to it, and reverts first when the trunk is red.
---

# Integrate (trunk-based)

`<trunk>` is the resolved factory's `trunk` (main or master).

1. `git fetch origin && git rebase origin/<trunk>`. Resolve conflicts by understanding both sides; regenerate lockfiles
   instead of merging them by hand. If a conflict changes behavior you can't judge, stop and ask.
2. Rerun the `prove` checks on the rebased commit. Pushing an unchecked rebase is not integrating.
3. Push: `git push origin HEAD:<trunk>`. Never force-push the trunk. If the push is rejected because it moved, go back
   to step 1. If the risk gate refuses it, go to the factory-risk-review skill; never bypass it.
4. If the trunk is red after your push (or was red before), `git revert` the failing change first, naming the failed
   check in the message, then fix forward.

Done when your commits are on `origin/<trunk>`. Integrating deploys nothing: report "integrated, not deployed" unless
the product's factory says otherwise.
