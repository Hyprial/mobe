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

When a registry claim or IPC reply times out, or when the organization was saved but creation did not finish, the error includes the attempted `spaceId` and a `--space-id` retry hint. If the CLI generated the UUID, every error after the request was sent shows it. Retry the original request with that UUID and the same name. A retry of a completed creation returns the current name, including any later edits. Use `org rename` to change it.

## Resolve and select organizations

After an upgrade, run `mobe org list --json` and check `notices` before choosing an organization. An old directory can still show `state=active` even though its name-based key no longer works as an organization ID. The notice identifies the affected `spaceId`. The CLI also prints it on standard error.

If `mobe org resolve <spaceId> --json` reports this mismatch, the organization cannot be selected for shared services. Keep the original home intact and [check the authority role of every organization](#rebuild-an-existing-home) before planning a migration. If the role is unknown, stop. Adding `group-` to the UUID or changing a display name cannot repair the old directory key.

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

## Add a verified member to an existing group

Use the group creator's account on the organization's authority device. Check
that both accounts are verified in the organization. A direct chat address
such as `user:u.<id>` alone does not specify which organization to use.

1. Run `mobe org resolve "name:Research" --json` and set `org` to the
   returned `org` value (`group-<uuid>`). This identifier needs no escaping.
2. Run `mobe org network "$org" --json`. Check the intended device in
   `directory[org]` and set `account` to its `owner` value, without a
   `user:` prefix. Use the member's account, not a display name.
3. Set `group_id` to the existing group conversation ID (`g.…`). Run
   `mobe message group members add "$group_id" "org/$org/user:$account" --json`
   once. For an Agent, replace `user:$account` with its full Agent URI.
4. Check `mobe message group show "$group_id" --json` on both devices.
   If a request times out, check membership before attempting another change.
   If the server rejects the target, check the organization, account and
   authority device before trying again.

An approved application handled by the designated receptionist still uses
`application:<request>`.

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

## Replace a stranded legacy default organization

Use this procedure only when the owner has decided to **retire** the old organization.
A replacement has a new UUID. Existing devices must join it again. A new join address
alone cannot change a legacy directory key into `group-<spaceId>`.

1. Identify the old directory UUID and its creator. Export required data, coordinate
   with all members, and preserve the original home and its backup. Keep old clients
   from signing in again during the replacement. If the original authority can
   resolve the organization, prefer [normal deletion](migration-oc7-org-lifecycle.md#org-deletion)
   with `mobe org delete <old-uuid>`. Confirm the exact preview. This also retires the
   old network. Do not delete a working authority home to release a reservation.
2. If the legacy key prevents normal deletion, the creator can release the stranded
   registration through the BetterAuth registry API. Use the original issuer and an
   authenticated client with an opaque `mobe` access token for the creator. Keep
   credentials out of shell history and logs. There is no standalone CLI command
   for deleting a registry row. Under `/api/auth/mobe/org-registry`, first call
   `GET /orgs/default` and check that `org.id`, `org.creator` and `org.type` match
   the intended UUID, signed-in creator and `personal`. Stop on any mismatch.
3. Send `POST /orgs/<old-uuid>/delete` with JSON body `{}` as that creator. Check
   HTTP 200, the same `id` and `deleted: true`. This removes the discovery row
   and its membership index and releases the unique default reservation. It
   does **not** revoke leases, close the old mailbox, shut down the old network
   or erase replicas. Keep retired devices offline until separately decommissioned.
   `POST /orgs/<old-uuid>/members/self/delete` cannot release the reservation.
4. Before another login, verify `GET /orgs/default` returns HTTP 404 with
   `org_not_found`. After an interrupted request, read back the default first.
   If another client has already created a replacement, verify that UUID and
   never repeat deletion against the new UUID.
5. In a fresh private `MOBE_HOME`, run `mobe init` and then `mobe login` with the
   same account. Login creates the new default. Verify the new UUID with
   `mobe org list --json` and `mobe org resolve <new-uuid> --json`, then bring
   other devices back using fresh homes. Confirm the same new UUID, successful
   synchronization and actual connectivity on each device.
