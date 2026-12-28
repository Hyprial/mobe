# Dev-first PR targeting

Allen, 2026-11-08: completed changes enter `dev` first; releases select a tested
commit from dev history. This replaces the 2026-10-31 release-first source rule.

The machine-readable policy is [`.github/git-flow.json`](../../.github/git-flow.json).
It defines the integration branch, unrestricted PR source names, Draft WIP,
release preparation, candidate identity and track roles.

Feature, fix, docs, ci, hotfix and integration branches may all target `dev`.
WIP PRs remain Draft after retargeting. Review, merge-tree composition, registry
preservation, declarations and required checks still decide whether a PR can
merge; a branch name is not evidence of readiness.

Retired planner (checked 2026-12-21): the `ci-plan.mjs` planner and the
`gate-python.yml` / `gate-gui.yml` workflows that used it belong to the archived
internal CI. No workflow in `.github/workflows/` runs `ci-plan.mjs`, `ci-scope.mjs`
or the `source-branch` command. The current merge gate is
[`gate.yml`](../../.github/workflows/gate.yml); its header comment and
[CI workflows and required checks](../reference/ci-workflows.md) describe what it runs.

During one-time convergence, merge existing release and main history into dev
without dropping their features or fixes. Keep WIP integration lines outside the
candidate. Formal release selection, temporary publication holds and track
writers are defined only in [release rules](release-rules.md).

`release/v<version>` is for product review before release. Cut it from a tested,
GitHub-signed dev commit. Only critical fixes required for this release may be
backported with `cherry-pick -x` after their PR lands in dev. Ship smaller fixes
and improvements in the next version. Leave published branches untouched.

Stable may select the exact reviewed release head under the [release rules](release-rules.md).
Keep tools on dev. Merge the exact candidate back into dev with its ancestry intact
before formal PyPI, desktop or public verification. The flow config cannot publish.
