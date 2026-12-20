"""``mobe --version`` and ``mobe -V`` are ``mobe version`` (#1452)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from mobe.cli.runtime import entry as cli


@pytest.mark.parametrize("flag", ["--version", "-V"])
@pytest.mark.parametrize("extra", [(), ("--json",)])
def test_the_flag_prints_what_version_prints(flag, extra, tmp_path, monkeypatch):
    monkeypatch.setenv("MOBE_HOME", str(tmp_path / "absent"))
    expected = CliRunner().invoke(cli.app, ["version", *extra])
    result = CliRunner().invoke(cli.app, [flag, *extra])
    assert expected.exit_code == 0, expected.output
    assert result.exit_code == 0, result.output
    assert result.stdout == expected.stdout
    if extra:
        assert json.loads(result.stdout)["ok"] is True


def test_the_installed_entry_accepts_the_flag(tmp_path):
    env = {**os.environ, "MOBE_HOME": str(tmp_path / "absent")}
    code = "import sys; from mobe.cli import main; sys.argv = ['mobe', *sys.argv[1:]]; main()"
    flag = subprocess.run([sys.executable, "-c", code, "--version", "--json"], env=env, capture_output=True, text=True)
    plain = subprocess.run([sys.executable, "-c", code, "version", "--json"], env=env, capture_output=True, text=True)
    assert flag.returncode == 0, flag.stderr
    assert json.loads(flag.stdout) == json.loads(plain.stdout)


def test_a_later_flag_is_not_rewritten():
    result = CliRunner().invoke(cli.app, ["help", "-V"])
    assert result.exit_code == 2
