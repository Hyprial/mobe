# CLI black-box contract

This suite runs against an installed `mobe` executable and asserts only public
JSON output and exit semantics. It has no Node or Python package dependencies.

## Safety boundary

- `help`, `version`, `log`, `send`, `ack`, `logout`, and the no-daemon discovery
  checks run with fresh temporary `MOBE_HOME`, `HARNESS_STATE_DIR`, and npm
  cache paths.
- The isolated environment sets `MOBE_DAEMON_AUTOSTART=0`. Since the CLI starts
  the daemon implicitly before a business command's request (see "Implicit
  daemon start" in `contract/cli/README.md`), that documented opt-out is what
  keeps the isolated checks away from a running daemon.
- `send`, `ack` and `targets` are deliberately exercised only against the
  isolated, non-running daemon with implicit start off. Their contract is an
  explicit `DAEMON_UNAVAILABLE` failure that names the socket, before any
  delivery, acknowledgement or discovery can occur.
- One check turns implicit start back on, and only while the isolated home has
  no `node-id` file and no daemon socket: `message targets` must then fail
  before spawning anything, with `NODE_ID_NOT_CONFIGURED` and `data.path`
  naming the home's `node-id`, and must leave neither a node id nor a socket
  behind.
- The isolated environment drops any `MOBE_NODE_ID` the caller exported. The
  isolated home's node id is only its `node-id` file, which the runner
  controls; an inherited `MOBE_NODE_ID` would let the check above start a real
  isolated daemon.
- The default suite also runs live `daemon status`, `doctor`, `message targets`
  and `host list`. They read a daemon the runner starts in its temporary home
  (with a synthetic `node-id` sentinel, after the no-node-id check), never an
  installed or production daemon. `ps` is retired; `daemon status --json`
  carries only the daemon portion, and status refresh, forwarding and zenoh
  counters are checked by `contract/daemon-lifecycle`.
- Apart from the logout check below, the isolated checks (`--isolated-only`)
  never start a daemon: they never call `init`, `start`, `attach`, `down`,
  `upgrade`, track mutation, channel mutation, agent mutation, or inbox
  pruning, and implicit start is either off or unable to spawn a daemon. The
  logout contract creates only synthetic user-login, device-key, agent-credential and
  node-id sentinels in the temporary home, then proves logout removes only the
  login state. Logout is one daemon `auth.logout`, so that check starts the
  isolated daemon (without `MOBE_OWNER`, as a logged-in home runs), stops it
  with `daemon stop` and removes the node-id sentinel before the next check. It
  never copies production credentials or daemon state into its fixture.
- Output reports only check names, never connector records, target records,
  doctor details, log bodies, or credential paths.

## Run

```sh
./contract/cli-blackbox/run.sh
```

The wrapper uses the same interpreter order as `contract/run-all.sh`:
`MOBE_PYTHON`, repository `.venv`, non-empty `VIRTUAL_ENV`, then `python3`. This
standalone dependency-free corpus requires Python >=3.12 but does not require
the mobe project dependencies, so it remains usable against the TS reference.
If the `cli-blackbox/` directory is copied without the repository resolver, its
wrapper retains the portable `MOBE_PYTHON`-or-`python3` fallback and performs
the same strict file, executable, identity, and version validation. Copy the
whole directory, not `run.py` alone: `run.py` imports its sibling modules
(`logout_check.py`), which `run.sh` finds next to it.

Select another implementation without changing the suite:

```sh
./contract/cli-blackbox/run.sh --mobe /path/to/python/mobe
```

CLI selection is `--mobe`, then `MOBE_BIN`, then `mobe` on PATH. This standalone
entry point intentionally does not select the repository `.venv/bin/mobe`;
the aggregate `contract/run-all.sh` adds that repository default before PATH.

The sealed TS reference at `dev@71ea88c` has the versioned doctor schema. Its
strict gate is:

```sh
./contract/cli-blackbox/run.sh --mobe /path/to/71ea88c/dist/cli.js --doctor-schema sealed
```

`--doctor-schema auto` is the default because the globally installed 0.3.3
binary can predate the final source build. Auto mode fully validates whichever
known schema is emitted; it does not weaken the selected schema's assertions.
The Python equivalence gate should use `--doctor-schema sealed`.

For hermetic CI without a live reference daemon or network:

```sh
./contract/cli-blackbox/run.sh --isolated-only
```

### Prerequisite: the CLI under test can start its daemon

The logout check starts the isolated daemon, even with `--isolated-only`. The
Python daemon fails closed when it cannot import its compiled actor engine
`mobe._core.actors`. That module is build output (`src/mobe/_core/*.so` is not
tracked), so it exists only in a checkout that was built, for example by
`uv sync` in that checkout or `MOBE_BUILD_NATIVE=1 uv sync --reinstall-package mobe`.

Run the suite from a checkout's own synced `.venv`. A fresh `git worktree`
that borrows another checkout's `.venv` and points `PYTHONPATH` at its own
`src` loads an unbuilt tree: the CLI works, but logout fails with
`DAEMON_START_FAILED` and `recentLog: null`. The cause is written only to the
isolated `daemon-launch.log`, which the runner deletes with its temporary
home (KP-086). Check the selection before running, with the same
`PYTHONPATH` the suite will see:

```sh
"$MOBE_PYTHON" -c 'import mobe, mobe._core.actors; print(mobe.__file__)'
```

The live checks are environmental schema checks: `doctor.ok` may be either
true or false. In sealed schema v1 every row has one of four statuses, `ok`,
`warn`, `fail` or `unknown` (a check that could not be asked at all; it never
counts as `ok`). `summary` always counts all four, every non-ok row must carry
an executable action, and the exit status (also reported as `exitCode`) is 1
when any row fails, otherwise 10 when any row is `unknown`, otherwise 0.
`doctor.ok` is true exactly when the exit status is 0. In the legacy schema
`ok` equals the conjunction of check results and the exit is 0 or 1. This keeps
registry or network outages from being mistaken for a JSON contract regression.

Every other command's exit status agrees with `ok`: `ok:false` exits 1,
argument errors exit 2, and success exits 0. Doctor's 10 (incomplete: nothing
failed but not every check could be asked) is the one documented exception.

Interactive Codex credential failures expose the typed remediation envelope in
[`codex-credential-preflight.md`](codex-credential-preflight.md).
