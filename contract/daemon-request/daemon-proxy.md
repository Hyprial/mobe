# Daemon proxy settings

Each mobe home owns one private preference in `$MOBE_HOME/daemon-proxy.json`. Only the daemon reads and writes it. The CLI and GUI use the same unary requests.

| Method | Request | Result |
| --- | --- | --- |
| `daemon.proxy.get` | Empty object | Current saved settings and the source of the effective route |
| `daemon.proxy.set` | Full replacement with `expectedRevision`, `mode`, `noProxy` and, for Custom only, `endpoint` | Committed settings and source |

## Admission

Both methods require the local operator audience over admitted IPC. The HTTP projection uses `IdentityBinding("none")`. The GUI host retains its session, origin and CSRF checks. The bootstrap wire passes the admitted peer identity for these methods before first login. Serving uses the same operator check. The caller cannot supply an IPC origin, peer identity or home.

The registry runs preauthorization before parameter validation. Worker, relay, managed, delegated and identity-bearing calls are denied. A missing origin, missing peer or unavailable operator check also gives `CALLER_NOT_AUTHORIZED`. The daemon does not read the settings for a denied call.

## Fields

Requests and results are closed objects. Both results require `revision`, `mode`, `source` and `noProxy`. Only Custom includes `endpoint`.

| Field | Meaning |
| --- | --- |
| `revision`, `expectedRevision` | Nonnegative safe integers. An absent record starts at revision zero. |
| `mode` | `auto` selects a supported environment or system proxy, or goes direct when none is configured. `off` forces direct. `custom` uses one validated address. |
| `source` | Auto reports `environment`, `system`, `direct` or `unavailable`. Off reports `direct`. Custom reports `custom`. A source describes selection only. |
| `endpoint` | One to 512 characters. Require an HTTP proxy URL with explicit port and no credentials, path beyond the root, query or fragment. |
| `noProxy` | At most 128 saved exclusions of one to 255 characters each. Exact hosts, leading-dot domain suffixes and IP literals are allowed. Mandatory local bypasses and ambient entries are never copied into this list. |

The projection omits the storage version, inherited addresses, process variables and per-module state. Each adopting module takes the effective `MOBE_PROXY` and bypasses at its own network boundary. Local loopback destinations always bypass the proxy. An unavailable proxy cannot silently become direct.

## Persistence and recovery

The private version-1 record contains the revision and normalized settings. The daemon checks the expected revision while holding a per-home writer lock. An unchanged preference keeps its revision. A change increments it once. Reset sends Auto with an empty exclusion list. Both save and reset use atomic replacement, and neither removes the revision counter.

Only the read is safe to retry. A write has `retry=never`. After a lost reply, read current settings before offering another explicit save.

| Code | HTTP | Recovery |
| --- | --- | --- |
| `INVALID_ARGUMENT` | 400 | Correct the rejected fields. Error text omits input. |
| `CALLER_NOT_AUTHORIZED` | 403 | Use the local operator entry. |
| `PROXY_REVISION_CONFLICT` | 409 | Only `data.currentRevision` is supplied. Reload and reconcile the draft. |
| `SERVICE_UNAVAILABLE` | 500 | The service or private store is unavailable. Preserve corrupt or newer state for repair. |
| `SUBMIT_OUTCOME_UNKNOWN` | 500 | Verify the saved result with a new read. |
| `DAEMON_ERROR` | 500 | The request failed unexpectedly. Inspect only sanitized diagnostics. |

See [the generated contract](openapi.json) for validated synthetic examples.

## Issuer traffic

Daemon bootstrap, promotion and serving bind the selected home to issuer
access. OIDC, BetterAuth mailbox and JWKS clients use the effective
`MOBE_PROXY`. A new login reads the current policy. The client already
driving a login keeps its opener through polling. Mailbox and JWKS reads
resolve again on new network work. Explicit CA bundles, refusal of
redirects and the existing refresh replay rules remain in effect.
A caller that explicitly supplies its own transport retains that transport.

## Managed downloads

The daemon resolves `MOBE_PROXY` once when it starts a scheduled or requested
update. Its private job keeps that route for the channel manifest, wheel
and dependency installation. The installer child receives the HTTP and
HTTPS scheme variables for a selected HTTP proxy and both bypass spellings.
Direct mode removes inherited proxy aliases. The installer gets a 90 second
default read timeout. An explicit positive integer in `UV_HTTP_TIMEOUT`
is capped below the 300 second installation limit. Failure reports omit raw
installer output. A slow or refused proxy never triggers a direct retry.

A managed terminal helper download resolves the same home setting once per
acquisition. Retries reuse the selected route and the pinned size and digest.
The helper process itself receives no download settings.

An internal job may explicitly select `direct` or supply a validated HTTP
proxy for that job alone. Saved exclusions and mandatory loopback bypasses
still apply. Invalid overrides stop the job. Overrides never change the saved
revision or the next job. Restart strips job-specific routing variables.
A separately invoked CLI upgrade keeps the caller's proxy environment.
