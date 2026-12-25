"""The second run of an update starts clean: real child processes, real files (#2509)."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import pytest

from mobe.cli.commands.common import pending_restart
from mobe.core.app.updates import staging
from mobe.kernel import package_source
from tests.shell.updates.proxy.test_uv_child import _run_install, _setup_install

MIRROR = package_source.MIRROR_SOURCES[0]
OFFICIAL = package_source.OFFICIAL_SOURCE
posix_only = pytest.mark.skipif(os.name == "nt", reason="the stand-in for uv is a POSIX script")

UV = """
import json, os, pathlib, subprocess, sys, time
notes, mode = pathlib.Path(sys.argv[1]), sys.argv[2]
stage = pathlib.Path(os.environ["UV_TOOL_DIR"])
if (notes / "first").exists():
    pid = int((notes / "child").read_text()) if (notes / "child").exists() else None
    try:
        alive = pid is not None and os.kill(pid, 0) is None
    except ProcessLookupError:
        alive = False
    names = sorted(entry.name for entry in stage.iterdir())
    (notes / "second").write_text(json.dumps({"names": names, "alive": alive}))
    print("installed")
    raise SystemExit(0)
(notes / "first").touch()
(stage / "mobe" / "lib").mkdir(parents=True)
(stage / "mobe" / "lib" / "half.py").write_text("half")
(stage / "entrypoints").mkdir()
if mode != "remains":
    code = '''
import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.signal(signal.SIGINT, signal.SIG_IGN)
pathlib.Path(sys.argv[2]).touch()
while True:
    pathlib.Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)
    (pathlib.Path(sys.argv[1]) / "late.py").write_text("late")
    time.sleep(0.02)
'''
    child = subprocess.Popen([sys.executable, "-c", code, str(stage / "mobe"), str(notes / "ready")])
    (notes / "child").write_text(str(child.pid))
    while not (notes / "ready").exists():
        time.sleep(0.01)
if mode == "hangs":
    time.sleep(120)
raise SystemExit(2)
"""


def _choice(source: Any) -> package_source.PackageSourceChoice:
    return package_source.PackageSourceChoice(source, "finished first", 0.5, measured=True)


@posix_only
@pytest.mark.parametrize("mode", ["remains", "child-stays", "hangs"])
def test_the_second_run_finds_no_remains_and_no_child_of_the_first(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, tool_dir = _setup_install(monkeypatch, tmp_path)
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "uv.py").write_text(UV, encoding="utf-8")
    uv = notes / "uv"
    uv.write_text(f'#!/bin/sh\nexec {sys.executable!r} {str(notes / "uv.py")!r} {str(notes)!r} {mode}\n')
    uv.chmod(0o700)
    monkeypatch.setattr(package_source, "choose_package_source", lambda env: _choice(MIRROR))
    monkeypatch.setattr(package_source, "next_package_source", lambda env, failed: _choice(OFFICIAL))
    monkeypatch.setattr(pending_restart._updates().staging, "_UV_STOP_SECONDS", 0.3)
    if mode == "hangs":
        monkeypatch.setattr(pending_restart, "FIRST_MIRROR_SECONDS", 3.0)
    began = time.monotonic()
    completed, _ = _run_install(str(uv), wheel, tool_dir)
    second = json.loads((notes / "second").read_text())
    assert completed.stdout == "installed\n"
    assert not second["alive"]
    assert {"mobe", "entrypoints"}.isdisjoint(second["names"])
    assert wheel.name in second["names"]
    assert time.monotonic() - began < 60


OURS = f'{{ url = "{MIRROR.index_url}", explicit = false, default = true, format = "simple", authenticate = "auto" }}'
THEIRS = '{ url = "https://packages.example/simple", explicit = false, default = false }'
HEAD = '[tool]\nrequirements = [{ name = "mobe", path = "/w/mobe.whl" }]\n\n[tool.options]\n'


def test_the_record_of_uv_does_not_keep_the_mirror(tmp_path: Path) -> None:
    """The line is what uv 0.11.7 writes for an install with ``UV_DEFAULT_INDEX``."""

    receipt = tmp_path / "uv-receipt.toml"
    receipt.write_text(f'{HEAD}index = [{OURS}]\nresolution = "highest"\n', encoding="utf-8")
    staging.forget_index(receipt, MIRROR.index_url)
    assert receipt.read_text(encoding="utf-8") == f'{HEAD}resolution = "highest"\n'
    assert [entry.name for entry in tmp_path.iterdir()] == ["uv-receipt.toml"]


@pytest.mark.parametrize("text", [
    f"{HEAD}index = [{OURS}, {THEIRS}]\n",
    f"{HEAD}index = [{THEIRS}]\n",
    f"{HEAD}index = [\n    {OURS},\n]\n",
    f"{HEAD}index = [{OURS}",
], ids=["with-another", "another", "several-lines", "broken"])
def test_a_record_in_another_form_is_left_with_a_warning(
    text: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    receipt = tmp_path / "uv-receipt.toml"
    receipt.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        staging.forget_index(receipt, MIRROR.index_url)
    assert receipt.read_text(encoding="utf-8") == text
    assert "uv's record" in caplog.text


def test_a_record_without_an_index_is_left_quietly(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    receipt = tmp_path / "uv-receipt.toml"
    receipt.write_text(HEAD, encoding="utf-8")
    staging.forget_index(receipt, MIRROR.index_url)
    assert tomllib.loads(receipt.read_text(encoding="utf-8")) == tomllib.loads(HEAD)
    assert caplog.text == ""
