# zenoh 1.9.0 in a pyo3 cdylib: spike, 2026-12-21

当前状态：证据（只追加）

Throwaway evidence for [the zenoh Rust transport design](../../../design/zenoh-rust-transport-2026-12-20.md), section "spike 结果". The files are kept as run; they are not product code and are outside lint scope (`docs/notes/repro`).

- `report.md`: the spike report (measured vs inference).
- `zspike/`: pyo3 0.30 abi3-py312 cdylib exposing open/put/get/subscribe/queryable/liveliness/events over zenoh 1.9.0 (`default-features = false`, `transport_tcp`, `transport_unixsock-stream`, `unstable`).
- `zbase/`: pyo3-only baseline for the size delta.
- `scripts/`: `build_measure.sh` (clean/incremental build and sizes), `native_deps.sh` (`cargo tree -i`, ELF deps), `interop.py` + `interop_run.sh` (two-process interop matrix against Python `eclipse-zenoh==1.9.0`), `measure_rest.sh` (threads and query timing).
- `logs/`: raw outputs cited by the report; `interop_default.json` and `interop_handover.json` are the matrix results.

Reproduce on Linux x86_64 with Rust 1.93 and uv: copy `zspike/`, `zbase/` and `scripts/` into a scratch directory `D` (the scripts default to `/tmp/zenoh-spike-20261221`; edit `D=` at their top), run `scripts/build_measure.sh`, then create a Python 3.12 venv with `eclipse-zenoh==1.9.0` and the built module and run `scripts/interop_run.sh`. Results depend on the host; the report records the environment.

The product-level harness that replaces this spike (real keys, handlers, error replies, all-replies, payload limits, recovery, mixed old/new daemons) is slice S4 of the design.
