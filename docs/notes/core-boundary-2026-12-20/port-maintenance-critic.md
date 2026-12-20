# Critic report: core-boundary-port-maint (e813c31063, base bca7413dac)

Reviewer: independent critic. The worktree was not modified. Scratch files only in /tmp/crit1*.

## Verdict: SOUND. No BLOCKING findings; 4 NON-BLOCKING findings below.

## Evidence run (all on HEAD e813c31063)
- Focused pytest (ports, maintenance contracts, fallback_guard, settings_assembly, org_membership/migration, ps snapshot, network reachability, config_get CLI, daemon_autoupdate): **708 passed**. Also tests/daemon/teleport/legacy_removal/test_method_surface.py + tests/daemon/application/composition: **292 passed**.
- check_network_reachability.py: PASS, newViolationCount 0, staleBaseline 0.
- check_structural_limits.py: PASS, 0 baseline errors.
- check_module_boundaries.py --base-ref bca7413dac0cc13fffc8858ce09915ab7f3071bb: PASS. The target-drift lines it prints are informational and none of them is in a changed file.
- check_inline_comments.py --base <base> --strict: 0 new inline comment lines.
- check_application_port.py --base-ref <base>: PASS, 122 entries / 143 occurrences (base 130). Baseline diff deletes 8 rows only; no row added.
- ruff check .: all passed.
- LibCST replay: `run.py plan --stage S1` on a clean export of the base: applied 5, refused 0, pending 0, 15 files changed.

## 1. Behaviour preservation (per handler)
| Handler | Before | After | Verdict |
|---|---|---|---|
| autoupdate.status (maintenance/read_specs.py:79-82) | `getattr(app,"_autoupdate",None) is None` -> DAEMON_NOT_READY, else `app._ipc_autoupdate_status()` | `not app.autoupdate_ready` -> same error and message, else `app.autoupdate_status()` | identical. The property body (router.py:644-646) is the old expression, negated. |
| autoupdate.configure (update_settings/__init__.py:75-83) | captured `scheduler = getattr(...)`, then `scheduler.settings.configure(params)` | ready check, then `app.autoupdate_configure(params)` -> `self._autoupdate.settings.configure(params)` (router.py:676-677) | identical. `params` is passed through as the same object. It is now check-then-reread instead of capture-once, but `_autoupdate` is written only once, in the constructor (application/__init__.py:902), and never reset or deleted in src, so no reachable race exists. |
| autoupdate.trigger (controls.py:187-196) | `app._ipc_autoupdate_trigger()` | `app.autoupdate_trigger()`, still unguarded | identical. A missing scheduler is still AttributeError -> DAEMON_ERROR. test_autoupdate_trigger.py:255-261 compares producer and registry error strings, and the conformance test test_not_ready_guards_and_unguarded_trigger pins it. |
| ps (process_status/__init__.py:648-657) | `app._ipc_ps(dict(params))` | `app.ps(dict(params))` | identical; the copy is kept. |
| upgrade.steps.status (steps.py:60-61, upgrade/methods.py:39-45) | `app._ipc_upgrade_steps_status()` | `app.upgrade_steps_status()` | identical; only annotations were added. |
| upgrade.steps.run (upgrade/methods.py:48-57) | apply check, then `_ipc_upgrade_steps_run(membership_migration=lambda: migrate(app))` | same apply check and same lambda, which still closes over the real `app` | identical |
Other invokers: BootstrapDispatcher only admits BOOTSTRAP_CALLABLE_METHODS (onboarding/bootstrap/dispatcher.py:93-106), and no maintenance method is in that set, so no non-DaemonApplication app reaches these handlers. `invoke_registered_request` is only used for agent.create.

## 2. Name collisions
- In src/mobe there is no other `def`, `self.` assignment or class attribute named `ps`, `autoupdate_status/trigger/configure/ready` or `upgrade_steps_status/run`. Searched with `rg "(def |self\.|app\.)<name>\b"` and class-attribute assignment patterns. The only matches are unrelated: a CLI function `cli/commands/upgrade/autoupdate.py:30 autoupdate_status`, a module function in read_specs.py, and the `ps` local variables and string literals for the OS `ps` command or the "ps" wire method.
- The conformance test asserts `DaemonApplication.<name> is <Mixin>.<name>` for config_get and the 6 new methods (test_maintenance_port_conformance.py:50-56); autoupdate_ready is checked by value at :46-47. This passes, so nothing earlier in the MRO shadows them.
- No string dispatch to these names exists: there is no `getattr(self, f"_ipc_...")`, and the only `_ipc_` getattr is `_ipc_peer` (router.py:211). DaemonApplication has no `__getattr__`; the `__getattr__` hits are module-level or on unrelated state_persistence classes.
- `autoupdate_ready` is a read-only property. Assigning to it raises AttributeError, which the test checks. Because `runtime_checkable` on Python 3.12 uses getattr_static, `isinstance(FakeMaintenancePort(), MaintenancePort)` does not evaluate the property that raises NotImplementedError.

## 3. Missed references
Code: none left. Remaining hits for the old names are:
- `_ipc_ps` as a local socket-helper *function* name in tests (test_degraded_redemption.py:293, test_network_isolated.py:40, test_daemon_reconcile_watchdog.py:138, test_daemon_reconcile_resilience.py:286). These are unrelated and correctly left alone.
- `app._autoupdate` reads and writes in tests. These touch the private scheduler state behind the port, not the renamed members, and are fine.
- Stale prose, listed as finding N1.

## 4. Repo rules
- Inline comments: 0 new (strict checker). The decision text was added to a file header (test_network_reachability.py:11-18). The only new `# type: ignore[misc]` is a tool directive.
- No allowlist growth: the application-port baseline only shrinks, and the network baseline is unchanged. The network-gate *test* edit (test_network_reachability.py:465-478) is stricter for non-`_ipc_` producers: it compares the full callback target set minus the Protocol stub, where before it filtered by prefix.
- No old product name, hostnames, IPs or personal names in added lines (grep over `git diff HEAD~1 | grep ^+`).
- Handlers import `MaintenancePort` from `mobe.core.edge.api.ports`, the public face (controls.py:30, process_status:25, read_specs.py:11, steps.py:10, update_settings:8, upgrade/methods.py:8). The conformance test uses `mobe.core.edge.api.interface`, which re-exports it (pre-existing).
- Test fakes: FakeMaintenancePort (tests/support/application_port/maintenance.py) implements all 8 members, each raising NotImplementedError with its exact name, and the test checks every one. ProxyApp and ProxyPsApp now subclass it.

## 5. Architecture rules A1-A8
| Rule | Verdict | Evidence |
|---|---|---|
| A1 Domain -> Contract | holds (improved) | Edge handlers now depend on the consumer-owned Protocol (ports/maintenance.py:17-35) instead of private DaemonApplication members. The application-port ledger drops 8 rows. |
| A2 No Provider Leakage | not touched | No Provider or Magpie imports added. |
| A3 No Harness Leakage | not touched | No Harness SDK imports added. |
| A4 Port Implementation | holds | The implementations stay in core/app mixins (views.py:84, services.py:116/124) and edge/api/ipc/router.py:644-677. The Protocol is consumer-owned in edge/api/ports and imports nothing from app. |
| A5 PAC Isolation | not touched | No PAC code changed. |
| A6 Graph Ownership | not touched | No storage, table or file access changes. `_autoupdate.settings` is still reached only inside the app/router owner. |
| A7 Composition Root | holds | No new instantiation. The static conformance check in daemon_wiring/__init__.py:116-119 is unchanged and still binds DaemonApplication to MaintenancePort. |
| A8 Stable Runtime Surface | holds (not worsened) | No wire, schema or error-code change. The contract JSON is unchanged (no declarations.json or openapi.json diff). The pre-existing `app._ipc_ps` impl-name leak in the wire description text remains; see N1. |

## Findings
BLOCKING: none.

NON-BLOCKING:
- **N1 Stale prose naming the removed members.**
  - controls.py:8 and :11 (decision header still says `app._ipc_autoupdate_trigger` / `_ipc_autoupdate_trigger()`).
  - process_status/__init__.py:9, 13, 16 (header) and :543 (the spec description string, mirrored into src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json:80694 and contract/daemon-request/openapi.json:195737).
  - tests/daemon/ipc/contracts/maintenance/ps/test_ps_legacy_behavior.py:1.
  Fixing :543 changes the generated contract description text, which is a Contract-Impact decision. Leaving it is defensible for a strictly no-contract-change slice, but it should be recorded as follow-up.
- **N2 Manifest covers only part of the mechanical rename.** The `ps` rule (expected_matches 2) lists only views.py and ps/support.py. The production call site `process_status/__init__.py:657` and tests test_ps_legacy_behavior.py, test_ps_registration.py and test_ps_status_snapshot.py were renamed by hand. A replay will report them as residual hand edits rather than mechanical changes. Correctness is unaffected, but the PR body should say so, or the paths should be added to the rule with expected_matches recomputed.
- **N3 Bound domain call through a port-typed variable.** upgrade/methods.py:56-57 passes the `MaintenancePort`-typed `app` to `run_membership_migration`, which uses app private state (`_agent_registry`, `_require_orgfs_runtime`, ...). This is pre-existing and behaviour is identical, but the port type gives a false impression that the handler depends only on the port. A type checker would flag it if run_membership_migration were annotated more narrowly.
- **N4 Coverage note.** The edge tests that used `SimpleNamespace()` to model a missing `_autoupdate` now use a fake whose `autoupdate_ready` returns False. The real absent-attribute path is still covered by test_update_settings.py:15/134-137 (an App built on `_IpcDispatchMixin` with no `_autoupdate`, giving DAEMON_NOT_READY) and the conformance identity assert, so no gap for configure. There is no equivalent real-mixin absent-attribute test for `autoupdate.status`, but the property is shared, so the risk is low.

## Follow-up in the same PR

- N1: the docstring headers in `controls.py`, `process_status/__init__.py` and `test_ps_legacy_behavior.py` now name `autoupdate_trigger` / `ps`. The `PS_SPEC` description string still says `app._ipc_ps`; it is generated contract text, so it stays unchanged here (0 contract impact) and is left to a later contract-text pass.
- N2: stated in the PR body: the `ps` rule leaves out files with `"ps"` string-literal collisions, which are hand-edited residuals.
- N4: added `test_missing_scheduler_refuses_autoupdate_status_with_not_ready`.
