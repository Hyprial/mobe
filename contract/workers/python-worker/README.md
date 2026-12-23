# Python worker protocol v1

This directory freezes the packaged `jev` child protocol. Frames are UTF-8
JSON objects terminated by one LF; CRLF, arrays/scalars, unknown versions, and
frames larger than 8 MiB are rejected. The parent owns admission and inbox
custody. The child owns only TypeSafe calls and bounded worker execution.

`protocol.schema.json` covers the stable frame envelope and
`fixtures/success.json` is a redacted, credential-free round-trip fixture.
Run `python validate.py` (or `contract/run-all.sh`) to validate the corpus.

Wire state is linear per child generation:

`starting -> ready -> accepting -> draining -> exited`.

Only `call` is accepted in `accepting`; `stop` changes the state to `draining`,
rejects further input, waits for accepted calls, and exits zero. A frame before
`ready`, duplicate ready, duplicate live id, unknown terminal id, duplicate
terminal, CRLF, an oversized or unterminated frame, or a duplicate key or
non-finite number found while parsing is a protocol failure. The
parent has one stdout reader and correlates every frame by delivery id; the
child never owns an inbox row or a second unbounded queue.

If the content of a call cannot be parsed in full but its delivery id can be
recognized, the content is handled as text and that call is answered. For a
fresh, valid delivery id the answer is `PROVIDER_INVALID_REQUEST` and the
generation continues. A frame that cannot be parsed in full and names no
recognizable call stops the generation, as does a protocol failure found while
parsing.

Metric timing is monotonic and segment-local: `decode` covers parent-frame
decode plus payload validation, `call` covers SDK submission through terminal
SDK result/error, and `send` covers placement of the terminal `HarnessResult` in
the parent result queue. Decode failure still emits `call` with `skipped: true`
and `durationMs: 0`, followed by `send`; local log writes remain fail-open.

The state table is normative for the negative corpus:

| state | input | result | stable failure |
| --- | --- | --- | --- |
| `starting` | one `ready` | enter `ready` | any other frame: `HARNESS_START_FAILED` |
| `ready` | fresh `call` | enter `accepting` | duplicate/unknown frame: `HARNESS_TRANSIENT_FAILURE` |
| `ready` or `accepting` | `stop` | enter `draining` | extra fields: `HARNESS_TRANSIENT_FAILURE` |
| `accepting` | fresh `call` with active count `<10` | stay `accepting` | — |
| `accepting` | fresh `call` with active count `==10` | reject and stop generation | `HARNESS_TRANSIENT_FAILURE` |
| `accepting` | terminal for a reserved id | release execution slot; retain id until drain | duplicate/unknown terminal: `HARNESS_TRANSIENT_FAILURE` |
| `draining` | terminal accepted calls then EOF | exit zero after drain | new call/duplicate stop: `HARNESS_TRANSIENT_FAILURE` |
| `ready` or `accepting` | fresh `call` whose content cannot be parsed in full, delivery id recognized | answer the call and keep the generation running | `PROVIDER_INVALID_REQUEST` |
| any live state | CRLF, oversized/no-LF frame, duplicate key or non-finite number found while parsing, or a frame that cannot be parsed in full and names no recognizable call | stop generation | `HARNESS_TRANSIENT_FAILURE` |

The negative fixture and validator cover ready-before-call, duplicate ready,
duplicate live id, unknown terminal id, duplicate terminal, CRLF, non-finite
JSON, duplicate object keys, the 8 MiB byte/LF limit, the eleventh call, stop
followed by call, and EOF before ready or with an active call. The Python worker
child tests cover content that cannot be parsed in full. This table supplements
the missing S:650-654 detail. If a later spec revision conflicts, the review
decision supersedes it.

## Bound model

A headless Jev generation starts with a daemon-authorized TypeSafe model. Its private launch carries the loopback gateway endpoint, ordinary gateway bearer and the qualified default model. The daemon verifies it at binding time with one minimal `/v1/systemone` inference. `effectiveConfig.model` and `effectiveConfig.modelInstance` participate in the ready hash. The request may omit `model` or name an allowed model by its qualified ID or its short name within that instance. A foreign-instance override produces a decode error before SDK dispatch. Magpie validates same-instance selections on the actual request.
