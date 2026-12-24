# Local space purge contract

IPC method: `orgfs.space_purge`

Request:

```json
{"spaceId":"<space-id>"}
```

A successful response is one of:

```json
{"spaceId":"<space-id>","purged":true,"localOnly":true}
{"spaceId":"<space-id>","purged":false,"localOnly":true}
```

`purged:false` means the local registration and replica were already absent.
The daemon keeps a list of the spaces of this home. A space on the list whose
directory is missing, empty or holds only an unfinished join without local writes
can be purged without further checks of its owner; it is removed from the list.
While such a space is on the list, unused shared content is not deleted, and its
ID cannot be created or joined. If the list cannot be read, a missing space is
refused with `unavailable` and the reason `space-inventory-unavailable` instead
of being reported as absent.
`localOnly:true` means no peer deletion was broadcast.

The method can reject with `space-purge-refused`. For an open space, reasons
include `not-local-owner`, `other-members`, and `org-not-deleted`. An unsafe
target returns `unsafe-space-path`.

A local replica refused at startup with `unknown-space-json` or
`owner-metadata-missing` can be purged if it holds no document content, local
binary content, or pending batch. Every row in a nonempty tree, including
soft-deleted rows, must have an identifiable last author who differs from the
local user. Multiple foreign authors are allowed. An edit from another device
of the local user still counts as a local edit. If readable metadata names an
owner, that owner must be identifiable and differ from the local user. A replica
with no metadata file or no owner field can qualify through the tree check.
Damaged or unreadable metadata blocks purge. An empty tree requires a readable
local owner and no other members. The purge also refuses if the space directory
contains entries outside the known layout and writer temporary names, if the
legacy `orgfs/replica/<uuid>` directory is nonempty, or if a readable `space.json`
specifies another layout version. These cases return `unreadable-purge-content`.

A replica that cannot be opened or whose join never finished is preserved if it
can be linked to an organization and the daemon cannot confirm on the spot that
this device has not joined that organization. A local record of the
organization's deletion is no confirmation, because the device may have joined
again since. Such a replica is refused with `org-not-deleted`. It is linked to an
organization in any of these cases:

- Its own name is that of an organization directory (`group-...`) or of an
  organization ACL (`group-...-acl`), whether or not the other space is on this
  device.
- Another local space shows that an organization uses it as its directory or ACL.
- Its own name cannot be read, and a readable organization ACL on this device has
  no recognizable organization directory. The replica may be that directory.

The daemon also preserves a replica if it cannot establish these links. If
neither the replica nor any other local space shows an organization, the general
conditions decide. The user can join again afterward.

This rule covers only replicas that cannot be opened or were never finished.
After an organization is deleted, its open directory can be purged first and its
open ACL next.

Another refused replica with absent metadata does not block the organization
check if it independently meets all purge conditions, including the checks for
joined organizations and shared ACLs. Absence requires `FileNotFoundError` for
both metadata files. Read errors and damaged metadata still block the check.
The other replica is checked without changing or purging it.

Once a durable intent exists, an interrupted attempt can report
`space-purge-incomplete` with `resumable:true`. Daemon startup or a later
identical request resumes it. The daemon checks the refused replica and any
other catalogs it relies on under their space locks immediately before it
renames the fenced directory to `.discard-<uuid>` in the same parent. If a
check fails before retirement, the daemon keeps the directory and withdraws the
intent so the user can try again. If withdrawal is interrupted, any remaining
intent still requires the full check. A downgrade guard prevents versions with
older startup cleanup rules from opening the home until current code finishes
purging the replica or recognizes it as healthy or absent.

The daemon records retirement after syncing the rename and before removing
directory contents. Replay finishes removing the retired directory and queues
recorded blob reclaim candidates. A new directory under the same UUID is preserved.

A purge or a leave removes a space from the list only after its replica is gone.
A replica that was kept or put back stays listed. If the row cannot be removed,
the purge reports `space-purge-incomplete`. For a space without content
`resumable` is false: restart the daemon, which finishes the removal and takes the
space off the list, unless a directory was put back. If the space is still listed
then, run the purge again.

At each start the daemon log names every space whose data is missing or empty,
says that unused content is kept for all spaces until it is back and the daemon
was restarted or it is purged, and gives the purge command:
`mobe log --event orgfs.space`.

The reason `space-busy` means that another action is using this space or a space
the purge has to check, for example a join that has not finished. Nothing was
removed; the same purge can be run again shortly after. A leave waits for a
running purge. While an unfinished leave names a space, a purge of that space
does not make its ID available again.

After purging a foreign replica, joining the same space again may require a
new invitation.

A space still in the old journal layout (a `journal.sqlite3` directory without a
v3 `space.json`) is rejected with `ORGFS_LAYOUT_UNSUPPORTED`; its directory is
left untouched. Old-layout directories are removed by hand, as described in
`docs/guides/migration-orgfs-minimal.md`.

The CLI command is `mobe org fs purge run <space-id> [--yes]`. Without `--yes`, it
requires interactive confirmation. `--json` without `--yes` returns the
standard `USER_ACTION_REQUIRED` failure object. JSON success uses the standard
single-object envelope and includes `ok:true` plus the fields above.
