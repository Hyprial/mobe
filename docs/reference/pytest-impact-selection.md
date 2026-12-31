# Pytest impact selection

The public merge gate uses `scripts/ci/pytest_impact.py` to choose tracked test files for pull requests. The selector reads the checked-out two-parent merge commit and compares its first parent with the merge commit. It accepts the pull-request head SHA from `pull_request.head.sha` and the target branch from `pull_request.base.ref`.

Push, schedule, workflow-dispatch, malformed pull-request data, `main`, and `release/**` targets use the complete tracked test set. Any `src/**` change, environment-sensitive script, workflow gate input, test support or fixture input, dependency lock input, or unclassified path also uses the complete set.

Unreferenced `docs/**/*.md` changes map to `tests/tooling/`. A documentation path is referenced when its full path or basename occurs in the runtime corpus. The corpus covers tests, active scripts, contract files, source Python with tokenizer comments removed, `.github`, `pyproject.toml`, and `GLOSSARY.md`. Scan failures use the complete suite.

Pure test changes are selected conservatively. An unreferenced test module may run alone. A helper, fixture, deleted module, referenced module, unsafe dynamic import, unreadable source, or cross-directory dependency expands the selection through the reverse reference closure. Any Python change adds the five cross-repository guard tests. A missing guard uses the complete suite.

The selector enumerates tests with `git ls-files -z` and validates every returned path as a regular non-symlink file. `--plan-only` prints the plan. `--emit-shard K/N --out PATH --meta PATH` writes one path per line and a controlled metadata file. Selected plans of 16 files or fewer place all files in shard 1. By default, larger selected plans and full plans use zero-based round-robin assignment with `i % N == K - 1`.

The gate validates metadata before reading it, independently counts tracked tests for full plans, rejects empty full shards, and accepts an empty selected shard only when the plan has at least one and at most 16 tests and the shard index is at least 2. Such a shard prints `PYTEST_SHARD_EMPTY` and exits successfully. Metadata contains exactly six controlled keys, positive decimal plan and shard indexes, a non-negative decimal shard count, and a 64-character lowercase SHA-256 digest.

S7 has a read-only replay entrypoint for a fixed selector snapshot and commit cohort. Run `uv run --no-project --python 3.12 python scripts/ci/replay_pytest_selector.py` from the repository root. The cohort is stored in `scripts/ci/pytest-selector-cohort.json`, and each commit's changed paths are passed to `plan_paths`, the same final path selector used after the pull-request merge comparison. The replay extracts snapshot `22eb4003760a4af0cac43db5030c7dc8cb748921` into a temporary directory, emits commit-level reasons and selected counts plus cohort summaries, and never reads the removed `scripts/ci/pytest-durations.json` file.

## Linux Gate scheduling

Only the Linux Gate adds `--gate-record PATH --balance-full`. The selector finishes first. For a full four-shard plan the scheduler reads the regular Git blob `scripts/ci/pytest-shard-weights.json` at HEAD. It ignores deleted tests and estimates a new test file from the median for its directory, then the global median, rounding half milliseconds up. It places the most expensive files first, breaking ties by UTF-8 path bytes. Each file goes to the lightest shard with room, then the one with fewer files, then the lowest index. Shard K still receives `(N + 4 - K) // 4` files.

`PLAN_DIGEST` still covers the sorted selection. The separate record contains the schedule stamp and the SHA-256 of the exact file list for this shard. The stamp includes the mode, snapshot version and blob SHA-256 (or `roundrobin:none`), and a SHA-256 over the compact JSON array of all four ordered path arrays. `PYTEST_SCHEDULE` logs the stamp, estimated totals in milliseconds and number of unknown files. The run step checks the metadata and record against the selection step's digest, verifies the file bytes and matrix index, and prints `PYTEST_EXECUTION`. Only a weighted stamp adds `--no-loadscope-reorder` to the four-worker loadfile invocation. The required Gate checks all five job results and requires four matching, well-formed stamps, including for empty selected shards and skips.

A missing, non-regular, malformed, unsupported or entirely stale snapshot produces a warning and round robin. A Git read error or corrupted execution input fails the job. To roll back scheduling, remove only `--balance-full` from Gate and update its opt-in test. Keep the record and cross-shard check. The original selector API, Nightly, Windows and release workflows use no weights.

### Reproduce or refresh the snapshot

Use an ignored private directory. The optional `--collect` downloads metadata, path indexes and JUnit archives through the authenticated `gh` CLI. Use it only on the first run while artifacts are available. Without it both commands work offline. Run from the repository root. Only the reviewed JSON snapshot belongs in Git.

```sh
uv run --no-project --python 3.12 python scripts/ci/pytest_shard_history.py \
  .venv/shard-history 52883410283 52885674480 52888258828 52889815269 52890841116 \
  --collect --out .venv/shard-history/reproduced.json
git show HEAD:scripts/ci/pytest-shard-weights.json | cmp - .venv/shard-history/reproduced.json
uv run --no-project --python 3.12 python -m scripts.ci.replay_pytest_shards \
  .venv/shard-history 52902996998 52903236774 52907549591 52907685694 52908238828 52919308400 --collect
```

For an update, review five complete successful first attempts with the same configuration and four verified artifacts each. Recheck the module with no cases in `EMPTY_MODULES` against the tested tree. Review the generated diff against the prior snapshot and submit a normal PR. Evaluate drift weekly before deciding on a refresh. The replay command scores separate historical round-robin runs against the committed snapshot. It reports seconds, preserving observed setup, queue and cleanup offsets. The last two columns sum the four test steps only. See the [design and acceptance criteria](../design/pytest-shard-balance-2026-12-31.md) for the limits of this estimate.
