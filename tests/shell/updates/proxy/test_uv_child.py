"""Focused tests for uv tool install child environment, timeout, and error redaction."""

from __future__ import annotations

import ipaddress
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mobe.core.app.updates as updates
from mobe.cli.commands.common import pending_restart
from tests.support.upgrade_channel import stub_tool_activation

_LOOPBACK = (
    "localhost",
    ".localhost",
    str(ipaddress.IPv4Address((127 << 24) | 1)),
    str(ipaddress.IPv4Network((127 << 24, 8))),
    str(ipaddress.IPv6Address(1)),
    str(ipaddress.IPv6Network(((0xFFFF << 32) | (127 << 24), 104))),
)
_AMBIENT = (
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
    "FTP_PROXY",
    "ftp_proxy",
    "SOCKS_PROXY",
    "socks_proxy",
    "SOCKS5_PROXY",
    "socks5_proxy",
)
_CLEAN_KEYS = (
    "MOBE_AUTOUPDATE_IN_PROCESS_CHILD",
    "MOBE_PROXY",
    "UV_HTTP_TIMEOUT",
    "NO_PROXY",
    "no_proxy",
    *_AMBIENT,
)


class _CliError(RuntimeError):
    def __init__(self, code: str, message: str, data: Any = None) -> None:
        self.code, self.data = code, data
        super().__init__(message)


def _setup_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[SimpleNamespace, Path]:
    stub_tool_activation(monkeypatch)
    for key in _CLEAN_KEYS:
        monkeypatch.delenv(key, raising=False)
    tool_dir = tmp_path / "uv" / "tools"
    interp = (
        tool_dir / "mobe" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    interp.parent.mkdir(parents=True)
    interp.touch()
    interp.chmod(0o700)
    wheel = SimpleNamespace(
        track="stable",
        name="mobe-1.0-py3-none-manylinux_2_17_x86_64.whl",
        sha256="ab" * 32,
        version="1.0",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        pending_restart, "get_services", lambda: SimpleNamespace(CliError=_CliError)
    )
    monkeypatch.setattr(
        updates,
        "download_wheel",
        lambda _w, d: (p := d / wheel.name, p.write_bytes(b"whl"))[0],
    )
    monkeypatch.setattr(
        updates, "read_installation", lambda: SimpleNamespace(version=wheel.version)
    )
    return wheel, tool_dir


def _fake_uv(
    tmp_path: Path, *, returncode: int = 0, stdout: str = "", stderr: str = ""
) -> tuple[str, Path, Path]:
    capture, calls, helper = (
        tmp_path / "env.json",
        tmp_path / "calls.log",
        tmp_path / "fake_uv.py",
    )
    helper.write_text(
        "import json, os, pathlib, sys\n"
        f"env = {{k: os.environ[k] for k in {_CLEAN_KEYS!r} if k in os.environ}}\n"
        f"pathlib.Path({str(capture)!r}).write_text(json.dumps(env), encoding='utf-8')\n"
        f"with pathlib.Path({str(calls)!r}).open('a', encoding='utf-8') as s: s.write('call\\n')\n"
        f"sys.stdout.write({stdout!r}); sys.stderr.write({stderr!r}); raise SystemExit({returncode})\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-uv"
    wrapper.write_text(
        f'#!/bin/sh\nexec {sys.executable!r} {str(helper)!r} "$@"\n', encoding="utf-8"
    )
    wrapper.chmod(stat.S_IRWXU)
    return str(wrapper), capture, calls


def _run_install(uv_bin: str, wheel: SimpleNamespace, tool_dir: Path) -> Any:
    return pending_restart._install_channel_wheel(
        uv=uv_bin, wheel=wheel, resolved={"track": wheel.track}, tool_dir=str(tool_dir)
    )


def test_restart_and_unmanaged_paths_do_not_import_proxy_modules() -> None:
    check = """
import sys
from mobe.cli.commands.common import pending_restart

pending_restart.clear_update_environment({})
from mobe.core.app import updates
from mobe.core.app.terminals import acquisition

assert updates.managed_child_proxy_snapshot({}) is None
assert updates.uv_install_environment({})["UV_HTTP_TIMEOUT"] == "30"
assert not any(name.startswith("mobe.core.app.configuration.daemon_proxy") for name in sys.modules)
job = {"MOBE_AUTOUPDATE_IN_PROCESS_CHILD": "1", "MOBE_PROXY": "direct"}
assert updates.managed_child_proxy_snapshot(job).value == "direct"
assert "mobe.core.app.configuration.daemon_proxy" in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", check],
        cwd=Path(__file__).resolve().parents[4] / "src",
        check=True,
        timeout=30,
    )


def test_update_environment_does_not_load_the_scheduler() -> None:
    check = """
import sys
from mobe.core.app import updates

job = {
    "MOBE_AUTOUPDATE_IN_PROCESS_CHILD": "1",
    "MOBE_AUTOUPDATE_TRIGGER": "schedule",
    "MOBE_PROXY": "direct",
    "NO_PROXY": "localhost",
    "PATH": "retained",
}
assert updates.managed_child_proxy_snapshot(job).value == "direct"
updates.clear_update_environment(job)
assert job == {"PATH": "retained"}
assert "mobe.core.app.autoupdate" not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", check],
        cwd=Path(__file__).resolve().parents[4] / "src",
        check=True,
        timeout=30,
    )


def test_marked_job_maps_http_proxy_protects_loopback_and_keeps_parent_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    uv_bin, capture, _ = _fake_uv(tmp_path)
    for k, v in (
        ("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1"),
        ("MOBE_PROXY", "http://proxy.example.com:8080"),
        ("NO_PROXY", "alpha.example.com"),
        ("no_proxy", ".beta.example.com"),
        ("ALL_PROXY", "http://ambient.example.com:9090"),
        ("http_proxy", "http://stale.example.com:1111"),
        ("SOCKS5_PROXY", "socks5://stale.example.com:1080"),
    ):
        monkeypatch.setenv(k, v)

    completed, _ = _run_install(uv_bin, wheel, tool_dir)
    assert completed.returncode == 0
    child_env = json.loads(capture.read_text(encoding="utf-8"))
    for key in ("MOBE_PROXY", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        assert child_env[key] == "http://proxy.example.com:8080"
    assert all(
        k not in child_env
        for k in ("ALL_PROXY", "all_proxy", "SOCKS5_PROXY", "socks5_proxy")
    )
    assert child_env["NO_PROXY"] == child_env["no_proxy"]
    assert {*_LOOPBACK, "alpha.example.com", ".beta.example.com"} <= set(
        child_env["NO_PROXY"].split(",")
    )
    assert child_env["UV_HTTP_TIMEOUT"] == str(updates.UV_HTTP_TIMEOUT_DEFAULT)
    assert os.environ["ALL_PROXY"] == "http://ambient.example.com:9090"
    assert (
        os.environ["http_proxy"] == "http://stale.example.com:1111"
        and "UV_HTTP_TIMEOUT" not in os.environ
    )


def test_marked_direct_job_scrubs_all_ambient_proxy_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    uv_bin, capture, _ = _fake_uv(tmp_path)
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setenv("MOBE_PROXY", "direct")
    monkeypatch.setenv("NO_PROXY", "direct-bypass.example.com")
    for key in _AMBIENT:
        monkeypatch.setenv(key, "http://ambient.example.com:8888")

    _run_install(uv_bin, wheel, tool_dir)
    child_env = json.loads(capture.read_text(encoding="utf-8"))
    assert child_env["MOBE_PROXY"] == "direct" and all(
        key not in child_env for key in _AMBIENT
    )
    assert child_env["NO_PROXY"] == child_env["no_proxy"]
    assert {*_LOOPBACK, "direct-bypass.example.com"} <= set(
        child_env["NO_PROXY"].split(",")
    )
    assert os.environ["HTTPS_PROXY"] == "http://ambient.example.com:8888"


def test_unmarked_manual_upgrade_ignores_mobe_proxy_and_preserves_ambient_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    uv_bin, capture, _ = _fake_uv(tmp_path)
    for k, v in (
        ("MOBE_PROXY", "direct"),
        ("HTTPS_PROXY", "http://manual.example.com:3128"),
        ("ALL_PROXY", "http://manual-all.example.com:3129"),
        ("NO_PROXY", "manual.example.com"),
    ):
        monkeypatch.setenv(k, v)

    _run_install(uv_bin, wheel, tool_dir)
    child_env = json.loads(capture.read_text(encoding="utf-8"))
    assert child_env["HTTPS_PROXY"] == "http://manual.example.com:3128"
    assert child_env["ALL_PROXY"] == "http://manual-all.example.com:3129"
    assert child_env["NO_PROXY"] == "manual.example.com"
    assert child_env["UV_HTTP_TIMEOUT"] == "30" and "UV_HTTP_TIMEOUT" not in os.environ


@pytest.mark.parametrize(
    ("mobe_proxy", "no_proxy"),
    [
        (None, ""),
        ("   ", ""),
        ("http://alice:top-secret-cred@proxy.example.com:8080", ""),
        ("socks5://proxy.example.com:1080", ""),
        ("https://proxy.example.com:8443", ""),
        ("DIRECT", ""),
        ("direct", "http://bad-entry.example.com"),
    ],
)
def test_marked_job_fails_closed_on_unavailable_proxy_without_running_uv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mobe_proxy: str | None,
    no_proxy: str,
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    uv_bin, capture, _ = _fake_uv(tmp_path)
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setenv("HTTPS_PROXY", "http://ambient.example.com:8080")
    if mobe_proxy is not None:
        monkeypatch.setenv("MOBE_PROXY", mobe_proxy)
    if no_proxy:
        monkeypatch.setenv("NO_PROXY", no_proxy)

    with pytest.raises(_CliError) as caught:
        _run_install(uv_bin, wheel, tool_dir)
    assert caught.value.code == "UPGRADE_FAILED" and not capture.exists()
    for token in (
        "top-secret-cred",
        "proxy.example.com",
        "bad-entry.example.com",
        "ambient.example.com",
    ):
        assert token not in str(caught.value)


@pytest.mark.parametrize(
    ("raw_timeout", "install_timeout", "expected"),
    [
        (None, 300.0, "30"),
        ("25", 300.0, "25"),
        (" 45 ", 300.0, "45"),
        ("120", 300.0, "120"),
        ("300", 300.0, "299"),
        ("900", 300.0, "299"),
        ("9" * 5000, 300.0, "299"),
        ("", 300.0, "30"),
        ("0", 300.0, "30"),
        ("-5", 300.0, "30"),
        ("abc", 300.0, "30"),
        ("12.5", 300.0, "30"),
        ("045", 300.0, "30"),
        (None, 20.0, "19"),
        ("30", 60.0, "30"),
        ("899", 900.0, "899"),
        ("900", 900.0, "899"),
    ],
)
def test_uv_http_timeout_defaults_and_bounds_below_install_timeout(
    monkeypatch: pytest.MonkeyPatch,
    raw_timeout: str | None,
    install_timeout: float,
    expected: str,
) -> None:
    monkeypatch.setattr(updates, "UV_INSTALL_TIMEOUT", install_timeout)
    child_env = updates.uv_install_environment(
        {} if raw_timeout is None else {"UV_HTTP_TIMEOUT": raw_timeout}
    )
    assert (
        child_env["UV_HTTP_TIMEOUT"] == expected
        and int(child_env["UV_HTTP_TIMEOUT"]) < install_timeout
    )


def test_uv_failure_timeout_and_oserror_redact_raw_output_and_never_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    secret_stderr = "error: Request failed after 3 retries: HTTP 407 http://alice:super-secret@proxy.example.com:8080/deps\n"
    uv_bin, _, calls = _fake_uv(
        tmp_path, returncode=2, stdout="raw secret-token\n", stderr=secret_stderr
    )
    monkeypatch.setenv("MOBE_AUTOUPDATE_IN_PROCESS_CHILD", "1")
    monkeypatch.setenv("MOBE_PROXY", "http://proxy.example.com:8080")

    with pytest.raises(_CliError) as failed:
        _run_install(uv_bin, wheel, tool_dir)
    assert failed.value.code == "UPGRADE_FAILED" and "exit 2" in str(failed.value)
    assert calls.read_text(encoding="utf-8").splitlines() == ["call"]
    for token in (
        "Request failed",
        "407",
        "alice",
        "super-secret",
        "proxy.example.com",
        "secret-token",
    ):
        assert token not in str(failed.value)

    monkeypatch.setattr(
        pending_restart.subprocess,
        "run",
        lambda args, **kw: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(args, kw["timeout"], stderr=secret_stderr)
        ),
    )
    with pytest.raises(_CliError) as timed_out:
        _run_install(uv_bin, wheel, tool_dir)
    assert timed_out.value.code == "UPGRADE_FAILED" and "timed out after 900s" in str(
        timed_out.value
    )
    assert timed_out.value.__cause__ is None and "super-secret" not in str(
        timed_out.value
    )
    assert timed_out.value.__context__ is None

    monkeypatch.setattr(
        pending_restart.subprocess,
        "run",
        lambda *_a, **_k: (_ for _ in ()).throw(
            OSError("exec http://alice:super-secret@proxy.example.com:8080")
        ),
    )
    with pytest.raises(_CliError) as missing:
        _run_install(uv_bin, wheel, tool_dir)
    assert missing.value.code == "UPGRADE_FAILED" and "cannot run uv" in str(
        missing.value
    )
    assert missing.value.__cause__ is None and "super-secret" not in str(missing.value)
    assert missing.value.__context__ is None
