"""Thin-shell ``smoke_bundle.py`` daemon, bootstrap and process-safety coverage.

Decision record (2026-12-11): the fake app has no bundled runtime or manifest.
Its absolute interpreter lives in an external uv-tool fixture selected by a
schema-1 receipt. The app and CLI record every bootstrap/CLI action locally;
no installer, network, real service or production home is used. Existing
SIGTERM/SIGKILL assertions run against this thin fixture so they cannot keep
the removed bundled-runtime contract alive accidentally.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.tooling.release.shell.daemon import fakes
from tests.tooling.release.shell.support import load


class ThinFixture(NamedTuple):
    app: Path
    interpreter: Path
    log: Path


def _append_event(path: Path) -> str:
    return (
        f"event_log = Path({str(path)!r})\n"
        "def app_event(event, **fields):\n"
        "    with event_log.open('a', encoding='utf-8') as stream:\n"
        "        stream.write(json.dumps({'event': event, **fields}) + '\\n')\n"
    )


def _thin_app(tmp_path: Path, mode: str, *, fresh_success: bool = False) -> ThinFixture:
    log = tmp_path / "thin-calls.jsonl"
    built = fakes.runtime(tmp_path / "thin-tool-stage", mode, consume_after=0.3)
    tool_dir = tmp_path / "uv-tools"
    tool_dir.mkdir()
    tool = tool_dir / "mobe"
    built.rename(tool)
    (tool / "runtime-manifest.json").unlink()

    cli = fakes.CLI.replace(
        'record_path = state / "daemon.json"\n',
        'record_path = state / "daemon.json"\n'
        f"call_log = Path({str(log)!r})\n"
        "with call_log.open('a', encoding='utf-8') as stream:\n"
        "    stream.write(json.dumps({'event': 'cli', 'args': command, "
        "'interpreter': os.environ.get('MOBE_FAKE_SELECTED_INTERPRETER'), "
        "'home': str(home), 'user_home': os.environ['HOME'], "
        "'explicit_home': os.environ.get('MOBE_HOME'), 'state': str(state)}) + '\\n')\n",
    )
    cli = cli.replace(
        'if command == ["version", "--json"]:\n',
        'if command == ["init", "--service", "--json"]:\n'
        '    result = json.loads((Path(os.environ["XDG_CONFIG_HOME"]) / "mobe" / "fake-init.json").read_text())\n'
        '    print(json.dumps(result["payload"]))\n'
        '    raise SystemExit(result["exit"])\n\n'
        'if command == ["version", "--json"]:\n',
    )
    (tool / "bin" / "fake.py").write_text(cli, encoding="utf-8")
    for name in ("python", "python3.12"):
        interpreter = tool / "bin" / name
        interpreter.write_text(
            "#!/bin/sh\n"
            "export MOBE_FAKE_SELECTED_INTERPRETER=\"$0\"\n"
            f"exec \"{sys.executable}\" -I \"$(dirname \"$0\")/fake.py\" \"$@\"\n",
            encoding="utf-8",
        )
        interpreter.chmod(0o755)

    resolve = (
        "config = Path(os.environ['XDG_CONFIG_HOME']) / 'mobe'\n"
        "receipt_path = config / 'install.json'\n"
        + _append_event(log)
        + "if not receipt_path.is_file():\n"
        "    app_event('install', outcome='failed')\n"
        "    print('Installing mobe failed: first install needs the download channel, uv bootstrap, Python and PyPI dependencies; see bootstrap.log and reopen to retry.', file=sys.stderr)\n"
        "    raise SystemExit(1)\n"
        "receipt = json.loads(receipt_path.read_text(encoding='utf-8'))\n"
        "install = receipt['install']\n"
        "tool_dir = install.get('tool_dir')\n"
        "if tool_dir is None:\n"
        "    tool_dir = os.environ.get('UV_TOOL_DIR') or str(Path(os.environ['XDG_DATA_HOME']) / 'uv' / 'tools') if os.environ.get('UV_TOOL_DIR') or os.environ.get('XDG_DATA_HOME') else str(Path(os.environ['HOME']) / '.local' / 'share' / 'uv' / 'tools')\n"
        "interpreter = Path(tool_dir) / 'mobe' / 'bin' / 'python'\n"
    )
    if fresh_success:
        resolve = resolve.replace(
            "if not receipt_path.is_file():\n"
            "    app_event('install', outcome='failed')\n"
            "    print('Installing mobe failed: first install needs the download channel, uv bootstrap, Python and PyPI dependencies; see bootstrap.log and reopen to retry.', file=sys.stderr)\n"
            "    raise SystemExit(1)\n",
            "if not receipt_path.is_file():\n"
            "    app_event('install', outcome='installed')\n"
            "    receipt_path.write_text(json.dumps({'schema': 1, 'install': {'tool_dir': "
            + repr(str(tool_dir))
            + "}}) + '\\n', encoding='utf-8')\n",
        )
    app_code = fakes.APP.replace(
        "import os, signal, subprocess, sys\n",
        "import json, os, signal, subprocess, sys\n",
    ).replace(
        'interpreter = contents / "Resources" / "runtime" / "bin" / "python3.12"\n',
        resolve,
    )
    app_code = app_code.replace(
        'child = subprocess.Popen([str(interpreter), "-I", "-m", "mobe.cli", "gui", "--no-open", "--json", "--port", "0", "--stdin-stop"], env=environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)\n',
        "state_path = config / 'shell-bootstrap.json'\n"
        "try:\n"
        "    bootstrap = json.loads(state_path.read_text(encoding='utf-8'))\n"
        "except (OSError, ValueError):\n"
        "    bootstrap = {}\n"
        "expected_home = Path(environment['MOBE_HOME'])\n"
        "if bootstrap.get('state') != 'ready' or bootstrap.get('home') != str(expected_home) or bootstrap.get('tool_dir') != str(tool_dir):\n"
        "    initialized = subprocess.run([str(interpreter), '-I', '-m', 'mobe.cli', 'init', '--service', '--json'], env=environment, capture_output=True, text=True, check=False)\n"
        "    try:\n"
        "        payload = json.loads(initialized.stdout)\n"
        "    except ValueError:\n"
        "        payload = {}\n"
        "    if initialized.returncode != 0 or payload.get('service', {}).get('ok') is not True:\n"
        "        app_event('init-failed', exit=initialized.returncode)\n"
        "        print('mobe service initialization is not ready; the installation was kept, reopen to retry.', file=sys.stderr)\n"
        "        raise SystemExit(1)\n"
        "    state_path.write_text(json.dumps({'schema': 1, 'state': 'ready', 'home': str(expected_home), 'tool_dir': str(tool_dir)}) + '\\n', encoding='utf-8')\n"
        "app_event('launch', interpreter=str(interpreter), home=str(expected_home))\n"
        'child = subprocess.Popen([str(interpreter), "-I", "-m", "mobe.cli", "gui", "--no-open", "--json", "--port", "0", "--stdin-stop"], env=environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)\n',
    )
    bundle = tmp_path / "mobe.app"
    (bundle / "Contents" / "MacOS").mkdir(parents=True)
    (bundle / "Contents" / "Resources").mkdir()
    binary = bundle / "Contents" / "MacOS" / "mobe-desktop"
    binary.write_text(f"#!{sys.executable}\n{app_code}", encoding="utf-8")
    binary.chmod(0o755)
    return ThinFixture(bundle, tool / "bin" / "python", log)


def _prepare_thin(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    *,
    app_home: bool,
    state: str | None = "ready",
    receipt: bool = True,
    legacy: bool = False,
    init: dict[str, Any] | None = None,
    fresh_success: bool = False,
) -> ThinFixture:
    smoke = load("smoke_bundle")
    fixture = _thin_app(tmp_path, mode, fresh_success=fresh_success)
    real_environment = smoke.verify.isolated_environment
    init_result = init or {"exit": 0, "payload": {"ok": True, "service": {"ok": True}}}

    def isolated(root: Path) -> dict[str, str]:
        env = real_environment(root)
        config = Path(env["XDG_CONFIG_HOME"]) / "mobe"
        config.mkdir(parents=True, exist_ok=True)
        receipt_path = config / "install.json"
        if receipt and not receipt_path.exists():
            install = {
                "track": "stable",
                "method": "wheel",
                "installed_at": "2026-12-11T00:00:00Z",
                "selected_version": fakes.VERSION,
                "installed_version": fakes.VERSION,
                "wheel_version": fakes.VERSION,
                "wheel_asset_name": "mobe-fake-py3-none-any.whl",
                "wheel_sha256": "0" * 64,
                "wheel_sha256_index": "0" * 64,
                "wheel_sha256_match": "true",
                "digest_verification": "pass",
                "degraded": "false",
            }
            if not legacy:
                install["tool_dir"] = str(fixture.interpreter.parents[2])
            receipt_path.write_text(json.dumps({"schema": 1, "install": install}) + "\n", encoding="utf-8")
        home = Path(env["HOME"]) / ".mobe" if app_home else Path(env["MOBE_HOME"])
        state_path = config / "shell-bootstrap.json"
        if state is not None and not state_path.exists():
            state_path.write_text(
                json.dumps({"schema": 1, "state": state, "home": str(home), "tool_dir": str(fixture.interpreter.parents[2])}) + "\n",
                encoding="utf-8",
            )
        (config / "fake-init.json").write_text(json.dumps(init_result), encoding="utf-8")
        if legacy:
            env["UV_TOOL_DIR"] = str(fixture.interpreter.parents[2])
        return env

    monkeypatch.setattr(smoke.verify, "isolated_environment", isolated)
    return fixture


def _run_thin(fixture: ThinFixture, parent: Path, *, stop: str, app_home: bool, second_start: bool = False, daemon_stop: float = 10.0, keep: bool = False) -> tuple[int, str, dict]:
    smoke = load("smoke_bundle")
    return smoke.run(fixture.app, root_parent=parent, stop=stop, app_home=app_home, second_start=second_start, startup_timeout=30.0, keep=keep, daemon_stop_timeout=daemon_stop)


def _smoke(tmp_path: Path, parent: Path, mode: str, monkeypatch: pytest.MonkeyPatch, *, stop: str, app_home: bool, second_start: bool = False, daemon_stop: float = 10.0) -> tuple[int, str, dict]:
    fixture = _prepare_thin(monkeypatch, tmp_path, mode, app_home=app_home)
    return _run_thin(fixture, parent, stop=stop, app_home=app_home, second_start=second_start, daemon_stop=daemon_stop)


def _step(evidence: dict, name: str) -> dict:
    return next(item for item in evidence["steps"] if item["name"] == name)


def _events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _calls(path: Path, command: str | None = None) -> list[dict]:
    return [row for row in _events(path) if row.get("event") == "cli" and (command is None or row["args"][0] == command)]


def test_sigterm_smoke_expects_the_daemon_stops_it_gracefully_and_finds_no_orphan(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "daemon", monkeypatch, stop="sigterm", app_home=False, second_start=True)
    assert (code, line) == (0, "PASS"), evidence
    assert [item["name"] for item in evidence["steps"]] == ["preflight", "launch", "second-start", "daemon", "sigterm", "daemon-stop", "orphans", "integrity"]
    pid = evidence["daemonPid"]
    assert f"pid {pid} (record daemon.json)" in _step(evidence, "daemon")["detail"]
    assert evidence["daemonStop"]["graceful"] is True and evidence["daemonStop"]["fallbackKilled"] == []
    assert not fakes.alive(pid) and evidence["fallbackKilled"] == [] and evidence["leftAtExit"] == []
    assert list(parent.iterdir()) == []


def test_kill9_smoke_restart_attaches_to_the_same_daemon_and_exactly_one_exists(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "daemon", monkeypatch, stop="kill9", app_home=True)
    assert (code, line) == (0, "PASS"), evidence
    assert [item["name"] for item in evidence["steps"]] == ["preflight", "launch", "daemon", "kill9", "daemon-survives", "restart", "restart-stop", "daemon-stop", "orphans", "integrity"]
    pid = evidence["daemonPid"]
    assert f"attached to the same daemon {pid}" in _step(evidence, "restart")["detail"]
    assert evidence["restartedAppPid"] != evidence["appPid"] and evidence["daemonStop"]["pid"] == pid
    assert evidence["daemonStop"]["graceful"] is True and evidence["daemonStop"]["fallbackKilled"] == []
    assert not fakes.alive(pid) and evidence["fallbackKilled"] == [] and evidence["leftAtExit"] == []
    launches = _calls(tmp_path / "thin-calls.jsonl", "gui")
    assert len(launches) == 2 and len({(row["interpreter"], row["home"]) for row in launches}) == 1
    assert _calls(tmp_path / "thin-calls.jsonl", "init") == []


def test_a_restart_that_starts_a_second_daemon_instead_of_attaching_fails(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "fresh", monkeypatch, stop="kill9", app_home=True)
    assert code == 1 and line.startswith("FAIL restart"), line
    assert "not the one its record names" in line or "not the earlier" in line, line
    assert _step(evidence, "daemon-survives")["status"] == "PASS"
    assert evidence["leftAtExit"] == [] and len(evidence["fallbackKilled"]) >= 2


def test_a_second_daemon_for_the_home_fails_the_daemon_step_while_the_app_runs(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "second", monkeypatch, stop="sigterm", app_home=False)
    assert code == 1 and line.startswith("FAIL daemon"), line
    assert [item["name"] for item in evidence["steps"]][-1] == "daemon"
    assert evidence["leftAtExit"] == [] and evidence["fallbackKilled"]


def test_a_daemon_no_record_names_fails_even_when_it_is_the_only_one(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "unrecorded", monkeypatch, stop="sigterm", app_home=False)
    assert code == 1 and line.startswith("FAIL daemon") and "not the one its record names" in line, line


def test_a_graceful_stop_that_fails_is_reported_with_its_fallback_never_silently_accepted(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "stubborn", monkeypatch, stop="sigterm", app_home=False, daemon_stop=1.0)
    pid = evidence["daemonPid"]
    assert code == 1 and line.startswith("FAIL daemon-stop"), line
    assert "graceful stop failed" in line and "the fallback kill_carriers had to stop" in line
    assert evidence["daemonStop"]["fallbackKilled"] == [pid] and not fakes.alive(pid)
    assert evidence["fallbackKilled"] == [pid]
    assert _step(evidence, "orphans")["status"] == "PASS"


def test_any_other_process_left_on_the_root_still_fails_the_orphans_check(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, line, evidence = _smoke(tmp_path, parent, "stray", monkeypatch, stop="sigterm", app_home=False)
    assert code == 1 and line.startswith("FAIL orphans") and "left running" in line, line
    assert _step(evidence, "daemon-stop")["status"] == "PASS"
    assert evidence["leftAtExit"] == [] and len(evidence["fallbackKilled"]) == 1


def test_preseeded_ready_launch_uses_the_receipt_interpreter_and_shared_home_without_bootstrap(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=True)
    forbidden = tmp_path / "forbidden-tools"
    forbidden.mkdir()
    called = tmp_path / "forbidden-called"
    for name in ("python", "python3", "python3.12", "mobe", "curl", "wget", "uv"):
        tool = forbidden / name
        tool.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name}' >> '{called}'\nexit 99\n", encoding="utf-8")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{forbidden}:{os.environ['PATH']}")
    monkeypatch.setattr(load("smoke_bundle").verify, "APP_PATH", f"{forbidden}:/usr/bin:/bin:/usr/sbin:/sbin")

    code, line, evidence = _run_thin(fixture, parent, stop="sigterm", app_home=True, second_start=True)

    assert (code, line) == (0, "PASS"), evidence
    calls = _calls(fixture.log)
    assert calls and {row["interpreter"] for row in calls} == {str(fixture.interpreter)}
    gui = _calls(fixture.log, "gui")
    assert len(gui) == 1 and gui[0]["home"] == str(Path(gui[0]["user_home"]) / ".mobe")
    assert _calls(fixture.log, "init") == []
    assert not [row for row in _events(fixture.log) if row["event"] == "install"]
    assert not called.exists()
    assert not (fixture.app / "Contents" / "Resources" / "runtime").exists()


def test_explicit_mobe_home_isolation_does_not_switch_to_the_default_home(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=False)
    code, line, evidence = _run_thin(fixture, parent, stop="sigterm", app_home=False)
    assert (code, line) == (0, "PASS"), evidence
    gui = _calls(fixture.log, "gui")
    assert len(gui) == 1
    assert gui[0]["home"] == gui[0]["explicit_home"]
    assert gui[0]["home"] != str(Path(gui[0]["user_home"]) / ".mobe")


def test_old_receipt_uses_only_the_explicit_uv_tool_dir_fallback(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=True, legacy=True)
    code, line, evidence = _run_thin(fixture, parent, stop="sigterm", app_home=True)
    assert (code, line) == (0, "PASS"), evidence
    calls = _calls(fixture.log)
    assert calls and {row["interpreter"] for row in calls} == {str(fixture.interpreter)}
    assert _calls(fixture.log, "init") == []


def test_exit_zero_service_not_ready_retries_init_on_the_same_home_without_reinstall(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    init = {"exit": 0, "payload": {"ok": True, "service": {"ok": False}}}
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=True, state="installed", init=init)
    smoke = load("smoke_bundle")
    root = parent / "same-isolated-root"

    def same_root(*, prefix: str, dir: Path) -> str:
        root.mkdir(mode=0o700, exist_ok=True)
        return str(root)

    monkeypatch.setattr(smoke.tempfile, "mkdtemp", same_root)
    try:
        first_code, first_line, first = _run_thin(fixture, parent, stop="sigterm", app_home=True, keep=True)
        assert first_code == 1 and first_line.startswith("FAIL launch"), first
        assert len(_calls(fixture.log, "init")) == 1 and _calls(fixture.log, "gui") == []
        assert not [row for row in _events(fixture.log) if row["event"] == "install"]
        init["payload"]["service"]["ok"] = True
        second_code, second_line, second = _run_thin(fixture, parent, stop="sigterm", app_home=True)
        assert (second_code, second_line) == (0, "PASS"), second
        calls = _calls(fixture.log)
        assert len(_calls(fixture.log, "init")) == 2 and len(_calls(fixture.log, "gui")) == 1
        assert not [row for row in _events(fixture.log) if row["event"] == "install"]
        assert len({(row["interpreter"], row["home"]) for row in calls if row["event"] == "cli"}) == 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_fresh_install_success_refreshes_the_receipt_interpreter_before_daemon_stop(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=True, state=None, receipt=False, fresh_success=True)
    code, line, evidence = _run_thin(fixture, parent, stop="sigterm", app_home=True, keep=True)
    try:
        assert (code, line) == (0, "PASS"), (evidence, (Path(evidence["kept"]) / "app.log").read_text(encoding="utf-8"))
        assert evidence["daemonStop"]["graceful"] is True
        assert not fakes.alive(evidence["daemonPid"])
        assert evidence["daemonStop"]["fallbackKilled"] == [] and evidence["leftAtExit"] == []
        assert [row["outcome"] for row in _events(fixture.log) if row["event"] == "install"] == ["installed"]
        assert len(_calls(fixture.log, "init")) == 1 and len(_calls(fixture.log, "gui")) == 1
        calls = _calls(fixture.log)
        assert calls and {row["interpreter"] for row in calls} == {str(fixture.interpreter)}
    finally:
        if "kept" in evidence:
            shutil.rmtree(Path(evidence["kept"]), ignore_errors=True)


def test_fresh_install_failure_has_retry_ux_without_contacting_public_tools(tmp_path: Path, parent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _prepare_thin(monkeypatch, tmp_path, "daemon", app_home=True, state=None, receipt=False)
    code, line, evidence = _run_thin(fixture, parent, stop="sigterm", app_home=True, keep=True)
    try:
        assert code == 1 and line.startswith("FAIL launch"), evidence
        root = Path(evidence["kept"])
        output = (root / "app.log").read_text(encoding="utf-8")
        assert "Installing mobe" in output and "download channel" in output and "reopen to retry" in output
        assert [row["event"] for row in _events(fixture.log)] == ["install"]
        assert _calls(fixture.log, "init") == [] and _calls(fixture.log, "gui") == []
    finally:
        if "kept" in evidence:
            shutil.rmtree(Path(evidence["kept"]), ignore_errors=True)


def test_macos_smoke_has_no_bundled_runtime_lookup_or_network_client() -> None:
    path = Path(load("smoke_bundle").__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    strings = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert not [value for value in strings if "Contents/Resources/runtime" in value or "runtime-manifest.json" in value]
    attributes = [node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)]
    assert not {"INTERPRETER", "MANIFEST_NAME", "check_manifest", "resource_dir"} & set(attributes)
    imports = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert not {"http", "urllib", "requests", "httpx", "aiohttp", "socket"} & imports
    assert not {"urlopen", "urlretrieve", "download", "fetch"} & set(attributes)
