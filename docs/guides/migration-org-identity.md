# Organization identity and rename migration

Each organization has a permanent directory space UUID. Owners can change the display name without moving files or changing membership. Existing homes require a rebuild.

During the first personal organization creation, the daemon uses the saved display username and appends “的个人组织”. When the username is unavailable or contains only an internal identifier, it uses “我的个人组织”. Signing in again preserves a custom name.

## Rebuild an existing home

Back up anything you need outside the home before rebuilding it. Create a new home, initialize and sign in, then create or join organizations again. Invitations, memberships, parent links, grants, and the current selection created by the new version all use the stable organization ID. Do not copy old organization directory names into new configuration as if they were identities.

Create a root organization with a display name.

```sh
mobe org create "Research"
```

The result contains the display `name`, the canonical `org` value `group-<spaceId>`, and `spaceId`. Different create intents may use the same display name; they create different organizations with different UUIDs. Reusing a name does not find or overwrite an existing organization.

To create a sub-organization, pass a parent selector.

```sh
mobe org create "Research / Platform" --parent "name:Research"
```

The CLI resolves the parent once through the daemon and sends its canonical parent ID.

## Retry a create whose outcome is unknown

Each create intent has a `spaceId`. The CLI generates a UUID4 when `--space-id` is omitted. To choose and retain it explicitly:

```sh
mobe org create "Research" --space-id 12345678-1234-4234-8234-123456789abc
```

If the reply is lost or the outcome is otherwise unknown, the error includes that `spaceId` and a `--space-id` retry hint. Retry the same intent with the same value. Do not search by name and do not start a replacement create with a new UUID. An unknown outcome is not reported as success.

## Resolve and select organizations

`mobe org use <selector>` and `mobe org resolve <selector>` accept the same selector forms:

- a full space UUID;
- a canonical `group-UUID` organization ID;
- `id:<prefix>` with at least eight characters of the UUID;
- a complete display name;
- `name:<text>` to require display-name matching.

`org use` changes the daemon-owned current selection and returns it as `current`. `org resolve` only resolves and returns `{ok, org, spaceId, notices}`; it does not change the selection. For example:

```sh
mobe org resolve "name:Research" --json
mobe org use group-12345678-1234-4234-8234-123456789abc
mobe org use --clear
```

The daemon resolves selectors. The CLI does not pick the first matching name. An unknown or ambiguous selector fails with `INVALID_ARGUMENT`; ambiguity diagnostics may include candidate organization IDs. A failed selection leaves the current organization unchanged. Full UUIDs and canonical IDs remain available for scripting and technical diagnostics.

Resolution is exact, not fuzzy discovery. `mobe org resolve` cannot find an organization from a partial name or locate an incomplete creation whose ID you do not know. To discover incomplete creations, run `mobe org repair` without an ID and without `--apply`; its dry-run candidate list includes the canonical `org` and `spaceId` values. Use those explicit IDs for the next operation.

Other org-taking CLI commands resolve a supplied selector through the daemon before sending the operation with its canonical ID. Delete, leave, and member-removal confirmations resolve once and reuse the same ID for preview and confirmation; they do not resolve a potentially renamed or duplicated display name again.

## Rename an organization

An owner can rename the organization by specifying the current selector and the new name.

```sh
mobe org rename "name:Research" "Research / Development" --json
```

The CLI resolves the selector once and sends `org.rename {spaceId, name}`. The result is `{spaceId, name}` in addition to the CLI's top-level `ok`. Display names may contain Unicode, spaces, punctuation, slashes, `group-` prefixes, and `-acl` suffixes. Empty and control-character names are rejected by the daemon.

A rename does not change organization identity. Existing memberships, invitations, parent links, grants, and stable-ID references continue to address the same organization.

`mobe org list --json` includes a required `name` field in every row. Its value may be `null` while display metadata is still synchronizing; the canonical `org` and `spaceId` remain the identity fields.

## Repair incomplete creation explicitly

Use the full directory key for repair.

```sh
mobe org repair group-12345678-1234-4234-8234-123456789abc --apply
```

Use `mobe org repair --json` to inspect incomplete creations. Copy the selected candidate’s `org` field into the repair command before adding `--apply`.
