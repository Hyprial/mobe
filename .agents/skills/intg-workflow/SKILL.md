---
name: intg-workflow
description: Integration-branch development flow (intg/<line> → dev). Use when work must be split across several layers or several agents/workers, or when a line needs its own integration branch. Covers opening the line's integration branch from origin/dev, merging layers into intg/<line> after local gates without waiting for public CI, opening the node pull request to dev only at a milestone / dependency / release cut, and handing it over for the ready comment and the merge keeper. Not for a change that needs no layers; that still goes to dev as one ordinary PR.
---

# Integration-branch workflow (`intg/<line>` → `dev`)

A feature is one **container**, not a set of unrelated PRs. The container is one integration
branch per line, `intg/<line>`, cut from the current `origin/dev`. Everyone working on the line
merges into the container; only the container's owner talks to `dev`, and only at a node.

The architecture review budget in [AGENTS.md](../../../AGENTS.md) applies to each node pull
request: the handwritten diff of the node's range, measured against the node PR's actual base
(dev at the time the node PR is opened). Over the budget the review no longer requires a split
(owner 2026-12-08): the model gets a per-file list and reviews it against the node PR's
`## Architecture` section, so write that section with care instead of stacking one PR per layer
or splitting the line for size. Pin each mechanical replay manifest to the base
SHA the node PR's CI replays against (see the
[PR declaration](../../../docs/design/ast-migration-toolchain-2026-12-03.md#在-pr-中提交机械重放声明)).

## The five rules

1. **Open the container when the plan is agreed, not when the code is written.**
2. **`intg/<line>` owns the line.** Its owner is the line lead, the agent that opened the branch.
   Only that owner merges layers into it.
3. **Layers merge into `intg/<line>`, never into `dev`.** The line lead merges them directly once
   local gates pass, and does not wait for public CI. A layer branch does not need a PR at all; if
   one is opened for the record, its base is `intg/<line>` and it still runs no public CI. (A
   change that needs no layers still goes to `dev` as one ordinary PR.)
4. **A node pull request `intg/<line>` → dev opens only at a key point**, runs the full CI, then
   gets a ready comment, and the merge keeper merges it. The owner never merges their own work.
5. **A container that dies is closed with a reason.** Never silently.

Rule 3 says *merge after local gates*, not *wait for CI on each work branch*. Rule 4 says the
full CI runs *on the node's `intg` head*, not *on each work branch*. Those two distinctions are
the whole point of the container — see "Gates belong to the container" below.

## 1. Open the container

Create the parent discussion and attach native `design` and `impl` sub-issues before merging
any design. Link the separate design PR in its `design` sub-issue and wait for it to land in
`dev` before implementation. Follow [设计先行](../../../CONTRIBUTING.md#设计先行) for exemptions.

```bash
git fetch origin dev
git checkout -b intg/<line> origin/dev
git push -u origin intg/<line>
```

The first layer can be merged and pushed right away; there is no WIP pull request to open and no
placeholder commit to make. A node pull request needs a diff against `dev` to exist, which the
merged layers supply.

**Why open it before the code:** the container is what answers "is this line finished?". Opening
it late means nobody can see the line as a whole, and the first layer starts impersonating the
container.

## 2. Merge layers into the container

```bash
git checkout intg/<line>
git merge --no-ff <layer-branch>
git push origin intg/<line>
```

- One layer branch per work package, split by **kind of change** (identity / storage / CLI /
  transfer …), not by who found the problem.
- Merge a layer only after its **local gates** pass on the layer branch:
  - **Focused tests.** The set is every test file that calls the changed code, found with
    `git grep` for the callers, not chosen by directory. On the pytest command line give either
    files only or a directory only, never both: a directory plus a file inside it collects only
    that file. Record `pytest --collect-only -q <same arguments> | tail -1` and check it against
    the sum of the per-file counts.
  - **Static gates.** `check_structural_limits.py`, `check_module_boundaries.py --base-ref
    <full 40-character base SHA>`, `ruff check`, `check_inline_comments.py --strict`,
    `check_contract_impact.py`.
  - Then run the same static gates once more on the `intg/<line>` head after the merge: a layer
    can be green alone while two merged layers cross a limit (see the table in section 3).
- **Write the evidence into the layer's commit or handoff**: which test files, the collected
  count, the static gates and their results. A red that only exists in a chat message is a
  memory, and the next reader cannot check it.

## 3. Gates belong to the container

Each work package can be green on its own branch while the container is red. Three shapes of that,
all observed:

| Shape | Example | Consequence |
|---|---|---|
| Gate data lives in a file the diff doesn't touch | an identity gate reads a hostname allowlist in another file; the WP's own tree is still consistent | branch green, `intg` head red the moment it lands |
| Two green layers sum past a limit | two layers each keep a file under 1000 lines; merged, it is 1050 | neither layer's own run could see it |
| Gate runner is an aggregator, not a test | `pytest-shard (N)` / `unit` jobs carry different tests under the same name | "same job is red on dev" is not a baseline |

So: **run the local gates once more on the `intg` head after the last merge**, and judge the node's
CI **by test name**, never by job name. A public CI only exists on the node PR, and only PRs whose
base is `dev` or `main` get one: a PR opened against `intg/*` or any feature branch runs no public
CI, produces no architecture review and gets no generated-artifact reproduction, so it is never
evidence for a layer.

## 4. Open the node pull request and hand over

**Before any merge into `dev` (every PR, not only `intg/**` → `dev`):** if the diff adds an override
row to `scripts/ci/actor-turn-waits-baseline.json`, or the architecture-review report or the
`no-new-blocking-waits` status says 「需 owner 确认」, stop and hand the merge to the owner; merge only after
the owner confirms. Every gh operation runs as the same owner account, so no technical check (not even
approve) tells the owner apart from another session: this is a convention, not isolation. Source of
truth: decision [d-waits](../../../docs/reference/decisions.md#d-waits); merge steps in
[the merge procedure](../../../docs/guides/merge-procedure-pr-merge-guard.md#建议的合入动作顺序).

The rest of this section is about the integration container.

A node PR `intg/<line>` → `dev` opens only when one of these holds:

- the line's milestone is complete;
- another line depends on this work;
- it is a release cut.

The body follows [CONTRIBUTING.md「设计先行」](../../../CONTRIBUTING.md#设计先行) (`Issue:`,
`Part-of:`/`Closes:`, `Design-PR:`). The node PR runs the full CI; once `gate` is green on its
latest head it gets a ready comment and the merge keeper merges it (CONTRIBUTING.md「提交与 Pull Request」). Its body carries
the `## Architecture` section (five keys, see the PR template; `contributing-rules` checks it); over the
architecture review budget the review runs against that section and no longer requires a split.
Conditions — all of them:

- every work package's acceptance items are green **on the `intg` head**, and each was red before
  the fix, with the red evidence recorded where the work package is documented;
- the spec's own criteria (not the tests) are satisfied;
- no work package is still marked pending in its work item;
- for a WP that fixes a red already on `dev`, the criterion is **the named red turning green**, not
  "CI has no red" — a red baseline makes "all green" unreachable for that WP;
- the merged artifact is the verified artifact: `merge-base(dev, intg) == dev` so the merge is a
  fast-forward and `merge_commit_sha == intg head`. Otherwise merge-forward first and verify the
  merged head, never the old one.

```bash
gh pr create --repo <owner>/<repo> --base dev --head intg/<line> \
  --title "<type>(<area>): <what>" --body-file <description-file>
# <description-file> starts as a copy of .github/PULL_REQUEST_TEMPLATE.md with every section kept
# then: report it to the coordinator; ready comment, then the merge keeper merges
```

The owner does not merge. Executor and acceptor must be different parties; a self-verified merge is
a self-certified one. If the container's owner *is* a QA member, do not add an exception —
**the verdict is an artifact, and a third party executes the merge**. Who may merge is a permission
question and can be given away; who has looked is an epistemic question and cannot.

PRs already open with green CI are reported as before: they are merged one after
another and the next dev gate validates the batch; if that dev gate is red, bisect inside that
batch. A PR whose CI has not finished does not wait: report it once its local gates pass.

## 5. Merge-time friction (not a routing conflict)

Merging several work packages into one `intg` branch locally queues nothing, but three things
still happen:

1. **No base-freshness gate (removed 2026-11-04).** The `base-freshness` rule used to require
   `origin/<base>` to be an ancestor of an `intg/*` PR, so merging one WP turned every other open WP
   red (N parallel WPs gave N−1 "unexplained" reds). It was removed on Allen's instruction.
   A sibling that is not up to date is not wrong for that reason; merge `intg/<line>` into the layer
   only when the merge itself conflicts or `git merge-tree` says so.
2. **Pushes to `intg/<line>` run no public CI.** `gate.yml` runs on `push` only for `dev` and
   `main`, so a container head is only as verified as the line lead's local gates on that exact
   SHA. → **After the last merge, run the local gates once more on the container head**, and record
   the SHA they ran on (the same action as rule 3).
3. **Real file collisions between sibling WPs.** Two WPs touching one subsystem conflict for real
   (and a conflict resolved by hand can silently loosen an admission — the seam is often a fencing
   boundary). → **Order the merges by the size of the file intersection, largest first.**

## 6. Failure path

If the container is abandoned, say which work packages landed, which did not and why — on the
open node PR, or where the line's plan lives when no node PR was ever opened:

```bash
gh pr comment <node-pr> --repo <owner>/<repo> \
  --body "<which work packages landed, which did not, why>"
```

An abandoned container without a reason gets redone by the next agent, from scratch.

## Pitfalls that cost real time

| Pitfall | What happens | Do instead |
|---|---|---|
| Opening a PR for each layer and waiting for its CI | a PR whose base is `intg/*` or a feature branch runs no public CI, so the wait never ends, or a stale earlier run is read as the result | merge after local gates; public CI belongs to the node PR only |
| Picking focused tests by directory | the directory can miss a caller that lives elsewhere; a directory plus a file inside it on one command line collects only that file | `git grep` the callers, pass files only, and reconcile the collected count |
| Trying to change a PR's base after the fact | a retargeted PR needs a push, or a close and reopen, before `gate` reports on the new base | decide the base before opening; the node PR's base is `dev` |
| Reporting "green" from a branch | CI is a function of `(sha, event)`: the same head can be green on `pull_request` and red on `push`, and a baseline that was red an hour ago can be green now | report **branch + sha + event**, and verify with `git show <sha>:<path>` |
| Reporting "done" from the working tree | a shared checkout is rewritten by whoever checks out next; the reader greps two different contents | report **branch + sha** |
| Merging your own green branch | nobody independent checked it | ready comment, then the merge keeper |
| Big-bang integration | the container accumulates unrelated work and its node PR can only be reviewed against its declaration | one work package per layer, merged as each finishes; a node per milestone, with an `## Architecture` section that covers the whole range |

## What the owner owes the reader

Every claim about the container carries a coordinate:

```
branch   intg/<line>
sha      <full sha of the commit you looked at>
event    push | pull_request          (CI results are not comparable across events; both exist only on dev and main)
file     git show <sha>:<path> | <the check that prints the expected line>
```

"I updated the spec" without branch and sha is not a report; it is a memory.

CI triggers and what the planner selects for each event are described in
[CI integration routing](../../../docs/reference/ci-integration-routing.md).

## Work items

Each work package gets one ordinary document under the org space's `work/`
directory; keep the checklist decidable. `org work ls/show` are read shortcuts.
Get the actual space ID from `mobe org list --json`, then read, edit the
complete text, and write against that exact version:

```sh
mobe org work ls --org "<org>" --json
mobe org work show "<filename>" --org "<org>" --json
mobe org fs read "<space-id>" "work/<filename>" --json
mobe org fs write "<space-id>" "work/<filename>" "<complete updated text>" \
  --expect-version "<version returned by read>" --json
```

Preserve unrelated text and unknown fields; re-read and reconcile on a stale
version. The document's owner, checklist, log and acceptance fields express the
work plan, not access rights or cryptographic approval. Ordinary OrgFS rename
and trash operations apply. No dedicated work writers or local approval
ledger are used. For creation guarantees and conflict/recovery commands, use
`contract/work-items/README.md`; do not infer create-if-absent from CLI `write`.

- A checklist item must be decidable true/false; if it can be done halfway, split it when it is
  created, not afterwards in a log.
- A conjunction ("reads the store **and** writes the event") is one item with two tests, not two
  items — splitting it yields two green ticks while the requirement goes unverified.

## Provenance

The merge-after-local-gates rule and the node-PR rule (rules 3–4, sections 2, 4 and 5) come from
the owner's process change of 2026-12-09. The shapes in the section 3 table and the friction list
were reviewed by `e2e-verifier` at `epoch 1792734600`; every condition in them cites an observed
instance from 2026-10-23 (see PR #1871). The
"executor ≠ acceptor" rule is not a discipline but a description of how I fail: four attribution
errors that night, four caught by the other party, none by me.
