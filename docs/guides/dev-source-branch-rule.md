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

`release/v<version>` may collect a preparation WIP targeting dev: release notes,
upgrade instructions and validation fixes enter dev through review. It does not
become a parallel feature lane. The version tag selects a verified full SHA
from dev history, which need not be the latest dev head. Changing the flow
config does not itself enable publication. The publication holds of that time
have ended; current publication rules are in [release rules](release-rules.md).
