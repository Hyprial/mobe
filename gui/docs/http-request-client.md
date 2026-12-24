# GUI request client

The GUI uses one request path: the browser sends same-origin requests to the
GUI host started by `mobe gui`. The host binds the browser session to the
admitted daemon principal and, for the daemon driver, relays to the in-process
HTTP app. Its upstream bearer stays in memory and is not sent to the browser.
There is no separately executable request HTTP service or on-disk bearer to read.
See the [GUI session contract](../../contract/gui-session/README.md) for session
bootstrap and request admission.

## Regenerate the TypeScript reference client

Use Node 24 and run these commands from the repository root. They do not start a
GUI or daemon, require credentials, or fetch a live schema.

```sh
npm --prefix gui run client:reference
npm --prefix gui run client:reference:check
```

The input is the checked-in [daemon OpenAPI projection](../../contract/daemon-request/openapi.json).
If a MethodSpec changes, regenerate that projection first with
`uv run python scripts/verify/dump_daemon_openapi.py --write`. The reference
command writes the generated client under `gui/src/client/generated/` and the
browser Contract Mock table under `gui/src/dev/contract-mock/`. The check mode
compares bytes. Only HTTP-exposed methods enter the client; the generator is not
an admission check.

The generator rejects inconsistent path and method names, duplicates, invalid or
colliding identifiers, and writes marked safe to retry. Business types come from
the HTTP request and result schemas; transport envelopes are validated by the
client. `client:fixture:check` independently exercises the generator against the
small synthetic contract in `gui/tests/client/fixtures/`.

## Use the existing browser session

`gui/src/app/backend/browser-session.ts` creates the transport and the generated
client from the current GUI session. Feature code receives the client through the
existing backend connection and builds a view model from business results. Do not
construct a second transport, supply your own identity or authorization header,
or add a network path. See the [single request path rule](ui-development-standard.zh-CN.md#single-request-path).

The transport applies the request budget to headers and body, validates the
method and envelope, and checks the pinned catalog digest. It makes one attempt:
a timeout, disconnect, invalid response or cancellation after sending can leave
dispatch unknown. A catalog mismatch or unknown outcome does not authorize
retrying a write. Handle the reported dispatch state and error instead of
assuming success or rollback.

## Verify locally

```sh
npm --prefix gui run client:fixture:check
npm --prefix gui run typecheck
npm --prefix gui run test:unit -- tests/client
npm --prefix gui run test:host-conformance
```

The client tests cover generation and transport behavior. Host conformance
includes a real daemon and Python GUI host over isolated loopback; a unit test
of the generator is not evidence of live request admission.
