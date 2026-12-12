# Daemon proxy settings

Each mobe home owns one private preference in `$MOBE_HOME/daemon-proxy.json`. Only the daemon reads and writes it. The CLI and GUI use the same unary requests.

| Method | Request | Result |
| --- | --- | --- |
| `daemon.proxy.get` | Empty object | Current saved settings and the source of the effective route |
| `daemon.proxy.set` | Full replacement with `expectedRevision`, `mode`, `noProxy` and, for Custom only, `endpoint` | Committed settings and source |
| `daemon.proxy.test` | Only `expectedRevision` | Bounded link test comparing direct control and, when proxied, the proxy leg |

## Admission

All three methods require the local operator audience over admitted IPC. The HTTP projection uses `IdentityBinding("none")`. The GUI host retains its session, origin and CSRF checks. The bootstrap wire passes the admitted peer identity for admitted proxy methods before first login. Serving uses the same operator check. The caller cannot supply an IPC origin, peer identity or home.

The registry runs preauthorization before parameter validation. Worker, relay, managed, delegated and identity-bearing calls are denied. A missing origin, missing peer or unavailable operator check also gives `CALLER_NOT_AUTHORIZED`. The daemon does not read the settings for a denied call.

## Fields

Requests and results are closed objects. The settings results from `get` and `set` require `revision`, `mode`, `source` and `noProxy`. Only Custom includes `endpoint`.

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

Only `daemon.proxy.get` is safe to retry. Both `daemon.proxy.set` and `daemon.proxy.test` declare `mutates=true` and `retry=never` so explicit writes and network probes are never replayed automatically. After a lost write reply, read current settings before offering another explicit save.

| Code | HTTP | Recovery |
| --- | --- | --- |
| `INVALID_ARGUMENT` | 400 | Correct the rejected fields. Error text omits input. |
| `CALLER_NOT_AUTHORIZED` | 403 | Use the local operator entry. |
| `PROXY_REVISION_CONFLICT` | 409 | Only `data.currentRevision` is supplied. Reload and reconcile before saving or testing again. |
| `SERVICE_UNAVAILABLE` | 500 | The service, private store, effective proxy policy, or per-home test slot is unavailable. Preserve corrupt or newer state for repair. |
| `SUBMIT_OUTCOME_UNKNOWN` | 500 | Verify the saved result with a new read (`daemon.proxy.set` only). |
| `DAEMON_ERROR` | 500 | The request failed unexpectedly. Inspect only sanitized diagnostics. |

## Link test

The operator explicitly requests a check of the saved revision. The command
does not save drafts. It contacts only the [Cloudflare trace endpoint](https://www.cloudflare.com/cdn-cgi/trace)
over verified HTTPS. It sends no credentials, follows no redirects and never
retries. The diagnostic says nothing about model providers or other sites.

The direct control and the selected proxy route start independently. Direct
mode runs only the control. Both share a five-second deadline. A blocked
system resolver may finish later. The daemon keeps the home busy until the
workers finish. Network work holds neither a settings lock nor the bootstrap
promotion lock. Network isolation disables the public test while leaving
settings available.

The result contains the saved revision, route, direct control and verdict.
Only a proxy route includes the through leg. Each leg reports status, elapsed
milliseconds, observed proxy use and, when available on success, the public
exit address and two-letter location. Observations are returned only to the
requesting operator. Never log or persist them or raw trace responses.

| Verdict | Observation |
| --- | --- |
| `direct` | The direct-only check succeeded. |
| `working` | A proxy tunnel succeeded. A separate control failure remains visible. |
| `same_exit` | Both checks succeeded with the same public address and a verified tunnel. |
| `bypassed` | The selected leg succeeded without using a proxy. |
| `failed` | The selected leg failed, even if the direct control succeeded. |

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
