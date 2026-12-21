# Critic report: IdentityPort (commit b791fe38518 on base 9c5f0f61226)

**Overall verdict: SOUND.** No blocking findings, two non-blocking notes. LibCST manifest replay is BLOCKED (not run).

Paths are repo-relative. `catalog/` = `src/mobe/core/edge/api/request_catalog/`. `services.py` = `src/mobe/core/app/application/wiring/services.py`.

## 1. Behaviour and authorization: PASS

- **Admission unchanged.** `catalog/registry.py:489-492` still attaches `preauthorize=owner_device.admit` to all eight local-operator methods: approve, status, registerLocal, pairing propose/confirm/join, receiver vote/select. The registry and `ipc/router.py` are not in the diff.
- **Order unchanged.** `registry.py:268-272` runs preauthorize before schema validation, the user-agent refusal and the handler.
- **Snapshot.** I dumped all 277 registry bindings (handler, bound partial arguments, preauthorize, spec) from base and head source: byte-identical.
- **Out of scope of admission, as at base.** `identity.whoami` and the declaration-only `user.device.list` have no `admit` hook.
- **Origin forwarded.** `catalog/identity/binding/device.py:118` passes `trusted_message_origin` to `admit_owner_device`; `services.py:171-172` still calls `_require_local_operator` with the same message.
- **Other details kept.** `dict(params)` for whoami (`binding/__init__.py:19`), `refresh_after_write=mutates` (`device.py:128`), and the pairing/receiver actions and producer bodies (only the `def` lines changed).
- **No new authorization surface.** `router.py:284-334` dispatches only on declared names in `METHOD_REGISTRY`; `registry.py` `invoke` looks up a dict. None of the new names checked (whoami, admit, pairing) is a registered method. The mobile path also goes through `invoke` without an origin (`catalog/mobile/admission.py:628`), so `admit` refuses it. In `src/mobe`, the non-literal `getattr` calls on an `app`/`owner` receiver use module constants (`wake.py:109`, `grant_roots/__init__.py:33`, `teleport/wiring/source.py:234`) or the state-persistence owner (`state_persistence/ports.py:508`), not a request-supplied name. This was a text search, not a data-flow proof.
- The producers `owner_device_pairing`, `owner_device_receiver` and `local_owner_device_state` do not check admission themselves. That was already true under the private names; in-process callers must still go through the registry.

Mutation checks in a scratch copy (control: 92 passed):

| Mutation | Result |
| --- | --- |
| Remove `admit` from the registry | 18 failed |
| Hard-code origin to `"ipc"` in `admit` | 9 failed |
| Hard-code `refresh_after_write=True` | 1 failed (existing status test) |
| Drop the whoami params copy | 1 failed (new conformance test) |
| Point the two monkeypatches at the old names | 2 failed with AttributeError |

## 2. Name collisions: PASS

Each new name is defined by exactly one class in the `DaemonApplication` MRO (`_StatusViewsMixin` or `_WiringServicesMixin`); the old names by none. No class in the MRO defines `__getattr__`. None of the new names appears anywhere in the base tree, so they cannot shadow an instance attribute either. They also differ from the module functions `owner_pairing` and `owner_receiver` that the producers import (`services.py:202,210`).

## 3. Missed references: PASS

Outside `docs/notes`, the old names remain only in the conformance test, which asserts they are gone (`test_identity_port_conformance.py:19-23`, `:47`). `_local_owner_receiver` and `compose_owner_receiver` are different symbols and correctly untouched. Both monkeypatches (`test_device_operator.py:338,405`) dropped `raising=False`, so a stale name now fails loudly.

## 4. `from __future__ import annotations`: PASS

Handler annotations become strings. Nothing reads them at runtime: `get_type_hints`, `inspect.signature` and `__annotations__` have no uses in `core/edge/api`, `kernel`, `core/app/golden` or `scripts/ci`. They still resolve with `get_type_hints` on all five handlers. The new `ports` import causes no cycle: the application and registry import cleanly.

## 5. Repo rules: PASS

- Exit 0: structural limits, module boundaries with the full base SHA, inline comments `--strict`. Ruff passes.
- Application-port check: PASS, 112 entries (117 at base). The ledger diff is five deletions; no checker or workflow file changed.
- No personal data or home paths in added lines.
- Focused tests: 129 passed (ports, user devices, resident metadata, generated ledger).
- The conformance test is meaningful: it checks producer identity, absence of old names, argument forwarding and the params copy.

## 6. A1-A8

| Rule | Verdict | Evidence |
| --- | --- | --- |
| A1 Domain to Contract | PASS | No domain file changed. |
| A2 No Provider Leakage | PASS | `ports/identity.py` imports only `collections.abc` and `typing`. |
| A3 No Harness Leakage | PASS | No harness import or type added. |
| A4 Port Implementation | PASS | Edge owns the Protocol; the app satisfies it structurally, and edge gains no app import. |
| A5 PAC Isolation | PASS | No PAC code touched. |
| A6 Graph Ownership | PASS | Producer bodies and storage access unchanged. |
| A7 Composition Root | PASS | The assignment check sits in `daemon_wiring/__init__.py:119`, under `TYPE_CHECKING`. |
| A8 Stable Runtime Surface | PASS | All 277 specs identical; no wire names, schemas or error codes changed. |

## Findings

**BLOCKING:** none.

**NON-BLOCKING**

1. The static port check works but I found no CI step that enforces it. Pinned pyright 1.1.407 reports no identity-port error at head, and does report one at `daemon_wiring/__init__.py:119` when I break a producer signature. The one pyright gate I found, `check_pyright_windows.py`, only counts `reportAttributeAccessIssue` diagnostics for Windows portability; `.github` has no other pyright or mypy reference. The runtime `isinstance` test checks member names only. The sibling ports share this gap.
2. The conformance test calls `device.handle` only with `mutates=True`, so it would not notice a hard-coded value. The existing status test does. Adding a `mutates=False` call would make it self-contained.

## Not verified

- Manifest replay: BLOCKED. `libcst==1.9.0` was not cached and network access was disabled. By reading, the manifest's match counts (2, 2, 2, 2, 3) agree with the renamed sites in the diff.
- The full test suite and the cross-implementation contract tests were not run.

## Side effects of this review

A `uv` call created an empty, gitignored `scripts/refactor/.venv` in the worktree; I removed it. My Ruff run probably wrote the two gitignored `.ruff_cache` directories, which I left. Tracked files are untouched.

## Follow-up in the same PR

- Finding 2: the handler test now also calls `device.handle` with `mutates=False`.
- Finding 1: shared by every application port; reported to the coordinator, not changed here.
