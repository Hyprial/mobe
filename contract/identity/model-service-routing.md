# Owner-selected model service routing

## Existing routes

The daemon can read existing routes and connections in the user-provider Secret store.
`agent.secret.provider-list` returns field names and legacy route metadata. Pass
`connectionVersion: 1` to include connection fields and their metadata. A legacy
route maps a saved field to `{endpoint, protocol, vendorId}`. Reads omit secret
values and private paths. `agent.secret.provider-write` rotates values and
reports the field names saved in the record.

Legacy route admission supports headless Pi with deepseek / deepseek-flash and
`openai-completions`. Interactive launches refuse custom routed grants. Transfer
export marks routed credentials as requiring reauthentication and omits their
values. The transfer envelope cannot carry the route.

An endpoint is an absolute HTTPS base URL without userinfo, query, fragment,
backslash, whitespace or control characters. Local loopback services can use HTTP.

## One atomic record

Ordinary files are flat JSON string dictionaries. Existing v1 routed records
at `H/secrets/providers/<entryId>.json` have this shape.

```json
{
  "$schema": "mobe-model-secret/v1",
  "values": {"key": "synthetic-example"},
  "routes": {"key": {
    "endpoint": "https://model.example/v1",
    "protocol": "openai-completions",
    "vendorId": "deepseek"
  }}
}
```

The reserved `$schema` cannot be a valid legacy field name. Unknown schemas,
extra envelope/route fields, unsafe files and routes without saved fields fail
closed. `ProcessFileLock` serializes cooperating writers; the kernel private-file
writer publishes values and routes in one atomic replacement with its existing
flush semantics. There is no separate route file, high-water mark or global
migration. The file is bounded at 1 MiB and retains the existing private access
requirements. Catalog scans ignore the non-JSON `.write.lock`.

Ordinary writes to an already configured record retain its routes and other
fields. A failed write is not reported as success; filesystem failures after
replacement may mean the new record is visible despite the failure. The caller
must inspect/retry explicitly and cannot assume rollback. Reads use one private
descriptor so values and routing come from the same record snapshot.

## Grant and launch

The existing grant database adds internal boolean `route_required`, default false
for old rows. It can be true only for user-provider grants. The daemon derives
it from the selected saved field before the registry command; caller extensions
cannot set or unset it. The registry persists it in the existing transaction
and retains incarnation/revision/revocation checks.

A routed field with a false grant, or a true grant with a flat/missing route,
refuses resolution. A previously plain Key with saved routing metadata requires
an explicit re-grant at the next revision. This never silently changes grants on
other Agents. Later Key rotation preserves the existing true grant. If an older
writer replaces the record with flat data, the true grant refuses startup until
the owner reconciles it; explicitly re-granting flat data adopts ordinary
deployment routing again. A configured record cannot be granted as a whole
file. Ordinary legacy whole-file text remains supported, without route metadata.

The daemon worker checks the explicit model selection against one routed grant,
whose only destination environment name is `DEEPSEEK_API_KEY`. A second grant
supplying that name, multiple routed grants, an implicit or unsupported selection
are refused before handing the value to a child. The validated route overrides
the deployment `MOBE_OPENAI_BASE_URL` in the trusted base environment and
reuses the existing controlled Pi model definition. It is never injected as a
secret grant's reserved `MOBE_*` name. Consumers without route admission
cannot obtain a routed environment through `ResolvedSecret.environment()`.

This binds one read snapshot, not an authorization lease. Rotation/revocation
after resolution does not erase values already held by a running child. The
contract does not defend against the same OS owner modifying all private state,
promise rollback protection, or make an older binary understand the new schema.
