# Organization identity and rename migration

Each organization has a permanent directory space UUID. Owners can change the display name without moving files or changing membership. Migrating an existing home requires a rebuild. Check the [authority warning](#rebuild-an-existing-home) before you begin.

During the first personal organization creation, the daemon uses the saved display username and appends “的个人组织”. When the username is unavailable or contains only an internal identifier, it uses “我的个人组织”. Signing in again preserves a custom name.

## Rebuild an existing home

> [!WARNING]
> **Do not rebuild a home that serves as an authority for any organization.**
> Before stopping the daemon or moving the original home, run `mobe org list --json` against that home.
> Check every entry in `orgs`. If any `authorityDevice` is `true`, keep the original home intact and its daemon online.
> If the command fails, an expected organization is missing, or the field is missing or `null`, stop the migration until you can verify the home's role.
>
> Without the authority, new devices cannot join and other devices lose access when their leases expire (at most 300 seconds).
> Signing in again leaves the default organization reserved and does not transfer authority.
> See [KP-461](../reference/known-problems.md#kp-461-默认组织失去-authority-设备后无法接纳新设备预留仍阻挡新建).

Proceed only after confirming that `authorityDevice` is `false` for every expected organization. Back up anything you need outside the home before rebuilding it. Create a new home, initialize and sign in, then create or join organizations again. Invitations, memberships, parent links, grants, and the current selection created by the new version all use the stable organization ID. Do not copy old organization directory names into new configuration as if they were identities.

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

When a registry claim or IPC reply times out, the error includes the attempted `spaceId` and a `--space-id` retry hint. Retry the original request with that UUID and the same name. A retry of a completed creation returns the current name, including any later edits. Use `org rename` to change it.

## Resolve and select organizations

`mobe org use <selector>` and `mobe org resolve <selector>` accept the same selectors.

- A full space UUID
- A canonical `group-UUID` organization ID
- `id:<prefix>` with at least eight lowercase characters of the UUID
- A complete display name
- `name:<text>` for a literal name, including one that looks like a UUID or starts with `id:`

`org use` changes the current selection and returns it as `current`. `org resolve` returns `{ok, org, spaceId, notices}` without selecting a new organization.

```sh
mobe org resolve "name:Research" --json
mobe org use group-12345678-1234-4234-8234-123456789abc
mobe org use --clear
```

The daemon resolves selectors. An unknown or ambiguous selector fails with `INVALID_ARGUMENT` and includes candidate IDs. A failed selection preserves the current active organization. Use the full UUID in scripts and `name:` to select names that look like IDs.

Resolution uses exact names and active organizations. To discover incomplete creations, run `mobe org repair` without an ID and without `--apply`. Its preview includes the `org` and `spaceId` fields.

Delete, leave and member removal resolve each selector once. Preview and confirmation both use that ID.

## Rename an organization

An owner can rename the organization by specifying the current selector and the new name.

```sh
mobe org rename "name:Research" "Research / Development" --json
```

The CLI resolves the selector once and sends `org.rename {spaceId, name}`. The result is `{spaceId, name}` in addition to the CLI's top-level `ok`. Display names may contain Unicode, spaces, punctuation, slashes, `group-` prefixes, and `-acl` suffixes. Empty and control-character names are rejected by the daemon.

A rename does not change organization identity. Existing memberships, invitations, parent links, grants, and stable-ID references continue to address the same organization.

`mobe org list --json` includes a required `name` field in every row. Its value may be `null` while display metadata is still synchronizing. The `org` and `spaceId` fields always identify the same directory.

## Repair incomplete creation explicitly

Use the full directory key for repair.

```sh
mobe org repair group-12345678-1234-4234-8234-123456789abc --apply
```

Use `mobe org repair --json` to inspect incomplete creations. Copy the selected candidate’s `org` field into the repair command before adding `--apply`.
