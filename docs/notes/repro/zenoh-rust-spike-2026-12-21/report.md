# Rust zenoh 1.9.0 spike report

Date: 2026-12-21

This spike evaluates zenoh 1.9.0 embedded in a pyo3 0.30 `cdylib` with `abi3-py312`, alongside `eclipse-zenoh==1.9.0`. Builds and runtime tests ran on a 32-core x86_64 Linux host with Rust 1.93.1 and Python 3.12.16.

The throwaway Rust crate used these zenoh features.

```toml
zenoh = { version = "=1.9.0", default-features = false, features = [
    "transport_tcp",
    "transport_unixsock-stream",
    "unstable",
] }
```

The pyo3 crate used `extension-module`, `abi3-py312`, release profile, and `debug = false`.

## Executive result

- The Rust cdylib builds and interoperates with Python eclipse-zenoh 1.9.0 over TCP and unixsock-stream.
- The final default-runtime matrix passed **32/32 cases**. Six additional default-runtime matrices also passed **32/32** each.
- The handover-runtime matrix passed **32/32 cases**.
- The final Rust extension is **14,948,912 bytes unstripped** and **11,066,928 bytes stripped**.
- The pyo3-only baseline is **532,480 bytes unstripped** and **401,680 bytes stripped**. The final Rust zenoh delta is **14,416,432 bytes unstripped** and **10,665,248 bytes stripped**.
- `ring`, `aws-lc-sys`, `aws-lc-rs`, `rustls`, OpenSSL, and native-tls are absent from the minimal dependency graph.
- The only unstable API used by the product-shaped spike is transport and link event listening. A stable-only build with those two methods stubbed passed the other **28/28 interop cases**.
- A host-built Linux artifact requires GLIBC 2.34. It must be built in a manylinux-compatible environment for a manylinux2014-style wheel.

## 1. Feature gates and platform support

### Exact feature set

**MEASURED from `zenoh-1.9.0/Cargo.toml` and the final build**

With `default-features = false`, the feature set required for the tested product surface is:

- `transport_tcp`
- `transport_unixsock-stream`
- `unstable` only for transport and link event listeners

The `transport_tcp` feature enables the TCP config and transport crates. The `transport_unixsock-stream` feature enables the unix socket stream transport. The `unstable` feature enables the unstable API families in zenoh-config, zenoh-keyexpr, zenoh-protocol, and zenoh-transport.

The zenoh default feature set also includes authentication, compression, multilink, QUIC, QUIC datagrams, TLS, UDP, unix sockets, and WebSocket support. `default-features = false` is what removes those unrelated transports and their dependency paths.

### API gate table

**MEASURED from the zenoh 1.9.0 source copy and a stable-only build**

The product-shaped API surface has the following gate status.

| API | Gate | Evidence |
|---|---|---|
| `zenoh::open` | Stable | `src/api/session.rs:3530` |
| `Session::zid` | Stable | `src/api/session.rs:895` |
| `Session::info` | Stable | `src/api/session.rs:1049` |
| `SessionInfo::zid`, `peers_zid`, `routers_zid` | Stable | `src/api/info.rs:68,85,100` |
| `Session::put`, `get` | Stable | `src/api/session.rs:1320,1400` |
| subscriber and queryable declarations | Stable | `src/api/session.rs:1108,1150` |
| get target, consolidation, timeout, payload, parameters | Stable | `src/api/builders/querier.rs:122,135,154,447,459` |
| get encoding | Stable method from the internal builder trait | The spike calls `.encoding()` without enabling `internal` and the stable-only build compiles and runs |
| queryable `.complete()` | Stable | `src/api/builders/queryable.rs:199` |
| `Query::selector`, `key_expr`, `reply`, `reply_err`, `reply_del` | Stable | `src/api/queryable.rs:193,212,382,399,415` |
| liveliness token, subscriber, get | Stable | `src/api/liveliness.rs:114,150,186` |
| liveliness subscriber `.history()` | Stable | `src/api/builders/liveliness.rs:234` |
| `SessionInfo::transport_events_listener` | **Unstable** | `src/api/info.rs:182` |
| `SessionInfo::link_events_listener` | **Unstable** | `src/api/info.rs:212` |
| `Transport` accessors used by events | **Unstable** | `src/api/info.rs:278` enclosing impl |
| `Link` accessors used by events | **Unstable** | `src/api/info.rs:404` enclosing impl |
| `TransportEvent` accessors | **Unstable** | `src/api/info.rs:489` enclosing impl |
| `LinkEvent` accessors | **Unstable** | `src/api/info.rs:532` enclosing impl |
| `Reply::replier_id` | Unstable | `src/api/query.rs:186` |
| session identity, config and SHM provider accessors | Unstable | `src/api/session.rs:900,1005,1082` |
| internal session initialization and weak-session APIs | **Internal** | `src/api/builders/session.rs` and `src/api/session.rs` |

No product-shaped API in the stable-only interop set required the `internal` feature.

### Stable-only cross-check

**MEASURED**

I rebuilt the same pyo3 extension without `unstable` and without `internal`. The two event-listener methods were replaced by explicit `NotImplementedError` stubs for this control build.

- Clean release build: 48.17 seconds wall time
- Unstripped size: 14,665,792 bytes
- Stripped size: 10,876,008 bytes
- TCP and unixsock-stream interop, excluding the event-listener case: **28/28 PASS**
- The two event-listener stubs raised `NotImplementedError`

This isolates the product dependency on `unstable` to transport and link event listening. The size difference from the final build is small. The API stability difference is the material consideration.

### unixsock-stream and Windows

**MEASURED from source**

`zenoh-link-1.9.0/src/lib.rs` uses this gate for unixsock-stream support.

```rust
#[cfg(all(feature = "transport_unixsock-stream", target_family = "unix"))]
```

The endpoint-to-link conversion has the same gate. If the unixsock match arm is absent, the locator falls through to:

```text
Unicast not supported for unixsock-stream protocol
```

**MEASURED on Linux using the equivalent code path**

A throwaway build with `transport_unixsock-stream` removed produced this behavior.

- A unixsock-stream listen endpoint made `open()` fail synchronously in 0.8 ms.
- A unixsock-stream connect endpoint made `open()` fail synchronously in 0.1 ms.
- A TCP listen endpoint opened normally.

**INFERENCE for Windows**

Windows does not satisfy `target_family = "unix"`, so the unixsock-stream link arm is compiled out there too. The exact Windows build and call stack were not run. The source and Linux equivalent indicate that a Windows session using a unixsock-stream endpoint should return the same unsupported-protocol error while resolving the endpoint. Configuration should select unixsock-stream only on Unix.

### Shared memory configuration

**MEASURED from source and the final binary**

The default config reports `transport/shared_memory/enabled = true`. The minimal build does not enable zenoh's `shared-memory` cargo feature. The SHM provider, SHM transport handshake, and `zenoh::shm` module are all behind `#[cfg(feature = "shared-memory")]`.

The final dependency tree contains no `zenoh-shm` crate, and the final `.so` has no strings matching `iceoryx`, `zenoh_shm`, `posix_shm`, `/dev/shm`, or `SharedMem`. The tested binary therefore has no SHM implementation to activate. A future build that enables the feature should set the config explicitly to false when SHM is not wanted.

## 2. Native, crypto and TLS dependencies

**MEASURED with the final lockfile and `cargo tree -i`**

These package queries did not match any package in the graph.

- `cargo tree -i ring`
- `cargo tree -i aws-lc-sys`
- `cargo tree -i aws-lc-rs`
- `cargo tree -i rustls`
- OpenSSL and native-tls packages
- QUIC packages
- `rsa`, `zstd`, and `lz4`

The graph contains 235 normal and build packages. Crates with C or assembly source files include `cc`, `nix`, `psm`, and `stacker`. The only crates that produced native objects in the release build were the two `psm` build instances, with two native objects each. The dependency chain is `psm <- pest_stack_guard <- pest <- json5 <- validated_struct <- zenoh-config`.

The final Rust extension has these ELF dependencies.

```text
libgcc_s.so.1
libm.so.6
libc.so.6
ld-linux-x86-64.so.2
```

**Inference for packaging risk**

Removing TLS, QUIC and crypto transport features removes the main crypto C-library and TLS build paths from this graph. The remaining native build surface is small, but `psm` assembly and the `cc` build helper still need a Windows MSVC build validation. Windows MSVC was not built in this spike.

## 3. Build time and binary size

### Environment

**MEASURED**

- Host CPU: 32 cores
- Architecture: x86_64
- Host GLIBC: 2.43
- Rust: 1.93.1
- Cargo: 1.93.1
- Python: 3.12.16
- pyo3: 0.30.1 from the resolved graph
- zenoh: 1.9.0
- cdylib profile: release with `debug = false`

### Build times

**MEASURED**

| Build | Wall time | Notes |
|---|---:|---|
| Rust zenoh extension clean release | 42.08 s | `cargo clean` first, 32 cores |
| Rust zenoh extension incremental | 2.72 to 2.75 s | one source file touched |
| Rust zenoh extension no-op rebuild | 0.11 s | no source changes |
| pyo3-only baseline clean release | 6.19 s | no zenoh dependency |
| stable-only control clean release | 48.17 s | separate fresh control directory |

The first clean build used 321.42 seconds of user CPU time and 32.91 seconds of system time. Its maximum resident set was approximately 1.29 GB.

### Final extension sizes

**MEASURED from the final binary after adding explicit get-payload encoding and `QueryHandle::close()`**

| Artifact | Bytes | MiB |
|---|---:|---:|
| Rust zenoh extension, unstripped | 14,948,912 | 14.26 |
| Rust zenoh extension, stripped | 11,066,928 | 10.56 |
| pyo3-only baseline, unstripped | 532,480 | 0.51 |
| pyo3-only baseline, stripped | 401,680 | 0.38 |
| eclipse-zenoh 1.9.0 module, unstripped | 30,835,864 | 29.41 |
| eclipse-zenoh 1.9.0 module, stripped comparison | 23,323,056 | 22.24 |

The final Rust zenoh delta over the pyo3-only baseline is 14,416,432 bytes unstripped and 10,665,248 bytes stripped. The final Rust extension is about 2.06 times the unstripped eclipse module size and about 2.11 times its stripped comparison size.

The eclipse wheel metadata reports `cp39-abi3-manylinux2014_x86_64` and `cp39-abi3-manylinux_2_17_x86_64`, generated by maturin 1.13.1. The wheel's native module is `zenoh/zenoh.abi3.so`.

### GLIBC packaging

**MEASURED**

The host-built Rust extension requires GLIBC 2.34. The pyo3 baseline also picked up GLIBC 2.34 symbols from the host toolchain. The eclipse-zenoh wheel module requires GLIBC 2.16.

**INFERENCE**

A release built on this host cannot be treated as a manylinux2014-compatible artifact. The Rust extension should be built and inspected inside the intended manylinux container or equivalent old-GLIBC build environment.

## 4. Python and Rust interop

The harness used a uv-style Python 3.12 environment with eclipse-zenoh 1.9.0 and the final `zspike` module. Each case used two separate processes. One process ran the Python binding and the other ran the Rust binding. Multicast and gossip scouting were disabled. The peers used explicit endpoints.

Each transport and listener orientation ran the following eight cases.

- `sub`
- `pub`
- `qable`
- `querier`
- `live_declare`
- `live_watch`
- `live_history`
- `events`

`listener=rust` means the Rust process listened and Python connected. `listener=py` means the Python process listened and Rust connected.

### Matrix result

**MEASURED**

| Case | TCP listener Rust | TCP listener Python | unixsock listener Rust | unixsock listener Python |
|---|---|---|---|---|
| subscriber | PASS | PASS | PASS | PASS |
| publisher | PASS | PASS | PASS | PASS |
| queryable | PASS | PASS | PASS | PASS |
| querier | PASS | PASS | PASS | PASS |
| liveliness declare | PASS | PASS | PASS | PASS |
| liveliness watch | PASS | PASS | PASS | PASS |
| liveliness history | PASS | PASS | PASS | PASS |
| transport/link events | PASS | PASS | PASS | PASS |

The first default-runtime matrix was **32/32 PASS**. Six further default-runtime matrices were **32/32 PASS** each. The handover runtime matrix was **32/32 PASS**.

The handover runtime was:

```text
(app:(worker_threads:2),acc:(handover:app),tx:(handover:app),rx:(handover:app),net:(handover:app))
```

### Pub/sub

**MEASURED**

Both directions delivered the same 1,043-byte binary payload and the JSON UTF-8 payload. The receiving side observed the exact data key, `PUT` kind, and the expected encodings. The Rust and Python sessions also exhibit zenoh's normal local-publication loopback behavior when a local subscriber matches a local publication.

### Query and queryable

**MEASURED**

The query payload was 1,043 bytes and the queryable observed `application/octet-stream`. Selector parameters remained in the selector, such as `spike/q/py?flag=1`.

For the Rust queryable case, one matching queryable answered each query. `Auto` and `BestMatching` each produced one reply. `None` also produced one reply because there was one matching queryable.

For the Rust querier against Python queryables, two queryables matched the concrete query. `Auto` produced one consolidated reply. `None` produced two replies. This held for both `All` and `BestMatching` targets.

Every accepted reply had the concrete expected key, identical payload bytes, and `application/octet-stream` encoding. The harness also made the negative test query `spike/dis`. The queryable attempted the disjoint reply key `spike/dis/answer`. Zenoh refused it on the replier side, and the querier received no reply for that query.

The glob query `spike/q/**` produced replies under `spike/q/py` and `spike/q/py/concrete-1`. A queryable declared on a glob can receive a query aimed at a matching concrete key. The safest reply rule is to reply under `q.key_expr` for a concrete query and use a concrete key that intersects the query for a glob query.

### Liveliness

**MEASURED**

- `live_declare` observed the Rust token's `PUT` and `DELETE` from Python and returned the token through liveliness get while it was alive.
- `live_watch` observed the Python token's `PUT` and `DELETE` from Rust and confirmed an empty liveliness get after undeclare.
- `live_history` declared the Python token first, then used a Rust history subscriber. Rust received the pre-existing `PUT` and found the token through liveliness get.

The liveliness case required an explicit subscriber-before-token handshake. Declaring a token before the remote liveliness subscriber declaration had propagated could produce a subscriber stream containing only the later `DELETE`, while liveliness get still found the token. The final harness orders the declarations and uses a margin before declaring the token.

### Transport and link events

**MEASURED**

Both bindings observed a `PUT` transport event for the other peer with peer `whatami`. Both observed a `PUT` link event with source and destination locators. The event listener APIs are the only product-shaped APIs in this report that require the unstable cargo feature.

## 5. Thread counts and runtime handover

The count is the number of entries under `/proc/<pid>/task` for a process holding one session. Names came from `/proc/<pid>/task/*/comm`. The connected rows performed a put, a get with one reply, and a liveliness declaration. All eight rows had `ok=true`, with the peer seen and exactly one data reply.

**MEASURED against the final Rust extension**

| Binding | Runtime | State | Threads | Names |
|---|---|---|---:|---|
| Rust | default | idle | 4 | `python`, `zspike-io`, `app-0`, `net-0` |
| Rust | default | connected put/get | 9 | `python`, `zspike-io`, `app-0`, `net-0`, `tx-0`, `net-1`, `rx-0`, `rx-1`, `rx-2` |
| Python | default | idle | 3 | `python`, `app-0`, `net-0` |
| Python | default | connected put/get | 8 | `python`, `app-0`, `net-0`, `tx-0`, `net-1`, `rx-0`, `rx-1`, `rx-2` |
| Rust | handover | idle | 4 | `python`, `zspike-io`, `app-0`, `app-1` |
| Rust | handover | connected put/get | 5 | `python`, `zspike-io`, `app-0`, `app-1`, `app-2` |
| Python | handover | idle | 3 | `python`, `app-0`, `app-1` |
| Python | handover | connected put/get | 4 | `python`, `app-0`, `app-1`, `app-2` |

`zspike-io` is the spike's own single-thread tokio runtime. Zenoh's runtime threads are created lazily. Handover opens successfully and the connected round trip succeeds for both bindings. The handover full interop matrix also passed 32/32.

### Python callback thread shutdown

**MEASURED**

A callback-style Python subscriber, queryable, liveliness subscriber, or transport event listener creates a non-daemon Python thread named `Thread-N (pyo3-closure)`. Dropping the entity handle or calling `gc.collect()` did not end the thread in the probe. `undeclare()` ended it. `Session.close()` ended all of them.

If a Python process returns from its main function while callback entities remain undeclared, interpreter shutdown joins those non-daemon threads and the process can hang. The interop harness explicitly undeclares its callback queryables. Production code should explicitly undeclare callback entities or close the session before interpreter shutdown.

This behavior is also visible in zenoh-python 1.9.0 source. `src/handlers.rs` creates a regular `threading.Thread` for the indirect callback path and the thread loops until its receiver closes.

## Measured behavior that affects the migration

### Query final response is sent on Query drop

**MEASURED on both bindings**

A queryable reply does not by itself finish a get. The final response is sent when the query handle is dropped.

- Rust queryable retained the `Query` after replying. A 300 ms operation with a 1,500 ms timeout returned after about 1,501 ms with data plus a `Timeout` error reply.
- Rust queryable called the spike's explicit `QueryHandle.close()`. The same operation returned after about 301 to 306 ms with data only.
- Python queryable returned from its callback, which freed the Python `Query` object. A fast case returned in about 1 ms and the 300 ms case returned in about 301 ms with data only.
- Python queryable retained the `Query` object after replying. The get ran to about 1,502 ms and returned `Timeout` plus the data reply.

The Python `Query` wrapper has no `close()` or `undeclare()` method. Python code must let the query object go out of scope or delete the last retained reference. Rust code needs an equivalent explicit drop path when the reply implementation owns the handle.

### Reply-key intersection

**MEASURED**

A reply key must intersect the query key.

- A concrete query for `spike/q/star/a/b/c` accepted the same concrete reply key.
- A concrete query for `spike/q/star` refused the reply key `spike/q/star/a/b/c`.
- A concrete query for `spike/q/sub` refused `spike/q/sub/answer`.
- A glob query for `spike/q/**` accepted `spike/q/other`, `spike/q/sub/answer`, and `spike/q/star/a/b/c`.
- Re-sending the same glob expression as the reply key was accepted for the glob query.

A refused reply raises an error on the replier and is invisible to the querier. A refused reply does not consume the query handle. The handle can send a later valid reply.

The query handle is not one-shot. Two replies from one handle both arrive. `reply_del` arrives as an additional empty-payload reply. A query with only `reply_del` produces one empty-payload reply.

### Query payload encoding

**MEASURED**

A Rust get that supplies a payload but omits `.encoding()` reaches a Python queryable with zenoh's default `zenoh/bytes` encoding. The default used by Rust `put()` does not automatically apply to a get payload. The final spike exposes an explicit `encoding` parameter on get and passes `application/octet-stream` in the interop harness.

### Query latency and consolidation

**MEASURED**

With correctly dropped query handles, both bindings return when the last responding queryable finishes. They do not wait for the full get timeout. A 300 ms queryable produced roughly 300 to 302 ms latency with 500, 1,000, 2,000, and 4,000 ms timeouts. `Auto` consolidated matching replies to one and `None` retained all matching replies.

The earlier 1,500 ms results were caused by a retained query handle. They were not a Python-versus-Rust binding difference.

### Python runtime API details

**MEASURED**

The eclipse-zenoh 1.9.0 runtime differs from several `.pyi` declarations.

- `Session.info` is a property and returns a new `SessionInfo` object per access.
- `SessionInfo.peers_zid()`, `transports()`, and `links()` are methods.
- Transport, link, transport-event, link-event, query, reply, sample and related fields are properties at runtime in the cases tested.
- `Handler.try_recv()` returning `None` means the channel is open and empty. A closed channel raises `ZError`.
- `Session.get()` with no explicit handler returns the `Handler` itself. A declared subscriber has a `.handler` property.
- `zenoh.open()` accepts a `Config` object. The tested form is `zenoh.open(zenoh.Config.from_json5(config_json5))`.

## Remaining risks and untested items

- Windows and Windows MSVC were not built. The unixsock platform result is source-derived and supported by the Linux equivalent-path test.
- A manylinux container build was not run. The host-built extension's GLIBC 2.34 requirement makes this a packaging requirement.
- macOS arm64 measurements were not taken.
- Lease and keep-alive behavior was not exercised in a long-lived failure or reconnect scenario. The default 1.9.0 config reports `transport/link/tx/lease = 10000` and `transport/link/tx/keep_alive = 4`. The product config should use the exact 1.9.0 schema rather than placing those fields under `transport/unicast`.
- Connect-retry behavior was not included in the final interop matrix. The matrix started the listener before the connector and used explicit endpoints.
- The tested interop matrix used shared-memory-disabled Rust code because the `shared-memory` cargo feature was absent. A build with SHM enabled and Python SHM negotiation was not tested.
- The matrix used peer mode with explicit TCP and unixsock-stream endpoints, multicast and gossip scouting disabled. Router mode, multicast scouting and shared-memory transport were outside the spike.
- The final harness does not exercise every product configuration field, including application-specific lease, keep-alive, and retry values.

## Evidence files

Small logs and summarized result files are in the local `logs` directory.

- `q1_api_gates.txt`
- `q1_source_evidence.log`
- `q1_stable_only_build.log`
- `q1_unixsock_feature_absent.log`
- `cargo_tree_i.log`
- `native_deps.log`
- `q3_clean_build_time.log`
- `q3_incremental_build.log`
- `q3_final_binary_sizes.log`
- `q4_query_payload_encoding.log`
- `q4_reply_key_rule.log`
- `q4_final_response_ab.log`
- `q4_get_latency_cons2.log`
- `q4_get_latency_cons3.log`
- `interop_default.json`
- `interop_handover.json`
- `threads5.log`
- `shutdown.log`
