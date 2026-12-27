# P2 native projection privacy and Pi settings

Publication and validation use the same required regular-file mode (0600).
Directories remain 0700. Source modes are not copied into native projections.
Manifest items contain content digests and sizes; they do not contain modes.
Changing mode alone cannot cause a content-drift error after 0600 is restored.
Adding/removing a file or changing its bytes remains a refused drift, with one
harness exception: Claude may rewrite the bytes of its seeded `.claude.json`,
and a matching private atomic-write temp file (`.claude.json.tmp.<pid>.<id>`)
is ignored when the projected file set is compared. The seeded file must still
exist and still be 0600; removing it or loosening its mode is refused.
This paragraph is about published projections and the native files of harnesses
that compare them. A Codex home is not compared; see
[Codex home files](#codex-home-files).

Pi itself never gets its frozen projection as a settings folder, because a
change made inside Pi would alter it. Before every start mobe writes
`settings.json` in the private Pi folder of the Agent (`PI_CODING_AGENT_DIR`)
from the projected one, with Pi's automatic retries switched off. Everything else
of the projection (instruction file, skills, extensions, prompts, themes, system
prompt) is named in the start arguments. A change made inside Pi therefore lasts
until the next start and does not become a new config source. The settings of an
approved folder are read by Pi itself and win over these. Pi's session transcript
persistence is unaffected.

The readiness `config` check verifies an existing current-revision projection
before reporting pass. Privacy or content violations produce `blocked`, the
specific validation reason in `detail`, and null `reloadRequired`. A stopped
binding is not an exemption. Readiness does not repair or publish files.
Missing projections keep the existing next-start/revision semantics.

Explicit recovery uses [config rebind](config-binding.md); it does not weaken
start's drift refusal or erase the original projection. Operator instructions:
[`docs/guides/pi-projection-recovery.md`](../../docs/guides/pi-projection-recovery.md).

## Codex home files

A Codex start does not list, compare or refuse the files in `CODEX_HOME`. Files
the projection does not name belong to Codex and the user: mobe does not read,
change or delete them. There is no list of admitted Codex files.

mobe writes only the projected files, only in the daemon's first preparation of
a launch; a later preparation of the same launch writes nothing. The body is the
projected one, except that `config.toml` for a custom model provider sets
`cli_auth_credentials_store = "ephemeral"`; the file name is matched in any case.

A login file name is refused in any case for every harness (`Auth.json` is
`auth.json` on macOS and Windows). For Codex, two items whose targets differ only
in case are refused and both are named. A name that the platform would read as
another path (a backslash, drive or `:` on Windows, or a part ending in a dot or
space there) refuses the start before anything changes.

- A projected file replaces what is there as a whole, also when the user or
  Codex changed it, or created it first. It is written to a temporary file with
  mode 0600 and renamed into place. A link in its place is replaced and never
  written through.
- A linked parent folder, a folder in the file's place, or a link to a folder in
  its place refuses the start.
- mobe records the path and SHA-256 of what it wrote in
  `<agent home>/state/config/<entity token>/codex-written-files.json`, outside
  `CODEX_HOME`.
- The order is delete, write, record. A file is recorded after it was written or
  found identical, so after a successful start an identical file counts as
  mobe's. A failed start records only earlier entries that still apply and the
  files it actually wrote.
- A file that left the source is deleted only when the record names it and its
  bytes are still the recorded ones. A changed one stays and the start reports
  the notice `CODEX_CONFIG_FILE_KEPT`; either way it leaves the record. A path
  that is now the same file as a projected one (renamed in case only) is not
  touched. A record with an unusable path counts as unreadable. Folders are never
  removed.
- Without a readable private record, including an Agent from before the record
  existed, nothing is deleted and no notice is given.
- With no `config.toml` in the source and none written before, mobe leaves the
  file alone. Its mode is not checked; a link in its place is refused by the
  native-load check.

A start still refuses a `CODEX_HOME` that is not an owner-private directory, a
`sessions` entry that is not the link to the session root, and what the
native-load and credential checks refuse.

## Frozen mapping and legacy-item refusal

The mapping version `agent-home-p2-native-v1` accepts exactly two source shapes:

- `native/<harness>/<rest>` projects to native relative path `<rest>`, and only
  for the harness named in the path.
- `shared/skills/<rest>` projects to `skills/<rest>` for every supported
  harness.

Any other config item is refused before publication. The refusal is
item-specific: it names the offending item and the destination the frozen
mapping assigns to it, so a legacy root config such as `config/AGENTS.md` or
`config/skills/review/SKILL.md` produces an actionable message instead of a
bare mapping failure.

- A root-level `skills/<rest>` item is told to move to
  `config/shared/skills/<rest>`; this is the shared-skills special case.
- Every other unmapped item is told to move to
  `config/native/<requested-harness>/<item>`.

The message is always `config item <path> is outside the frozen native/shared
mapping; move it to config/<destination>`. For example, requesting harness `pi`
for an item `AGENTS.md` yields `move it to config/native/pi/AGENTS.md`, and the
same request for `skills/review/SKILL.md` yields
`move it to config/shared/skills/review/SKILL.md`.

The suggested destination is the mapping slot, not a promise that the item is
acceptable there. Following the hint never bypasses the other refusals:

- a root `auth.json` for `pi` is told `move it to config/native/pi/auth.json`,
  and that same path is then refused as credential-bearing
  (`authentication must remain outside C`);
- two source items that would land on one native path still fail as a mapping
  collision;
- privacy and mode checks still apply, and the authentication exclusion is
  unchanged in every case;
- the secret-like path and content scan (`AGENT_CONFIG_REBIND_SECRET_CONTENT`)
  runs only when a rebind is staged, not during ordinary runtime preparation,
  so a moved `.env` or an `AGENTS.md` holding an API key is not caught on a
  plain start; the operator must not rely on the scan there.

Codes are unchanged. `build_native_projection` still raises `AgentConfigError`,
whose code is `INVALID_ARGUMENT`. The P2 home-access boundary carries the same
text into `AgentHomeAccessError`, so the runtime-launch projection
response reports `AGENT_HOME_ACCESS_FAILED` with that message. No new error
code, wire field, or projection mapping version is introduced.

The hint is guidance only. It introduces no automatic migration: the frozen
source manifest is unchanged, no destination directory or file is created, no
item is renamed or copied, and the start still fails. The operator or dispatcher
must move the item explicitly and rebind or restart with the corrected source,
and must first confirm that the item is allowed in C at all; an advised path
does not make a credential-bearing or otherwise forbidden item acceptable.

## Executable controls

- `tests/identity/agents/configuration/test_agent_config_loading.py`
  (`test_t03_unmapped_c_item_names_the_item_and_its_exact_move_target`,
  `test_t03_rejects_unmapped_or_credential_bearing_c_items`)
- `tests/identity/agents/home/migration/p2/test_projection_modes.py`
- `tests/daemon/harnesses/codex/native_home/own_files/test_own_files.py`
- `tests/daemon/harnesses/pi/configuration/launch_trust/test_terminal_launch.py`
- `tests/daemon/harnesses/pi/configuration/launch_trust/test_project_resources.py`
- `tests/daemon/harnesses/pi/configuration/test_pi_real_start.py`
- `tests/daemon/harnesses/pi/configuration/test_pi_runtime_roots.py`

The cases with the installed Pi cover two starts of one conversation, a folder's
extension with and without approval, one request at a rate limit, and explicit
rebind after an actual legacy SDK write.
They use isolated homes and a local model endpoint, no production credentials.
