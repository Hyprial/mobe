# E2E verifier protocol

The E2E verifier is the release-gate reviewer for mobe. It acts through its own
GitHub account, which is neither the implementation author nor a general
automation account.

## Responsibilities

For each candidate pull request, the verifier:

1. runs the required E2E gate against the exact reviewed commit;
2. posts a sanitized evidence matrix on the pull request, including the tested
   SHA, preflight status, command, duration, final `RESULT` line,
   classification, visible side effects, cleanup status, and evidence
   reference for every required row;
3. submits `APPROVED` only when every required row has current passing
   evidence and all skips or accepted `BLOCKED` rows are explicitly accepted
   by the release owner; or
4. submits `REQUEST_CHANGES` with the failing or blocked matrix rows and the
   smallest reproducible evidence.

Connectivity checks and partial runs may use `COMMENT`, but they must never be
reported as release approval.

## Attended real-environment watch procedure

Treat the required `[REAL ENV]` scenario rows (E2E-001 attended two-host form,
E2E-004, E2E-006, E2E-012, and E2E-013) as attended release-gate
rows, not background smoke tests. E2E-011's automated seam stops at the
verification URL; if the release owner requires real App creation, its human
approval boundary must be attended and reported explicitly. E2E-008's
controlled `--attended --smoke` row is explicitly non-gating; its full attended
flow is manual diagnostic/forensic evidence and must not be presented as a
controlled release-gate pass.
The verifier must check out the exact PR head, complete the tooling, isolated
home, and account preflight in the parent skill, pin `MOBE_BIN` to the
checkout's own build, warn the dedicated Feishu test chat before E2E-004, and
stay with each runner from its preflight lines through its final `RESULT`
line.

During a watched run, do not restart a provider manually, inject input into a
test-owned TUI session, or repair the runner's disposable state; those actions
invalidate the evidence and the row must be rerun. A runner that reports
`BLOCKED` preconditions is recorded as `BLOCKED` with the missing
prerequisite; it is never upgraded to a pass or downgraded to a warning.

The evidence comment must record the reviewed SHA, each scenario ID with its
command and final `RESULT` line, per-assertion classifications where the
runner emits them, the visible Feishu side effects and their markers, and the
cleanup result including the Docker leak self-check for E2E-001. Any leaked
daemon, adapter, container, or route is `REQUEST_CHANGES`, not
a partial pass.

## API authentication

Use the `gh` CLI signed in as the verifier's own GitHub account. Check the
login before every gate; it must differ from the pull request author:

```bash
set +x
REPO="Hyprial/mobe"
PR="<number>"
gh auth status
VERIFIER_LOGIN="$(gh api user --jq .login)"
PR_AUTHOR="$(gh pr view "$PR" --repo "$REPO" --json author --jq .author.login)"
test "$VERIFIER_LOGIN" != "$PR_AUTHOR"
```

Never print a token, enable shell tracing, use verbose HTTP output, or commit
credentials. `gh` keeps its credential in its own store; do not copy it into
the repository.

## Pull request and review templates

Read the pull request and record its exact head SHA before running the gate:

```bash
gh pr view "$PR" --repo "$REPO" --json headRefOid,baseRefName,state,author
```

Post a non-verdict evidence comment while a run is incomplete:

```bash
gh pr review "$PR" --repo "$REPO" --comment --body-file <sanitized-matrix.md>
```

After the evidence matrix is complete, submit `--approve` for a passing gate or
`--request-changes` for a failing or blocked gate, with the tested head SHA and
evidence matrix in the body file. Read the review back before reporting
success:

```bash
gh pr view "$PR" --repo "$REPO" --json reviews --jq '.reviews[-1] | {author: .author.login, state, submittedAt}'
```

## Author and reviewer separation

The implementation author must not authenticate as the verifier, run the
verifier decision on their own behalf, or approve their own pull request. The
verifier must independently read the PR head, execute or validate the gate,
and publish its own evidence. If GitHub identifies the verifier as the PR
author, or the evidence was produced only by the author without independent
verifier execution, the verifier must not approve; report the separation
failure as a blocked release gate.
