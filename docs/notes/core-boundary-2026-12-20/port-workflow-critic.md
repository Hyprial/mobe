# Critic report: WorkflowPort (commits 742b73557b2 and e849e74d629 on base 5e1a4f4f00e)

**Overall verdict: SOUND.** No blocking findings, four non-blocking notes (section 9).

Paths are repo-relative. `catalog/` = `src/mobe/core/edge/api/request_catalog/`. `workflows.py` = `src/mobe/core/app/application/workflows.py`.

## 1. Handler behaviour: PASS

- **AST comparison** (old names normalised, annotations stripped). In `workflows.py` only `workflow_ready` and `workflow_runs` are new; every producer body is identical. In `control.py`, `state.py` and `workflow_history/__init__.py` only imports and annotations differ.
- **Pass-through vs copy kept.** `control.py:186-273` passes `params` through. `state.py:119-158`, `workflow_history/__init__.py:46` and `relations.py:860` pass `dict(params)`.
- **`relations.workflow_list` (`relations.py:848-871`) keeps its order.** Caller admission, no-selector path, selector resolution, foreign-caller refusal, not-running check, listing.
- **Not-running check.** Still `WORKFLOW_UNAVAILABLE` with the same message. `workflow_ready` is exactly `_workflow_service is not None` (`workflows.py:614-616`).
- **Exception mapping.** `WorkflowServiceError` and `PacError` are still mapped at `relations.py:870`; the service call stays inside that `try`.
- **Limit and viewer.** `workflow_runs` forwards both unchanged (`workflows.py:618-619`). De-duplication, sort and the 1..500 clamp are untouched (`relations.py:884-892`).
- **Registry snapshot.** Handler name, preauthorize, param-error presenter, `legacy_params` and spec for all 277 methods are byte-identical between base and head.

## 2. Caller authority: PASS

- `workflow_caller` and `_pac_bound_caller` are unchanged. The producers that verified the caller still do so inside their own bodies, for example `workflow_worker_control` and `workflow_status_group`.
- `workflow_runs` takes a raw `viewer` and does no caller check. Its only callers are `relations.py:886,889`, after admission and refusal. The old direct service read had the same property.
- **No new reachable names.** `ipc/router.py:284-333` dispatches only names declared in `METHOD_REGISTRY` and otherwise answers `METHOD_NOT_FOUND`. A text search of non-literal `getattr` calls in `src/mobe` found none that takes a request-supplied name on the application; this is not a data-flow proof.
- `mcp/server.py:553` `workflow_expansion_plan` is a nested tool function that sends the wire method `workflow.expansion.plan`. It does not touch the application member.

## 3. Name collisions: PASS

Each of the 10 members is defined by exactly one class in the `DaemonApplication` MRO, and by exactly one class in the MRO of all six test subclasses of `_WorkflowSurfaceMixin`: `RemoteApplication`, `RemoteStartApplication`, `WorkflowApplication`, `_RoutineApp`, `_PreviewApplication`, `_ServingApplication`.

## 4. Missed references: PASS, one stale doc path

- Outside `docs/`, no old member name remains. Dated design documents keep them, as allowed.
- No old module path remains in code or tests. `docs/reference/decisions.md:104` still names `core/edge/api/ports/maintenance.py` (note N1).

## 5. Test strength: PASS, not weakened

- Fourteen of the changed test files are AST-identical after the rename.
- `test_network_reachability.py` changes only names: one expected-path f-string, the producer table and the synthetic fixture. No assertion was removed.
- The unbaselined network scan reports the same 14 paths at base and head after name normalisation, so typing `app` did not hide a path from the gate.
- `ProxyApp(FakeWorkflowPort)` is not laxer: unstubbed members used to raise `AttributeError` and now raise `NotImplementedError` naming the member.
- `test_router_admission_guard.py:32` allows only `_ipc_*` and `workflow_caller` reads. The renamed members now trip its `AssertionError`, so the guard is stricter for them.

## 6. Commit 1: PASS

- All 12 moved files have identical blob ids at base and at commit 1. They contain no relative imports or `__file__` use.
- Five modules imported cleanly, each in a fresh process: `ports.pac.workflow`, `ports.node.identity`, `workflow.control`, `workflow_history`, `api.interface`.
- `native_origins_b_h.py` has the six moved entries plus two `binding` entries for the docstring-only packages. The `resident_metadata` tests pass.
- **Manifest replay.** I ran the LibCST `plan` on a clone of the base: 10 rules applied, 0 refused. Compared with head, the remainder is the two new members, port and fake declarations, annotations, the relations edits, docstrings, new package files, the origins registry, the ledger, the new test, the `ProxyApp` base class and hand-edited strings in `test_network_reachability.py`. I did not run the tool's `apply` or `verify`.

## 7. Conformance test: meaningful, with gaps

Mutations ran in a scratch copy. "Conformance tests" = the new file, plus `test_routine_port_conformance.py` for every row except the four marked "not run". "Agent tests" = `selector_fence/` and `test_relations_specs.py`. Unmutated control: all pass.

| Mutation | Conformance tests | Agent tests |
| --- | --- | --- |
| `workflow_ready` always true | caught | not caught |
| `workflow_runs` drops the viewer | caught | caught |
| `fail` sends `workflow.complete` | caught | not run |
| `stop` sends `workflow.worker.restart` | caught | not run |
| `workflow.status` loses its copy | caught | not run |
| `workflow.start` gains a copy | caught | not run |
| Selector path ignores the limit | not caught | caught |
| Selector path drops the name spelling | not caught | caught |
| Foreign-caller refusal removed | not caught | caught |
| `workflow.list` loses its copy | **not caught** | **not caught** |
| Not-running check removed | **not caught** | **not caught** |
| Not-running check raises the wrong code | **not caught** | **not caught** |
| Not-running check moved before selector and refusal | **not caught** | **not caught** |
| Extra required argument on `workflow_plan` | not caught | not caught |
| Producer renamed back to `_ipc_workflow_start` | caught | not caught |

I did not run the rest of the suite against the mutations that neither column caught.

## 8. Architecture rules A1-A8

| Rule | Verdict | Evidence |
| --- | --- | --- |
| A1 Domain to Contract | PASS | No domain file changes; module-boundary check with the full base SHA exits 0 |
| A2 No Provider Leakage | PASS | No provider import added |
| A3 No Harness Leakage | PASS | No harness import added |
| A4 Port Implementation | PASS | Port files import only `collections.abc` and `typing` (`adapter.py` also has a `TYPE_CHECKING` import, unchanged) |
| A5 PAC Isolation | PASS | No PAC code changes; the edge no longer reads `_workflow_service` |
| A6 Graph Ownership | PASS | Runs are still read through the workflow service (`workflows.py:619`) |
| A7 Composition Root | PASS | No implementation is constructed or selected in the diff |
| A8 Stable Runtime Surface | PASS | All 277 method specs are unchanged |

## 9. Non-blocking findings

- **N1. Stale path.** `docs/reference/decisions.md:104` should say `core/edge/api/ports/node/maintenance.py`. Commit 1 made it stale.
- **N2. The rewritten not-running branch has no test on the selector path** (`relations.py:863-866`). The agent tests did not cover it at base either, but this commit rewrites the line. Suggested test: `workflow.list` with a selector and no service gives `WORKFLOW_UNAVAILABLE`, and a foreign bound caller still gets `CALLER_NOT_AUTHORIZED` first.
- **N3. `workflow.list` is missing from the handler table** in `test_workflow_port_conformance.py`, so its `dict(params)` copy is unpinned.
- **N4. Conformance checks names, not signatures.** `isinstance` on a runtime-checkable Protocol does not compare parameters. A one-off pyright probe on commit e849e74d629 accepts both `DaemonApplication` and `FakeWorkflowPort` as `WorkflowPort`, and rejects an `int` control, so signatures match today; nothing in the tests keeps them matching.

## 10. Checks run

- Focused tests in the worktree: 894 passed (ports, workflow and routine contracts, selector fence, relations specs, router-only, PAC expansion, network architecture, error data, resident metadata).
- Exit 0 or PASS: application-port gate (101 entries), structural limits, module boundaries, network reachability, unbounded waits, method registration, daemon request architecture, import ratchet, inline comments `--strict`, ruff.
- Pyright on the changed edge files reports 7 errors, all about lazily exported names typed as `ModuleType | Any`; none concerns the port. I did not run it on base.
- Not run: full test suite, contract-impact check, any real daemon.

## Follow-up in the same PR

- N1: `docs/reference/decisions.md` now names `ports/node/maintenance.py`.
- N2: a selector-fence test covers the not-running error and that a foreign caller is refused first.
- N3: the conformance handler table now includes `workflow.list`.
- N4: covered by the pinned pyright port gate (`scripts/ci/check_port_conformance.py`), which passes on this change.
- Commits: reviewed as `742b73557b2` and `e849e74d629`; after the rebase the first is patch-identical and the second differs only in these tests, the two documents, this report and the manifest base.
