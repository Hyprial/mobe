# Critic report: NetworkPort refactor (cb-port-network)

Commit 8e5e34c7e3 on base dc350f9c40, worktree wt/core-boundary-port-network. I changed nothing in the worktree.

## Verdict: SOUND (no blocking findings; 3 non-blocking)

## Evidence I ran
- `pytest tests/core/edge/api/ports/`: 32 passed.
- 46 test files that mention network.expose/unexpose/exposures/modelGateway/peerKey, request_catalog.network, exposure_store, resident_metadata or application_port: 869 passed. Run with an isolated MOBE_HOME, proxies unset, basetemp under /tmp/critn1*.
- check_application_port.py: PASS, 117 entries, 138 occurrences.
- check_structural_limits: exit 0. check_module_boundaries `--base-ref dc350f9c40...`: exit 0. ruff: clean. check_inline_comments `--strict`: 0 new inline comments. check_network_reachability: exit 0.
- I could not replay the manifest. The refactor tool project needs ruff 0.16.9, which is not in the offline uv cache. Instead I checked the diff by hand: each of the 5 rules expects 2 matches, and the diff has exactly 1 def in router.py plus 1 call in network/__init__.py per rule.

## 1. Behaviour preservation: PASS
- router.py:402, 424, 431, 582, 609: only the `def` names changed. Bodies, the unannotated `params` and the return values are byte-identical in the diff.
- request_catalog/network/__init__.py:96-138: each handler still forwards the same `params` object (no copy, no `dict(...)`). `exposures` and `model_gateway` still ignore `params`. `trusted_message_origin` is still accepted and unused. No new try/except, so error paths (DaemonRequestError raised in the router) are unchanged.
- registry.py:286 calls `binding.handler(app, params, trusted_message_origin=...)` positionally and by keyword, the same calling convention as before.
- `from __future__ import annotations`: nothing introspects these handlers' annotations.
  - No inspect.signature / get_type_hints / `__annotations__` use exists in kernel, edge/api, request_catalog or scripts/ci.
  - The inspect.signature hits in src (origin_custody.py:35, batch_claims.py:31, sidecar rpc.py:28, document host/space_state) target unrelated callables.
  - The schema and HTTP binding come from MethodSpec (`_spec(...)`), not from handler signatures.
  - Many sibling request_catalog modules already use the future import.

## 2. Name collisions: PASS
- Runtime MRO scan of DaemonApplication: each of the 5 names is defined only in `_IpcDispatchMixin`. No class in the MRO defines `__getattr__`.
- `dir(DaemonApplication)` has exactly these 5 `network*` names.
- The only instance attribute nearby is `self.network_isolated` (application/__init__.py:376). Different name, no clash.
- No string dispatch reaches them:
  - no `getattr(app, f"...")` or `f"_ipc_..."` building anywhere in src/scripts;
  - no `startswith("_")` filter that exposes public members over a wire (the only hit is service/discovery.py:84, which is about directories);
  - scripts/ci JSON configs do not name them.

## 3. Missed references: PASS
`git grep` for `_ipc_network_` / `ipc_network` across the repo (excluding docs/notes) finds one hit: the history sentence in the new ports/network.py:6 docstring. Nothing in tests, monkeypatch targets, contract/, gui/ or docs/.

## 4. Repo rules: PASS with notes
- No new inline comments (strict checker shows 0). No allowlist was added. The application-port ledger only loses rows (122 to 117), and no other baseline grows.
- No hostnames, IPs or personal names. The only address is `[::1]:4100`, a loopback test literal.
- The new module is registered in native_origins_b_h.py:708.
- Conformance test:
  - It checks real DaemonApplication isinstance (with full teardown).
  - It checks identity `DaemonApplication.X is _IpcDispatchMixin.X`, and that each old `_ipc_` name is gone.
  - It drives each handler through METHOD_REGISTRY with a fake.
  - This matches the maintenance-port sibling test pattern.

Non-blocking:
- N1: test_network_port_conformance.py:84 compares the forwarded params with `==`, not `is`. Changing it to an identity check would pin the "no copy" claim. A copy is harmless today but untested.
- N2: The fake-base test (lines 47-53) mostly tests the fake itself (near-tautological). It is the same pattern as the sibling ports, so it is acceptable.
- N3: The ports/network.py:6 docstring says the old producers were "on DaemonApplication". They were defined on `_IpcDispatchMixin`, which DaemonApplication inherits. Cosmetic. The Protocol annotates `params: Mapping[str, Any]` while the implementations are unannotated; a structural Protocol permits that.

## 5. A1-A8
| Rule | Verdict | Evidence |
|---|---|---|
| A1 Domain -> Contract | PASS | The handler now imports only `mobe.core.edge.api.ports` (its own public port) and kernel. The boundary checker passes with the full base SHA. |
| A2 No Provider Leakage | N/A / PASS | No provider or Magpie imports were added. `network_model_gateway` returns the same neutral dict. |
| A3 No Harness Leakage | N/A / PASS | No harness imports were added. |
| A4 Port Implementation | PASS | The port is consumer-owned in edge/api/ports and implemented by the existing mixin. No adapter imports a domain implementation. |
| A5 PAC Isolation | N/A | No PAC code was touched. |
| A6 Graph Ownership | PASS | Exposure store access stays inside the router producers. The handlers have no direct store access. |
| A7 Composition Root | PASS | The conformance check sits under TYPE_CHECKING in daemon_wiring/__init__.py:117-122 (the composition root). There is no runtime discovery. |
| A8 Stable Runtime Surface | PASS | MethodSpecs, schemas, error codes and method names are untouched. Only internal Python member names changed. No wire change. |

## Overall
SOUND. I found nothing blocking. N1 (`==` to `is` in the handler test) is the only change worth making.

## Follow-up in the same PR

- N1: the handler test now also asserts the forwarded `params` is the same object (`is`).
- N3: the port docstring now says the old producers were inherited from `_IpcDispatchMixin`.
- N2: kept, matching the sibling port tests.
