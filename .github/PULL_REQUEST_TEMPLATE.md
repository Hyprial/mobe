<!-- Required first line: replace <URI> with the submitting agent's URI. The
     first non-empty line after this comment (and the BOM/whitespace) must be
     `Submitted-by: agent:<URI>`; the PR author account can be shared, so
     the body is the only place the submitting agent's identity can live.
     scripts/ci/check_pr_hygiene.py submitted-by enforces this: a PR created
     after the transition cutoff fails with `missing` or
     `present-but-not-first-line`, whichever applies. -->
Submitted-by: agent:<URI>

<!-- Declaration lines are matched per line, so they follow this comment fine.
     The rules live in CONTRIBUTING.md「提交与 Pull Request」.
     Skill-Impact (CLI or skill changes; a reminder, never red), exactly one of:
         Skill-Impact: updated
         Skill-Impact: not-needed: <reason>
     Contract-Impact (blocking check in contributing-rules), only when published
     field semantics change without a same-PR `contract/` sync:
         Contract-Impact: <why this release is safe>
     Changelog (a reminder, never red): a user-facing change adds a fragment under
     docs/changelog/next/ (see docs/changelog/README.md); when a product path changed but no line is needed:
         Changelog: not-needed: <reason> -->

## Summary

<!-- What changed, and why? -->

## Evidence

<!-- Verification commands and their results. Separate measured results from
     inference and unverified assumptions; write UNKNOWN or BLOCKED for what was not run. -->

## Architecture

<!-- Required when the architecture review reads this PR: it changes src/mobe/,
     a declared generated output or scripts/ci/architecture-review-generated.json,
     or the body has an /architecture-review replay declaration.
     scripts/ci/check_pr_hygiene.py architecture-section (contributing-rules) checks that
     each key below has a value; write 无 when it does not apply. Over the
     review budget the model reviews against this section instead of the diff.
     Editing the body reruns contributing-rules only. -->

- 模块与公共面：
- 边界账本：
- 生成物：
- 契约影响：
- actor turn 等待：

## Checklist

- [ ] Production issue fixes include a regression test with red-to-green evidence.
- [ ] Measured facts and inference are clearly separated.
- [ ] Broad `except` blocks were audited; retained cases are explicitly justified.
- [ ] Windows portability: no new platform branch (`os.name`/`sys.platform`/`platform.system()`),
      Windows-only API (`msvcrt`/`winreg`/`subprocess.CREATE_*`/`ctypes.windll`), or explicit
      platform-refusal `raise` outside `kernel/impl/manysys/**` (`scripts/ci/check_windows_portability.py`
      W015/W019/W021, AST). Use writable handles for file synchronization (W022, AST).
      No handwritten local IPC (`AF_UNIX` in any spelling, asyncio/socketserver unix
      endpoints, `connect_named_pipe`/`listen_named_pipe`, `win32pipe`) outside the seam — use
      `mobe.kernel.listen_local_ipc` / `connect_local_ipc` (W020, AST, no baseline); no file deleted
      or replaced (`unlink`/`os.replace`) while a child process may still have it open (W017, checklist);
      a spawned process is identified by a launch nonce, never by `Popen.pid` (W018, checklist).

<!-- For dev, copy the lines below OUTSIDE this comment with real numbers.
     Target one design or impl sub-issue, never its parent. Replace Part-of with
     Closes only on the final PR for that same issue. Omit Design-PR when exempt.
     See CONTRIBUTING.md#设计先行 for plain issues and release preparation.
     Design-PR: #<n>
     Issue: #<m>
     Part-of: #<m>
-->
