from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[4]
RUNNER_PATH = ROOT / "contract" / "e2e" / "run-upgrade-continuity.py"
SCENARIO_INVENTORY = ROOT / "contract" / "e2e" / "scenarios.json"
def load_runner():  # type: ignore[no-untyped-def]
    scenario_dir = str(RUNNER_PATH.parent)
    if scenario_dir not in sys.path:
        sys.path.insert(0, scenario_dir)
    spec = importlib.util.spec_from_file_location(
        "upgrade_continuity_e2e_runner", RUNNER_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def test_git_config_rewrites_the_pre_channel_upgrade_sources(tmp_path: Path) -> None:
    """The old revision under test still resolves tags; redirect both its sources."""

    runner = load_runner()
    config = tmp_path / "gitconfig"
    runner.git_config(config, tmp_path / "seed")
    text = config.read_text(encoding="utf-8")

    for url in (runner.GIT_SOURCE, runner.OFFICIAL_GIT_SOURCE):
        assert f"\n\tinsteadOf = {url}\n" in f"\n{text}", (
            f"git_config() does not rewrite pre-channel upgrade source {url}"
        )


def test_materialize_revision_replaces_the_entire_source_tree(tmp_path: Path) -> None:
    runner = load_runner()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "E2E test")
    git(repo, "config", "user.email", "e2e@example.invalid")
    (repo / "shared.txt").write_text("old\n", encoding="utf-8")
    (repo / "old-only.txt").write_text("remove me\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "old")
    old_revision = git(repo, "rev-parse", "HEAD")

    (repo / "shared.txt").write_text("candidate\n", encoding="utf-8")
    (repo / "old-only.txt").unlink()
    (repo / "candidate-only.txt").write_text("add me\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "candidate")
    candidate_revision = git(repo, "rev-parse", "HEAD")

    runner.materialize_revision(repo, old_revision, dict(os.environ))
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "old\n"
    assert (repo / "old-only.txt").is_file()
    assert not (repo / "candidate-only.txt").exists()

    runner.materialize_revision(repo, candidate_revision, dict(os.environ))
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "candidate\n"
    assert not (repo / "old-only.txt").exists()
    assert (repo / "candidate-only.txt").is_file()


def test_channel_actor_uses_the_old_daemon_local_identity() -> None:
    runner = load_runner()
    assert runner.local_channel_actor(
        {"owner": "alice", "nodeId": "node-1"}
    ) == "agent:alice:node-1:channel-probe"
    for invalid in (
        {"owner": "alice"},
        {"owner": "foreign:owner", "nodeId": "node-1"},
        {"owner": "alice", "nodeId": "foreign:node"},
    ):
        try:
            runner.local_channel_actor(invalid)
        except AssertionError:
            pass
        else:
            raise AssertionError(f"invalid daemon identity was accepted: {invalid}")


def _repo_with_origin(tmp_path: Path) -> tuple[Path, Path]:
    """A work repo whose `origin` is a bare repo, like a CI checkout."""

    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "dev", str(work)], check=True)
    git(work, "config", "user.name", "t")
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "remote", "add", "origin", str(origin))
    return origin, work


def _commit_channel_contract(work: Path, protocol: int, message: str) -> str:
    contract = work / "src" / "mobe" / "contracts" / "channel.py"
    contract.parent.mkdir(parents=True, exist_ok=True)
    contract.write_text(
        f"# {message}\nCHANNEL_PROTOCOL_VERSION = {protocol}\n", encoding="utf-8"
    )
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", message)
    return git(work, "rev-parse", "HEAD")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


CANONICAL = "agent:alice:node-1:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"


def _channel_entry(listings):  # type: ignore[no-untyped-def]
    polls = iter(listings)
    last: list[object] = []

    def ps(_env):  # type: ignore[no-untyped-def]
        nonlocal last
        last = next(polls, last)
        return {"interactiveSessions": last}

    return {"ps": ps, "time": _Clock()}


def test_channel_actor_is_the_registry_address_once_the_session_is_listed() -> None:
    identity = load_runner()._identity_impl
    reads: list[str] = []
    entry = _channel_entry([[], [{"sessionRef": "ref-1", "actor": CANONICAL}]])

    def read_identity():  # type: ignore[no-untyped-def]
        reads.append("read")
        return {"uri": CANONICAL}

    actor = identity.registered_channel_actor(
        entry, {}, session_ref="ref-1", read_identity=read_identity
    )

    assert actor == CANONICAL
    assert reads == ["read"]


def test_channel_listed_under_another_address_is_refused() -> None:
    identity = load_runner()._identity_impl
    entry = _channel_entry([[{"sessionRef": "ref-1", "actor": "agent:alice:node-1:channel-probe"}]])

    with pytest.raises(AssertionError, match="not its registry address"):
        identity.registered_channel_actor(
            entry, {}, session_ref="ref-1", read_identity=lambda: {"uri": CANONICAL}
        )


def test_channel_never_listed_fails_without_reading_the_registry() -> None:
    identity = load_runner()._identity_impl
    entry = _channel_entry([[{"sessionRef": "other", "actor": CANONICAL}]])

    def read_identity():  # type: ignore[no-untyped-def]
        raise AssertionError("registry read before the session was listed")

    with pytest.raises(AssertionError, match="never listed the Channel session ref-1"):
        identity.registered_channel_actor(
            entry, {}, session_ref="ref-1", read_identity=read_identity, timeout=1.0
        )


OLD = {"pid": 2809, "epoch": "e-old", "version": "0.4.0.dev0"}


def _isolation_refusal(**changes):  # type: ignore[no-untyped-def]
    restart = {
        "attempted": True, "restarted": False, "before": dict(OLD),
        "supervision": "lost", "supervisionReason": "service-account-home-mismatch",
    }
    data = {
        "upgradeCompleted": True, "upgraded": True, "resolvedTag": "v0.4.0",
        "resolvedCommit": "c" * 40, "restart": restart,
    }
    upgrade = {"ok": False, "code": "UPGRADE_RESTART_FAILED", "data": data}
    for path, value in changes.items():
        target = upgrade
        *parents, leaf = path.split("__")
        for key in parents:
            target = target[key]
        if value is _DROP:
            target.pop(leaf)
        else:
            target[leaf] = value
    return upgrade


_DROP = object()


def _refusal(upgrade):  # type: ignore[no-untyped-def]
    return load_runner().restart_blocked_by_isolation(
        upgrade, old_pid=OLD["pid"], old_epoch=OLD["epoch"], old_version=OLD["version"]
    )


def test_a_restarted_upgrade_is_not_an_isolation_block() -> None:
    assert _refusal({"ok": True, "upgraded": True, "restart": {"restarted": True}}) is None


def test_only_the_supervisor_home_mismatch_after_a_completed_upgrade_is_blocked() -> None:
    upgrade = _isolation_refusal()

    assert _refusal(upgrade) is upgrade["data"]


@pytest.mark.parametrize("changes", [
    {"code": "UPGRADE_FAILED"},
    {"data__upgradeCompleted": False},
    {"data__upgradeCompleted": _DROP},
    {"data__upgraded": False},
    {"data__restart__supervisionReason": "service-manager-unavailable"},
    {"data__restart__supervisionReason": _DROP},
    {"data__restart__attempted": False},
    {"data__restart__restarted": True},
    {"data__restart__after": {"pid": 3000, "version": "0.4.0"}},
    {"data__restart__before": {**OLD, "pid": 1}},
    {"data__restart__before": {**OLD, "epoch": "e-other"}},
    {"data__restart__before": {**OLD, "version": "0.3.9"}},
    {"data": _DROP},
])
def test_every_other_upgrade_failure_still_fails(changes) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(AssertionError):
        _refusal(_isolation_refusal(**changes))


def _live(**changes):  # type: ignore[no-untyped-def]
    return {"running": True, "phase": "serving", "pid": 3100, "epoch": "e-new",
            "version": "0.4.0", **changes}


def test_runner_restart_reports_the_fresh_serving_daemon() -> None:
    assert load_runner().verify_runner_restart(
        _live(), old_pid=OLD["pid"], old_epoch=OLD["epoch"], new_version="0.4.0"
    ) == (3100, "e-new")


@pytest.mark.parametrize("changes", [
    {"running": False}, {"phase": "starting"}, {"pid": OLD["pid"]}, {"pid": True},
    {"epoch": OLD["epoch"]}, {"epoch": ""}, {"version": OLD["version"]},
])
def test_runner_restart_refuses_a_stale_or_unready_daemon(changes) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(AssertionError):
        load_runner().verify_runner_restart(
            _live(**changes), old_pid=OLD["pid"], old_epoch=OLD["epoch"], new_version="0.4.0"
        )


def test_default_upgrade_start_is_the_first_release_after_the_rename() -> None:
    runner = load_runner()

    assert runner.UPGRADE_FROM_DEFAULT == "v0.5.5.5"
    assert runner.UPGRADE_FROM_ENV == "MOBE_E2E_UPGRADE_FROM"


def test_upgrade_from_reads_the_promoted_tag_from_the_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = load_runner()
    _origin, work = _repo_with_origin(tmp_path)
    tag = runner.UPGRADE_FROM_DEFAULT
    promoted = _commit_channel_contract(work, 2, "promoted")
    git(work, "tag", tag, promoted)
    git(work, "push", "-q", "origin", "dev", f"refs/tags/{tag}")
    _commit_channel_contract(work, 2, "candidate")
    # The remote's tag is the authority: a stale local tag must not win.
    git(work, "tag", "-f", tag, "HEAD")
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", "--no-local", str(work), str(seed)], check=True)
    monkeypatch.setattr(runner, "ROOT", work)
    monkeypatch.delenv(runner.UPGRADE_FROM_ENV, raising=False)

    source, commit = runner.resolve_upgrade_from(seed, dict(os.environ))

    assert (source, commit) == (tag, promoted)


def test_no_upgrade_delta_when_the_promoted_tree_is_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = load_runner()
    _origin, work = _repo_with_origin(tmp_path)
    tag = runner.UPGRADE_FROM_DEFAULT
    candidate = _commit_channel_contract(work, 2, "only")
    git(work, "tag", tag, candidate)
    git(work, "push", "-q", "origin", "dev", f"refs/tags/{tag}")
    monkeypatch.setattr(runner, "ROOT", work)
    monkeypatch.delenv(runner.UPGRADE_FROM_ENV, raising=False)
    root = tmp_path / "scenario"
    root.mkdir()

    with pytest.raises(runner.NoUpgradeDelta, match="no upgrade to exercise"):
        runner.seed_remote(root, dict(os.environ), dict(os.environ))


def test_old_channel_is_judged_by_the_old_trees_protocol(tmp_path: Path) -> None:
    runner = load_runner()
    _origin, work = _repo_with_origin(tmp_path)
    old = _commit_channel_contract(work, 2, "old")
    new = _commit_channel_contract(work, 3, "new")
    env = dict(os.environ)

    assert runner.channel_protocol_version_at(work, old, env) == 2
    assert runner.channel_protocol_version_at(work, new, env) == 3


def test_extracted_kernel_channel_protocol_is_read(tmp_path: Path) -> None:
    runner = load_runner()
    _origin, work = _repo_with_origin(tmp_path)
    _commit_channel_contract(work, 2, "legacy")
    destination = work / "src/mobe/kernel/impl/contracts/channels/channel.py"
    destination.parent.mkdir(parents=True)
    (work / "src/mobe/contracts/channel.py").rename(destination)
    destination.write_text("CHANNEL_PROTOCOL_VERSION = 4\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "extracted")
    assert runner.channel_protocol_version_at(work, "HEAD", dict(os.environ)) == 4


def test_desired_state_missing_dependency_does_not_fall_back_to_legacy() -> None:
    import builtins

    runner = load_runner()
    original_import = builtins.__import__

    def missing_dependency(name, *args, **kwargs):
        if name == "mobe.core.runtime.agent.desired_state.sqlite":
            raise ModuleNotFoundError("missing nested dependency", name="nested_dependency")
        return original_import(name, *args, **kwargs)

    with pytest.raises(ModuleNotFoundError) as caught:
        exec(runner._READ_DESIRED_STATE, {"__builtins__": {**vars(builtins), "__import__": missing_dependency}})
    assert caught.value.name == "nested_dependency"


def test_desired_state_legacy_parent_uses_legacy_reader(capsys, monkeypatch, tmp_path) -> None:
    import builtins
    from types import SimpleNamespace

    runner = load_runner()
    monkeypatch.setattr("sys.argv", ["read-desired-state", str(tmp_path / "state.sqlite")])
    original_import = builtins.__import__
    calls = []

    def legacy_import(name, *args, **kwargs):
        calls.append(name)
        if name == "mobe.core.runtime.agent.desired_state.sqlite":
            raise ModuleNotFoundError("old package has no impl", name="mobe.core.app")
        if name == "mobe.daemon.desired_state_sqlite":
            return SimpleNamespace(DesiredStateSqliteShadow=lambda db: SimpleNamespace(read_document=lambda: {"providers": []}))
        if name == "mobe.daemon.state_db":
            return SimpleNamespace(StateDatabase=lambda path: path)
        return original_import(name, *args, **kwargs)

    exec(runner._READ_DESIRED_STATE, {"__builtins__": {**vars(builtins), "__import__": legacy_import}})
    assert "mobe.daemon.desired_state_sqlite" in calls
    assert json.loads(capsys.readouterr().out) == {"providers": []}


def test_desired_state_of_0_5_5_5_takes_the_database_from_core_app(capsys, monkeypatch, tmp_path) -> None:
    """v0.5.5.5 has the current reader, and ``StateDatabase`` still in ``mobe.core.app.state_db``."""
    import builtins
    from types import SimpleNamespace

    runner = load_runner()
    monkeypatch.setattr("sys.argv", ["read-desired-state", str(tmp_path)])
    original_import = builtins.__import__

    def import_0_5_5_5(name, *args, **kwargs):
        if name == "mobe.core.runtime.agent.desired_state.sqlite":
            return SimpleNamespace(DesiredStateSqliteShadow=lambda db: SimpleNamespace(read_document=lambda: {"from": db}))
        if name == "mobe.kernel":
            raise ImportError("cannot import name 'StateDatabase' from 'mobe.kernel'", name="mobe.kernel")
        if name == "mobe.core.app.state_db":
            return SimpleNamespace(StateDatabase=lambda path: path.name)
        return original_import(name, *args, **kwargs)

    exec(runner._READ_DESIRED_STATE, {"__builtins__": {**vars(builtins), "__import__": import_0_5_5_5}})
    assert json.loads(capsys.readouterr().out) == {"from": "lifecycle-operations.sqlite3"}


def test_a_tree_without_a_channel_protocol_is_an_error(tmp_path: Path) -> None:
    runner = load_runner()
    _origin, work = _repo_with_origin(tmp_path)
    contract = work / "src" / "mobe" / "contracts" / "channel.py"
    contract.parent.mkdir(parents=True)
    contract.write_text("# no constant here\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "bare")

    with pytest.raises(AssertionError, match="declares no CHANNEL_PROTOCOL_VERSION"):
        runner.channel_protocol_version_at(work, "HEAD", dict(os.environ))


def test_isolated_environment_keeps_the_scenario_off_the_host() -> None:
    # The macos-host runner is a production host: the throwaway daemon must
    # not join its mesh, and an inherited PYTHONPATH (which outranks
    # site-packages) must not let the installed OLD daemon import the
    # candidate's source.
    entry = RUNNER_PATH.read_text(encoding="utf-8")
    assert "return _scenario_impl.main(" in entry
    source = (RUNNER_PATH.parent / "_upgrade_continuity/scenario.py").read_text(encoding="utf-8")

    assert '"MOBE_PEER_DISCOVERY": "0"' in source
    leaks = source[source.index("for leak in ("): source.index("env.pop(leak, None)")]
    assert '"PYTHONPATH"' in leaks


def test_upgrade_scenarios_distinguish_wheel_and_legacy_installations() -> None:
    inventory = json.loads(SCENARIO_INVENTORY.read_text(encoding="utf-8"))
    scenarios = {item["id"]: item for item in inventory["scenarios"]}

    install = " ".join(scenarios["E2E-005"]["assertions"])
    for expected in ("install.sh", "SHA256SUMS", "install.json", "no-op", "UPGRADE_CHECK_FAILED"):
        assert expected in install
    assert "tag" not in install.split()

    upgrade_assertions = " ".join(scenarios["E2E-010"]["assertions"])
    assert "v0.4.0 tag" in upgrade_assertions
    assert "dev commit" not in upgrade_assertions
    assert "install.sh" in upgrade_assertions and "SHA256SUMS" in upgrade_assertions
    assert "automatically restarts" in upgrade_assertions
    assert "before and after restart" in upgrade_assertions
    assert "without restarting" not in upgrade_assertions


def _host_wheel_name(version: str) -> str:
    system, machine = platform.system(), platform.machine()
    if system == "Darwin" and machine in ("arm64", "x86_64"):
        tag = f"macosx_13_0_{machine}"
    elif system == "Linux" and machine in ("x86_64", "aarch64"):
        tag = f"manylinux_2_17_{machine}"
    else:
        pytest.skip(f"install.sh is unavailable on {system}/{machine}")
    return f"mobe-{version}-cp312-abi3-{tag}.whl"


def test_post_cutover_scenario_uses_wheel_channel_instead_of_git_track_tags() -> None:
    entry = RUNNER_PATH.read_text(encoding="utf-8")
    scenario = (RUNNER_PATH.parent / "_upgrade_continuity" / "scenario.py").read_text(encoding="utf-8")
    doc = (RUNNER_PATH.parent / "10-upgrade-continuity.md").read_text(encoding="utf-8")

    assert "from _runner_shared.wheel_channel import" in entry
    assert "INSTALL_SCRIPT = ROOT / \"install.sh\"" in entry
    assert "'verify_post_cutover_wheel_track': verify_post_cutover_wheel_track," in entry

    assert "refs/tags/stable" not in scenario
    assert '"updateTrack":"stable"' not in scenario
    assert '"updateTrack":"nightly"' not in scenario
    assert '"XDG_CONFIG_HOME":' in scenario
    leaks = scenario[scenario.index("for leak in ("): scenario.index("env.pop(leak, None)")]
    assert '"MOBE_DL_BASE"' in leaks
    assert '"MOBE_TRACK"' in leaks
    assert "_entry['verify_post_cutover_wheel_track'](" in scenario
    for preserved_check in (
        "upgrade-auto-restart",
        "registry-identity-continuity",
        "track-resolution",
        "old-channel-rejected",
        "connectors-recovered",
        "session-agent-quiescent",
        "session-reregistered",
        "legacy-rows-readable",
        "messages-no-loss",
        "post-upgrade-send",
    ):
        assert f'"{preserved_check}"' in scenario

    assert "install.sh" in doc
    assert "MOBE_DL_BASE" in doc
    assert "install.json" in doc
    assert "mobe daemon upgrade status" in doc
    assert "mobe config set updateTrack" in doc


def test_wheel_channel_environment_isolates_dl_base_proxy_and_python_path(tmp_path: Path) -> None:
    runner = load_runner()
    host = runner.loopback_host()
    base_url = f"http://{host}:43210"
    py_bin = tmp_path / "py312-bin"
    py_bin.mkdir()
    base_env = {
        "PATH": "/usr/bin:/bin",
        "NO_PROXY": f"retained,{host}",
        "no_proxy": "retained",
    }

    channel_env = runner._installation_impl.wheel_channel_environment(
        base_env,
        base_url=base_url,
        track="stable",
        loopback_host=host,
        python_bin_dir=py_bin,
    )

    assert "MOBE_DL_BASE" not in base_env
    assert channel_env["MOBE_DL_BASE"] == base_url
    assert channel_env["MOBE_TRACK"] == "stable"
    for key in ("NO_PROXY", "no_proxy"):
        items = [part for part in channel_env[key].split(",") if part]
        assert {"retained", host}.issubset(items)
        assert len(items) == len(set(items))
    path_parts = channel_env["PATH"].split(os.pathsep)
    assert path_parts[0] == "/usr/bin"
    assert str(py_bin) in path_parts


def _valid_receipt(tool_dir: Path, *, track: str = "stable", sha256: str | None = None) -> dict[str, object]:
    digest = sha256 or ("a" * 64)
    return {
        "schema": 1,
        "install": {
            "track": track,
            "method": "wheel",
            "installed_at": "2026-12-16T00:00:00Z",
            "selected_version": "0.4.0",
            "installed_version": "0.4.0",
            "wheel_version": "0.4.0",
            "wheel_asset_name": "mobe-0.4.0-cp312-abi3-macosx_13_0_arm64.whl",
            "wheel_sha256": digest,
            "wheel_sha256_index": digest,
            "wheel_sha256_match": "true",
            "digest_verification": "pass",
            "degraded": "false",
            "tool_dir": str(tool_dir),
        },
    }


def test_verify_install_receipt_accepts_valid_schema_and_rejects_drift(tmp_path: Path) -> None:
    runner = load_runner()
    tool_dir = tmp_path / "tools"
    tool_dir.mkdir()
    receipt_path = tmp_path / "install.json"
    digest = "a" * 64
    wheel_name = "mobe-0.4.0-cp312-abi3-macosx_13_0_arm64.whl"

    valid = _valid_receipt(tool_dir, sha256=digest)
    receipt_path.write_text(json.dumps(valid), encoding="utf-8")
    observed = runner._installation_impl.verify_install_receipt(
        receipt_path,
        track="stable",
        version="0.4.0",
        wheel_name=wheel_name,
        wheel_sha256=digest,
        tool_dir=tool_dir,
    )
    assert observed == valid

    mutations = [
        ("schema", 2),
        ("install.method", "git"),
        ("install.track", "nightly"),
        ("install.installed_version", "0.3.9"),
        ("install.wheel_asset_name", "mobe-0.4.0-py3-none-any.whl"),
        ("install.wheel_sha256", "b" * 64),
        ("install.wheel_sha256_index", "b" * 64),
        ("install.wheel_sha256_match", "false"),
        ("install.digest_verification", "fail"),
        ("install.degraded", "true"),
        ("install.tool_dir", str(tmp_path / "other")),
    ]
    for path, bad_value in mutations:
        broken = _valid_receipt(tool_dir, sha256=digest)
        if path == "schema":
            broken["schema"] = bad_value
        else:
            _, field = path.split(".", 1)
            broken["install"][field] = bad_value  # type: ignore[index]
        receipt_path.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(AssertionError):
            runner._installation_impl.verify_install_receipt(
                receipt_path,
                track="stable",
                version="0.4.0",
                wheel_name=wheel_name,
                wheel_sha256=digest,
                tool_dir=tool_dir,
            )


def test_verify_channel_status_noop_and_missing_track_contracts() -> None:
    runner = load_runner()
    host = runner.loopback_host()
    source = f"http://{host}:43210/wheel/stable"
    nightly_source = f"http://{host}:43210/wheel/nightly"
    wheel_name = "mobe-0.4.0-cp312-abi3-macosx_13_0_arm64.whl"
    digest = "c" * 64

    status = {
        "ok": True,
        "installKind": "script",
        "track": "stable",
        "source": source,
        "currentVersion": "0.4.0",
        "availableVersion": "0.4.0",
        "availableWheel": wheel_name,
        "availableDecision": "current",
    }
    runner._installation_impl.verify_channel_status(
        status,
        track="stable",
        source=source,
        current_version="0.4.0",
        available_version="0.4.0",
        available_wheel=wheel_name,
        available_decision="current",
    )
    for key, value in (
        ("installKind", "developer-vcs"),
        ("track", "nightly"),
        ("availableDecision", "upgrade"),
        ("availableError", "HTTP 500"),
    ):
        with pytest.raises(AssertionError):
            runner._installation_impl.verify_channel_status(
                {**status, key: value},
                track="stable",
                source=source,
                current_version="0.4.0",
                available_version="0.4.0",
                available_wheel=wheel_name,
                available_decision="current",
            )

    runner._installation_impl.verify_channel_status(
        {
            "ok": True,
            "installKind": "script",
            "track": "nightly",
            "source": nightly_source,
            "currentVersion": "0.4.0",
            "availableVersion": None,
            "availableError": "SHA256SUMS missing for track nightly (HTTP 404)",
        },
        track="nightly",
        source=nightly_source,
        current_version="0.4.0",
        available_version=None,
        require_error_track="nightly",
    )

    noop = {
        "ok": True,
        "upgraded": False,
        "installKind": "script",
        "track": "stable",
        "source": source,
        "installedVersion": "0.4.0",
        "resolvedVersion": "0.4.0",
        "resolvedWheel": wheel_name,
        "resolvedSha256": digest,
        "restartRequired": False,
        "restart": {"attempted": False, "restarted": False},
    }
    runner._installation_impl.verify_track_noop(
        noop,
        track="stable",
        source=source,
        version="0.4.0",
        wheel_name=wheel_name,
        wheel_sha256=digest,
    )
    for bad_noop in (
        {**noop, "skipped": True},
        {**noop, "upgraded": True},
        {**noop, "installKind": "developer-vcs"},
        {**noop, "resolvedSha256": "d" * 64},
        {**noop, "restartRequired": True},
        {**noop, "restart": {"attempted": True, "restarted": False}},
    ):
        with pytest.raises(AssertionError):
            runner._installation_impl.verify_track_noop(
                bad_noop,
                track="stable",
                source=source,
                version="0.4.0",
                wheel_name=wheel_name,
                wheel_sha256=digest,
            )

    missing = {
        "ok": False,
        "code": "UPGRADE_CHECK_FAILED",
        "error": "SHA256SUMS missing for track nightly (HTTP 404)",
        "data": {"track": "nightly"},
    }
    runner._installation_impl.verify_missing_track_failure(missing, track="nightly", forbidden_version="0.4.0")
    for bad_missing in (
        {**missing, "code": "UPGRADE_FAILED"},
        {**missing, "error": "SHA256SUMS missing for track stable (HTTP 404)"},
        {**missing, "error": "SHA256SUMS missing for track nightly (HTTP 500)"},
        {**missing, "error": "SHA256SUMS missing for track nightly (HTTP 404) fallback 0.4.0"},
        {**missing, "data": {"track": "stable"}},
        {**missing, "resolvedVersion": "0.4.0"},
    ):
        with pytest.raises(AssertionError):
            runner._installation_impl.verify_missing_track_failure(bad_missing, track="nightly", forbidden_version="0.4.0")


def test_post_cutover_wheel_track_exercises_real_install_sh_and_loopback_channel(
    tmp_path: Path,
) -> None:
    from mobe.core.app import updates

    runner = load_runner()
    root = tmp_path / "scenario"
    uv_home = root / "uh"
    xdg_config = uv_home / ".config"
    tool_dir = root / "ut"
    stub_bin = root / "stub-bin"
    for directory in (root, uv_home, xdg_config, tool_dir, stub_bin):
        directory.mkdir(parents=True, exist_ok=True)
    tool_python = tool_dir / "mobe" / "bin" / "python"
    tool_python.parent.mkdir(parents=True, exist_ok=True)
    tool_python.write_text("#!/bin/sh\necho 0.4.0\n", encoding="utf-8")
    tool_python.chmod(0o755)

    uv_log = root / "uv-argv.log"
    stub_uv = stub_bin / "uv"
    stub_uv.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{uv_log}"\n'
        'if [ "$1 $2" = "tool dir" ]; then printf "%s\\n" "$UV_TOOL_DIR"; exit 0; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    stub_uv.chmod(0o755)

    fake_wheel_dir = root / "built"
    fake_wheel_dir.mkdir()
    wheel_path = fake_wheel_dir / _host_wheel_name("0.4.0")
    wheel_path.write_bytes(b"disposable-wheel-bytes-for-e2e010-boundary-test")
    wheel_sha256 = hashlib.sha256(wheel_path.read_bytes()).hexdigest()

    curl = shutil.which("curl")
    assert curl is not None
    base_env = {
        "HOME": str(uv_home),
        "XDG_CONFIG_HOME": str(xdg_config),
        "TMPDIR": str(tmp_path),
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(root / "ub"),
        "UV_CACHE_DIR": str(root / "uc"),
        "PATH": f"{stub_bin}{os.pathsep}{Path(curl).parent}{os.pathsep}/usr/bin:/bin",
    }

    def fake_build_wheel(_uv: str, _seed: Path, _out_dir: Path, _env: dict[str, str]) -> tuple[Path, str]:
        return wheel_path, wheel_sha256

    def fake_mobe(_executable: Path, args: list[str], call_env: dict[str, str], *, exits: tuple[int, ...] = (0,)) -> dict[str, object]:
        receipt = updates.read_install_receipt(call_env)
        assert receipt is not None
        installation = updates.Installation(
            version=receipt.installed_version,
            url=f"file:///tmp/{receipt.wheel_asset_name}",
            archive=True,
            archive_sha256=receipt.wheel_sha256,
        )
        kind = updates.installation_kind(installation, receipt)
        if args == ["daemon", "upgrade", "status", "--json"]:
            status: dict[str, object] = {
                "ok": True,
                "installKind": kind,
                "track": receipt.track,
                "source": updates.track_url(receipt.track, call_env),
                "currentVersion": installation.version,
                "availableVersion": None,
            }
            try:
                wheel = updates.resolve_channel_wheel(receipt.track, environ=call_env)
            except updates.UpdateProbeError as error:
                status["availableError"] = str(error)
            else:
                status["availableVersion"] = wheel.version
                status["availableWheel"] = wheel.name
                status["availableDecision"] = updates.channel_decision(installation, receipt, wheel)
            return status
        if args == ["daemon", "upgrade", "--json"]:
            try:
                wheel = updates.resolve_channel_wheel(receipt.track, environ=call_env)
            except updates.UpdateProbeError as error:
                assert 1 in exits
                return {
                    "ok": False,
                    "code": "UPGRADE_CHECK_FAILED",
                    "error": str(error),
                    "data": {"track": receipt.track},
                }
            decision = updates.channel_decision(installation, receipt, wheel)
            assert decision == updates.DECISION_CURRENT
            return {
                "ok": True,
                "upgraded": False,
                "reason": "already at the track's wheel",
                "installKind": kind,
                "track": receipt.track,
                "source": updates.track_url(receipt.track, call_env),
                "installedVersion": installation.version,
                "resolvedVersion": wheel.version,
                "resolvedWheel": wheel.name,
                "resolvedSha256": wheel.sha256,
                "restartRequired": False,
                "restart": {
                    "attempted": False,
                    "restarted": False,
                    "supervision": "unsupervised",
                    "reason": "upgrade was a no-op; restart not needed",
                },
            }
        if args[:3] == ["config", "set", "updateTrack"]:
            updated = updates.write_receipt_track(args[3], environ=call_env)
            return {
                "ok": True,
                "key": "updateTrack",
                "value": updated.track,
                "path": str(updated.path),
            }
        raise AssertionError(f"unexpected CLI invocation: {args}")

    entry = {
        "INSTALL_SCRIPT": runner.INSTALL_SCRIPT,
        "LoopbackWheelChannel": runner.LoopbackWheelChannel,
        "build_wheel": fake_build_wheel,
        "loopback_host": runner.loopback_host,
        "mobe": fake_mobe,
        "ps": lambda _env: {"daemon": {"epoch": "e-new"}},
        "run": runner.run,
        "sys": sys,
    }

    facts = runner._installation_impl.verify_post_cutover_wheel_track(
        entry,
        uv=str(stub_uv),
        seed=root / "seed",
        root=root,
        tool_dir=tool_dir,
        executable=root / "ub" / "mobe",
        env=base_env,
        new_version="0.4.0",
        new_epoch="e-new",
    )

    assert facts == {"wheel": wheel_path.name, "sha256": wheel_sha256, "track": "stable"}
    final_receipt = updates.read_install_receipt(base_env)
    assert final_receipt is not None
    assert final_receipt.track == "stable"
    assert final_receipt.wheel_asset_name == wheel_path.name
    assert final_receipt.wheel_sha256 == wheel_sha256
    assert "tool install --force --python 3.12" in uv_log.read_text(encoding="utf-8")

    epochs = iter(["e-new", "e-disturbed"])
    with pytest.raises(AssertionError, match="disturbed|restarted"):
        runner._installation_impl.verify_post_cutover_wheel_track(
            {**entry, "ps": lambda _env: {"daemon": {"epoch": next(epochs, "e-disturbed")}}},
            uv=str(stub_uv),
            seed=root / "seed",
            root=root,
            tool_dir=tool_dir,
            executable=root / "ub" / "mobe",
            env=base_env,
            new_version="0.4.0",
            new_epoch="e-new",
        )
