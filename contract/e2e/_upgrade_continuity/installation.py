"""Private scenario implementation; the entry owns configuration and patch seams.

The explicit live entry mapping avoids a second cache or copied runtime state.
These helpers do not start any scenario during import.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
def run(_entry: dict[str, Any], /, *command, env, cwd):
    rendered = [str(item) for item in command]
    result = _entry['subprocess'].run(
        rendered, cwd=cwd, env=env, text=True,
        stdout=_entry['subprocess'].PIPE, stderr=_entry['subprocess'].STDOUT, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"command failed ({result.returncode}): {' '.join(rendered)}\n"
            f"{result.stdout[-4000:]}"
        )
    return result.stdout


def mobe(_entry: dict[str, Any], /, executable, args, env, *, exits):
    result = _entry['subprocess'].run(
        [str(executable), *args], env=env, text=True,
        capture_output=True, timeout=300, check=False,
    )
    if result.returncode not in exits:
        raise AssertionError(
            f"mobe {' '.join(args)} exited {result.returncode}; "
            f"stdout={result.stdout[-2000:]!r} stderr={result.stderr[-2000:]!r}"
        )
    for line in reversed([ln for ln in result.stdout.splitlines() if ln.strip()]):
        try:
            value = _entry['json'].loads(line)
        except _entry['json'].JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise AssertionError(f"mobe {' '.join(args)} did not emit a JSON object: {result.stdout!r}")


def upgrade_command(_entry: dict[str, Any], /, executable, env) -> list[str]:
    """Probe the old CLI: fixture version stamps do not identify its surface."""
    for command in (["daemon", "upgrade"], ["upgrade"]):
        result = _entry['subprocess'].run(
            [str(executable), *command, "--help"],
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if result.returncode == 0:
            return [*command, "--json"]
    raise AssertionError("old CLI supports neither daemon upgrade nor upgrade")


def init_command(_entry: dict[str, Any], /, executable, env) -> list[str]:
    """Avoid user-service registration wherever the installed CLI supports it."""
    result = _entry['subprocess'].run(
        [str(executable), "init", "--help"],
        env=env, text=True, capture_output=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"init help failed ({result.returncode}): "
            f"{(result.stdout + result.stderr)[-2000:]}"
        )
    service = ["--no-service"] if "--no-service" in result.stdout else []
    return ["init", *service, "--json"]


def _message_send_help(_entry: dict[str, Any], /, executable, env) -> tuple[list[str], str]:
    """Only an absent message group permits probing the legacy send command."""

    result = _entry['subprocess'].run(
        [str(executable), "message", "send", "--help"],
        env=env, text=True, capture_output=True, timeout=30, check=False,
    )
    if result.returncode == 0:
        return ["message", "send"], result.stdout
    diagnostic = result.stdout + result.stderr
    if result.returncode != 2 or "No such command 'message'" not in diagnostic:
        raise AssertionError(
            f"old CLI message send help failed ({result.returncode}): {diagnostic[-2000:]}"
        )
    result = _entry['subprocess'].run(
        [str(executable), "send", "--help"],
        env=env, text=True, capture_output=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"old CLI send help failed ({result.returncode}): "
            f"{(result.stdout + result.stderr)[-2000:]}"
        )
    return ["send"], result.stdout


def message_send_command(_entry: dict[str, Any], /, executable, env) -> list[str]:
    return _message_send_help(_entry, executable, env)[0]


def message_summary_args(_entry: dict[str, Any], /, executable, env, summary: str) -> list[str]:
    """Detect the real old CLI's summary support without a fixture-version guess."""

    _, help_text = _message_send_help(_entry, executable, env)
    return ["--summary", summary] if "--summary" in help_text else []


def message_operator_args(_entry: dict[str, Any], /, executable, env, owner: str, actor: str) -> list[str]:
    """The old CLI's form for the user writing in *actor*'s name, or the plain sender."""

    _, help_text = _message_send_help(_entry, executable, env)
    if "--on-behalf-of" not in help_text:
        return ["--from", actor]
    return ["--from", f"user:{owner}", "--on-behalf-of", actor]


def verify_restart_identity(
    before: dict[str, Any], after: dict[str, Any], live: dict[str, Any], *,
    old_pid: int, old_epoch: str, old_version: str, new_version: str,
) -> str:
    """Legacy CLI projections still require independent serving-generation facts."""
    if not old_epoch or before.get("pid") != old_pid or before.get("version") != old_version:
        raise AssertionError(f"upgrade reported wrong pre-restart facts: {before}")
    new_pid = after.get("pid")
    if not isinstance(new_pid, int) or isinstance(new_pid, bool) or new_pid <= 0 or new_pid == old_pid or after.get("version") != new_version:
        raise AssertionError(f"upgrade reported wrong post-restart facts: {after}")
    if (
        live.get("running") is not True
        or live.get("phase") not in {"serving", "reconciled"}
        or live.get("pid") != new_pid
        or live.get("version") != new_version
    ):
        raise AssertionError(f"independent daemon is not the serving replacement: {live}")
    new_epoch = live.get("epoch")
    if not isinstance(new_epoch, str) or not new_epoch or new_epoch == old_epoch:
        raise AssertionError(f"independent daemon epoch is not fresh: {live}")
    before_has_epoch, after_has_epoch = "epoch" in before, "epoch" in after
    if before_has_epoch != after_has_epoch:
        raise AssertionError("partial CLI epoch projection is not a legacy projection")
    if before_has_epoch and (before["epoch"] != old_epoch or after["epoch"] != new_epoch):
        raise AssertionError("reported CLI epochs do not match independent daemon facts")
    return new_epoch


ISOLATION_SUPERVISION_REASON = "service-account-home-mismatch"


def restart_blocked_by_isolation(
    upgrade: dict[str, Any], *, old_pid: int, old_epoch: str, old_version: str,
) -> dict[str, Any] | None:
    """None when the old CLI restarted; its facts only for the isolated-HOME refusal.

    The supervisor contract refuses any real supervisor command when HOME is
    not the account home, so an isolated run cannot see the automatic restart.
    Exactly that refusal, after a completed upgrade that left the old daemon
    untouched, is returned; every other failure raises.
    """
    if upgrade.get("ok") is True:
        return None
    data = upgrade.get("data")
    restart = data.get("restart") if isinstance(data, dict) else None
    if (
        upgrade.get("code") != "UPGRADE_RESTART_FAILED"
        or not isinstance(restart, dict)
        or data.get("upgradeCompleted") is not True
        or data.get("upgraded") is not True
        or restart.get("supervisionReason") != ISOLATION_SUPERVISION_REASON
        or restart.get("attempted") is not True
        or restart.get("restarted") is not False
        or "after" in restart
        or restart.get("before") != {"pid": old_pid, "epoch": old_epoch, "version": old_version}
    ):
        raise AssertionError(f"mobe upgrade did not report success: {upgrade}")
    return data


def verify_runner_restart(
    live: dict[str, Any], *, old_pid: int, old_epoch: str, new_version: str,
) -> tuple[int, str]:
    """The daemon the runner started after an isolation block is a fresh serving one."""
    pid, epoch = live.get("pid"), live.get("epoch")
    if (
        live.get("running") is not True
        or live.get("phase") not in {"serving", "reconciled"}
        or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == old_pid
        or live.get("version") != new_version
        or not isinstance(epoch, str) or not epoch or epoch == old_epoch
    ):
        raise AssertionError(f"runner restart did not yield a fresh serving daemon: {live}")
    return pid, epoch


def daemon_ps(_entry: dict[str, Any], /, state_dir, *, timeout: float = 30.0):
    """Wait on light readiness before a strict full-state read after restart."""
    deadline = _entry['time'].monotonic() + timeout
    while True:
        probe = _entry['ipc'](state_dir, "ping", {})
        if probe.get("restorePending") is not True:
            result = _entry['ipc'](state_dir, "ps", {})
            if not isinstance(result, dict):
                raise AssertionError(f"daemon ps IPC returned no object result: {result!r}")
            return result
        if _entry['time'].monotonic() >= deadline:
            raise AssertionError(f"daemon restore did not settle within {timeout:g}s: {probe}")
        _entry['time'].sleep(0.2)


def ipc(_entry: dict[str, Any], /, state_dir, method, params, timeout):
    frame: dict[str, object] = {"version": 1, "id": str(_entry['uuid4']()), "method": method}
    if params:
        frame["params"] = params
    client = _entry['socket'].socket(_entry['socket'].AF_UNIX, _entry['socket'].SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(state_dir / "daemon.sock"))
        client.sendall(_entry['json'].dumps(frame).encode("utf-8") + b"\n")
        buffer = bytearray()
        while True:
            chunk = client.recv(65536)
            if not chunk:
                raise AssertionError(f"daemon closed connection during {method}")
            buffer.extend(chunk)
            while b"\n" in buffer:
                line, _, rest = buffer.partition(b"\n")
                buffer = bytearray(rest)
                if not line.strip():
                    continue
                response = _entry['json'].loads(line)
                if response.get("id") != frame["id"]:
                    continue
                if isinstance(response.get("error"), dict):
                    raise AssertionError(f"{method} failed: {response['error']}")
                return response["result"]
    finally:
        client.close()


def git_config(_entry: dict[str, Any], /, path, remote):
    path.write_text(
        "\n".join((
            '[protocol "file"]', "\tallow = always",
            f'[url "{remote.as_uri()}"]',
            f"\tinsteadOf = {_entry['GIT_SOURCE']}",
            f"\tinsteadOf = {_entry['OFFICIAL_GIT_SOURCE']}",
            "[user]", "\tname = mobe upgrade continuity",
            "\temail = mobe-upgrade-continuity@example.invalid", "",
        )),
        encoding="utf-8",
    )


def materialize_revision(_entry: dict[str, Any], /, path, revision, env):
    """Replace the complete tracked tree, including additions and deletions."""

    _entry['run']("git", "read-tree", "--reset", "-u", revision, env=env, cwd=path)


def resolve_upgrade_from(_entry: dict[str, Any], /, seed, host_env):
    """Fetch the promoted OLD tree into ``seed``; return (source, commit).

    Read from the real remote, not a local tag: a checkout's tags are only as
    fresh as its last tag fetch, and CI's checkout fetches ${GITHUB_SHA}
    alone.  Runs with the HOST environment -- the isolated HOME has no
    credentials for the remote -- and before any insteadOf rewrite exists.
    """

    source = _entry['os'].environ.get(_entry['UPGRADE_FROM_ENV'], "").strip() or _entry['UPGRADE_FROM_DEFAULT']
    origin = _entry['run']("git", "remote", "get-url", "origin", env=host_env, cwd=_entry['ROOT']).strip()
    ref = source if _entry['re'].fullmatch(r"[0-9a-f]{40}", source) else f"refs/tags/{source}"
    _entry['run']("git", "fetch", "--no-tags", origin, ref, env=host_env, cwd=seed)
    commit = _entry['run'](
        "git", "rev-parse", "--verify", "FETCH_HEAD^{commit}", env=host_env, cwd=seed
    ).strip()
    return source, commit


def read_desired_state(_entry: dict[str, Any], /, state, installed_python, env):
    """The running daemon's committed desired-state document, read-only.

    Desired state lives only in SQLite (``lifecycle-operations.sqlite3``) in
    every version this scenario installs; the ``desired-state.json.v1`` file
    earlier revisions of this runner read was written only by the 2026-08-13
    tree.  Read through the product's own reverse mapping, run by the
    INSTALLED package's interpreter: the table layout moves between versions
    (the candidate reads columns an older promotion never created), so each
    version must read its own database.  Never construct
    ``DesiredStateStore`` here -- its constructor migrates, i.e. may WRITE to
    the database of the daemon under test.
    """

    document = _entry['json'].loads(
        _entry['run'](installed_python, "-c", _entry['_READ_DESIRED_STATE'], str(state), env=env)
    )
    if not isinstance(document, dict):
        raise AssertionError(f"no committed desired-state document under {state}")
    return document


def channel_protocol_version_at(_entry: dict[str, Any], /, repository, revision, env):
    """The Channel protocol the tree at ``revision`` speaks.

    The old channel is driven by the OLD package, so it must be judged by the
    old tree's constant, not by the candidate's imported one: once a candidate
    bumps the protocol, the upgraded daemon is right to call a held-open old
    client ``legacy_or_unknown``.
    """

    candidates = (
        "src/mobe/kernel/impl/contracts/channels/channel.py",
        "src/mobe/contracts/channel.py",
    )
    present = _entry['run'](
        "git", "ls-tree", "--name-only", revision, "--", *candidates,
        env=env, cwd=repository,
    ).splitlines()
    path = next((path for path in candidates if path in present), None)
    if path is None:
        raise AssertionError(f"{revision[:12]} declares no CHANNEL_PROTOCOL_VERSION")
    source = _entry['run'](
        "git", "show", f"{revision}:{path}", env=env, cwd=repository,
    )
    match = _entry['re'].search(r"(?m)^CHANNEL_PROTOCOL_VERSION\s*=\s*(\d+)\s*$", source)
    if match is None:
        raise AssertionError(
            f"{revision[:12]} declares no CHANNEL_PROTOCOL_VERSION"
        )
    return int(match.group(1))


def seed_remote(_entry: dict[str, Any], /, root, env, host_env):
    remote = root / "remote.git"
    seed = root / "seed"
    _entry['run']("git", "init", "--bare", remote, env=env)
    _entry['run']("git", "clone", "--no-local", _entry['ROOT'], seed, env=env)
    candidate_revision = _entry['run'](
        "git", "rev-parse", "HEAD", env=env, cwd=seed
    ).strip()
    upgrade_from, old_revision = _entry['resolve_upgrade_from'](seed, host_env)
    if old_revision == candidate_revision:
        raise _entry['NoUpgradeDelta'](
            f"{upgrade_from} is the candidate {candidate_revision[:12]}; "
            "there is no upgrade to exercise"
        )
    _entry['run']("git", "checkout", "-B", "dev", "HEAD", env=env, cwd=seed)
    for inherited_tag in _entry['run']("git", "tag", "--list", env=env, cwd=seed).splitlines():
        _entry['run']("git", "tag", "--delete", inherited_tag, env=env, cwd=seed)
    _entry['run']("git", "config", "user.name", "mobe upgrade continuity", env=env, cwd=seed)
    _entry['run'](
        "git", "config", "user.email",
        "mobe-upgrade-continuity@example.invalid", env=env, cwd=seed,
    )
    # The whole promoted tree, unmodified but for its version stamp: the old
    # daemon, its Channel and its own `mobe upgrade` are exactly what a
    # deployment on that promotion runs.
    _entry['materialize_revision'](seed, old_revision, env)
    _entry['write_project_version'](seed / "pyproject.toml", _entry['INITIAL_VERSION'])
    _entry['run']("git", "add", "-A", env=env, cwd=seed)
    _entry['run'](
        "git", "commit", "-m", "test: seed disposable old version", env=env, cwd=seed
    )
    _entry['run']("git", "tag", f"v{_entry['INITIAL_VERSION']}", env=env, cwd=seed)
    _entry['run']("git", "remote", "set-url", "origin", remote, env=env, cwd=seed)
    _entry['run']("git", "push", "origin", "--tags", env=env, cwd=seed)
    return remote, seed, candidate_revision, upgrade_from, old_revision


def push_upgrade(_entry: dict[str, Any], /, seed, candidate_revision, new, env):
    _entry['materialize_revision'](seed, candidate_revision, env)
    project = seed / "pyproject.toml"
    _entry['write_project_version'](project, new)
    _entry['run']("git", "add", "-A", env=env, cwd=seed)
    _entry['run']("git", "commit", "-m", "test: publish disposable upgrade", env=env, cwd=seed)
    commit = _entry['run']("git", "rev-parse", "HEAD", env=env, cwd=seed).strip()
    _entry['run']("git", "tag", f"v{new}", env=env, cwd=seed)
    _entry['run']("git", "push", "origin", f"v{new}", env=env, cwd=seed)
    return commit


def _merge_no_proxy(existing: str | None, hosts: tuple[str, ...]) -> str:
    seen: list[str] = []
    for raw in (existing or "").split(","):
        item = raw.strip()
        if item and item not in seen:
            seen.append(item)
    for host in hosts:
        if host and host not in seen:
            seen.append(host)
    return ",".join(seen)


def wheel_channel_environment(
    env: dict[str, str],
    *,
    base_url: str,
    track: str,
    loopback_host: str,
    python_bin_dir: Path,
) -> dict[str, str]:
    """Return an isolated copy of ``env`` pointed at the local wheel channel."""

    channel_env = dict(env)
    channel_env["MOBE_DL_BASE"] = base_url
    channel_env["MOBE_TRACK"] = track
    bypass = (loopback_host,)
    channel_env["NO_PROXY"] = _merge_no_proxy(channel_env.get("NO_PROXY"), bypass)
    channel_env["no_proxy"] = _merge_no_proxy(channel_env.get("no_proxy"), bypass)
    path_entries = [entry for entry in channel_env.get("PATH", "").split(os.pathsep) if entry]
    python_bin = str(python_bin_dir)
    if python_bin and python_bin not in path_entries:
        path_entries.append(python_bin)
    channel_env["PATH"] = os.pathsep.join(path_entries)
    return channel_env


def verify_install_receipt(
    path: Path,
    *,
    track: str,
    version: str,
    wheel_name: str,
    wheel_sha256: str,
    tool_dir: Path,
) -> dict[str, Any]:
    """Require an exact schema-1 wheel receipt matching the published artifact."""

    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise AssertionError(f"install.sh did not write a readable receipt at {path}: {error}") from error
    if not isinstance(receipt, dict) or receipt.get("schema") != 1:
        raise AssertionError(f"install receipt has unexpected schema: {receipt}")
    install = receipt.get("install")
    if not isinstance(install, dict):
        raise AssertionError(f"install receipt omitted install object: {receipt}")
    expected_digest = wheel_sha256.lower()
    checks = {
        "method": "wheel",
        "track": track,
        "selected_version": version,
        "installed_version": version,
        "wheel_version": version,
        "wheel_asset_name": wheel_name,
        "wheel_sha256_match": "true",
        "digest_verification": "pass",
        "degraded": "false",
    }
    for key, expected in checks.items():
        if install.get(key) != expected:
            raise AssertionError(f"install receipt {key} expected {expected!r}, got {install.get(key)!r}: {receipt}")
    for digest_key in ("wheel_sha256", "wheel_sha256_index"):
        actual = str(install.get(digest_key) or "").lower()
        if actual != expected_digest:
            raise AssertionError(
                f"install receipt {digest_key} expected {expected_digest}, got {actual!r}: {receipt}"
            )
    recorded_tool_dir = install.get("tool_dir")
    if (
        not isinstance(recorded_tool_dir, str)
        or not recorded_tool_dir
        or not Path(recorded_tool_dir).is_absolute()
        or Path(recorded_tool_dir).resolve() != tool_dir.resolve()
    ):
        raise AssertionError(
            f"install receipt tool_dir expected {tool_dir}, got {recorded_tool_dir!r}: {receipt}"
        )
    return receipt


def verify_channel_status(
    status: dict[str, Any],
    *,
    track: str,
    source: str,
    current_version: str,
    available_version: str | None,
    available_wheel: str | None = None,
    available_decision: str | None = None,
    require_error_track: str | None = None,
) -> None:
    """Validate ``mobe daemon upgrade status --json`` against the wheel track."""

    if (
        status.get("ok") is not True
        or status.get("installKind") != "script"
        or status.get("track") != track
        or status.get("source") != source
        or status.get("currentVersion") != current_version
        or status.get("availableVersion") != available_version
    ):
        raise AssertionError(f"daemon upgrade status did not match wheel track {track}: {status}")
    if available_wheel is not None and status.get("availableWheel") != available_wheel:
        raise AssertionError(f"daemon upgrade status reported wrong wheel: {status}")
    if available_decision is not None and status.get("availableDecision") != available_decision:
        raise AssertionError(f"daemon upgrade status reported wrong decision: {status}")
    if require_error_track is not None:
        error_text = str(status.get("availableError") or "")
        if require_error_track not in error_text or "404" not in error_text:
            raise AssertionError(f"daemon upgrade status did not report missing track {require_error_track}: {status}")
    elif status.get("availableError"):
        raise AssertionError(f"daemon upgrade status reported unexpected channel error: {status}")


def verify_track_noop(
    result: dict[str, Any],
    *,
    track: str,
    source: str,
    version: str,
    wheel_name: str,
    wheel_sha256: str,
) -> None:
    """Validate a daemon-quiet script-track upgrade no-op with exact digest."""

    restart = result.get("restart")
    if (
        result.get("ok") is not True
        or result.get("skipped") is True
        or result.get("upgraded") is not False
        or result.get("installKind") != "script"
        or result.get("track") != track
        or result.get("source") != source
        or result.get("installedVersion") != version
        or result.get("resolvedVersion") != version
        or result.get("resolvedWheel") != wheel_name
        or str(result.get("resolvedSha256") or "").lower() != wheel_sha256.lower()
        or result.get("restartRequired") is not False
        or not isinstance(restart, dict)
        or restart.get("attempted") is not False
        or restart.get("restarted") is not False
    ):
        raise AssertionError(f"{track} wheel track did not resolve as a daemon-quiet no-op: {result}")


def verify_track_switch(result: dict[str, Any], *, track: str, receipt_path: Path) -> None:
    """Validate ``mobe config set updateTrack <track> --json``."""

    recorded_path = result.get("path")
    if (
        result.get("ok") is not True
        or result.get("key") != "updateTrack"
        or result.get("value") != track
        or not isinstance(recorded_path, str)
        or not recorded_path
        or Path(recorded_path).resolve() != receipt_path.resolve()
    ):
        raise AssertionError(f"config set updateTrack {track} did not confirm receipt update: {result}")


def verify_missing_track_failure(
    result: dict[str, Any],
    *,
    track: str,
    forbidden_version: str,
) -> None:
    """Require an unpublished track to fail loud with no fallback."""

    error_text = str(result.get("error") or "")
    data = result.get("data")
    if (
        result.get("ok") is not False
        or result.get("code") != "UPGRADE_CHECK_FAILED"
        or track not in error_text
        or "404" not in error_text
        or forbidden_version in error_text
        or not isinstance(data, dict)
        or data.get("track") != track
        or "resolvedVersion" in result
        or "resolvedWheel" in result
        or result.get("upgraded") is True
    ):
        raise AssertionError(f"missing {track} wheel track fell back or failed wrong: {result}")


def _require_unchanged_epoch(_entry: dict[str, Any], env: dict[str, str], expected_epoch: str, stage: str) -> None:
    observed = str(_entry['ps'](env)["daemon"].get("epoch") or "")
    if observed != expected_epoch:
        raise AssertionError(f"{stage} restarted or disturbed the daemon: {expected_epoch} -> {observed}")


def verify_post_cutover_wheel_track(
    _entry: dict[str, Any],
    /,
    *,
    uv: str,
    seed: Path,
    root: Path,
    tool_dir: Path,
    executable: Path,
    env: dict[str, str],
    new_version: str,
    new_epoch: str,
) -> dict[str, str]:
    """Exercise post-cutover install.sh wheel track, receipt/digest, status/no-op, and anti-fallback."""

    wheel_path, wheel_sha256 = _entry['build_wheel'](uv, seed, root / "wheels" / "candidate", env)
    if not wheel_path.name.startswith(f"mobe-{new_version}-") or not wheel_path.name.endswith(".whl"):
        raise AssertionError(f"candidate wheel name does not match {new_version}: {wheel_path.name}")
    receipt_path = Path(env["XDG_CONFIG_HOME"]) / "mobe" / "install.json"
    python_bin_dir = Path(_entry['sys'].executable).resolve().parent

    with _entry['LoopbackWheelChannel']() as channel:
        published_digest = channel.publish("stable", wheel_path)
        if published_digest != wheel_sha256:
            raise AssertionError(
                f"published wheel digest mismatch: built={wheel_sha256} published={published_digest}"
            )
        channel_env = wheel_channel_environment(
            env,
            base_url=channel.base_url,
            track="stable",
            loopback_host=_entry['loopback_host'](),
            python_bin_dir=python_bin_dir,
        )
        stable_source = f"{channel.base_url}/wheel/stable"
        nightly_source = f"{channel.base_url}/wheel/nightly"

        _entry['run']("sh", _entry['INSTALL_SCRIPT'], env=channel_env)
        verify_install_receipt(
            receipt_path,
            track="stable",
            version=new_version,
            wheel_name=wheel_path.name,
            wheel_sha256=wheel_sha256,
            tool_dir=tool_dir,
        )
        _require_unchanged_epoch(_entry, env, new_epoch, "install.sh wheel-track install")

        stable_status = _entry['mobe'](executable, ["daemon", "upgrade", "status", "--json"], channel_env)
        verify_channel_status(
            stable_status,
            track="stable",
            source=stable_source,
            current_version=new_version,
            available_version=new_version,
            available_wheel=wheel_path.name,
            available_decision="current",
        )
        track_noop = _entry['mobe'](executable, ["daemon", "upgrade", "--json"], channel_env)
        verify_track_noop(
            track_noop,
            track="stable",
            source=stable_source,
            version=new_version,
            wheel_name=wheel_path.name,
            wheel_sha256=wheel_sha256,
        )
        _require_unchanged_epoch(_entry, env, new_epoch, "stable wheel-track no-op")

        switched = _entry['mobe'](
            executable, ["config", "set", "updateTrack", "nightly", "--json"], channel_env
        )
        verify_track_switch(switched, track="nightly", receipt_path=receipt_path)
        verify_install_receipt(
            receipt_path,
            track="nightly",
            version=new_version,
            wheel_name=wheel_path.name,
            wheel_sha256=wheel_sha256,
            tool_dir=tool_dir,
        )
        nightly_status = _entry['mobe'](executable, ["daemon", "upgrade", "status", "--json"], channel_env)
        verify_channel_status(
            nightly_status,
            track="nightly",
            source=nightly_source,
            current_version=new_version,
            available_version=None,
            require_error_track="nightly",
        )
        antifallback = _entry['mobe'](
            executable, ["daemon", "upgrade", "--json"], channel_env, exits=(1,)
        )
        verify_missing_track_failure(antifallback, track="nightly", forbidden_version=new_version)
        _require_unchanged_epoch(_entry, env, new_epoch, "missing nightly wheel-track probe")

        restored = _entry['mobe'](
            executable, ["config", "set", "updateTrack", "stable", "--json"], channel_env
        )
        verify_track_switch(restored, track="stable", receipt_path=receipt_path)
        verify_install_receipt(
            receipt_path,
            track="stable",
            version=new_version,
            wheel_name=wheel_path.name,
            wheel_sha256=wheel_sha256,
            tool_dir=tool_dir,
        )
        _require_unchanged_epoch(_entry, env, new_epoch, "stable wheel-track restore")

    return {"wheel": wheel_path.name, "sha256": wheel_sha256, "track": "stable"}
