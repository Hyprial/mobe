# Decisions (2026-12-08):
# - The lark-cli path is read from MOBE_E2E_LARK_CLI so a hosted runner can
#   point at its own install; unset or blank keeps the macOS Homebrew default.
# - The test App constant carries no personal handle: mobe-e2e, with the local
#   secret file lark-mobe-e2e.json.  The approved App id pin is unchanged.
# - Both E2E-004 and E2E-013 carry their own copy of these constants, so every
#   test runs against both runner modules.
"""E2E-004/013 runner settings: configurable lark-cli path, neutral App name."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCENARIOS = ROOT / "contract" / "e2e"
RUN_004 = SCENARIOS / "run-feishu-roundtrip.py"
RUN_013 = SCENARIOS / "run-all-harness-lifecycle.py"
DEFAULT_LARK_CLI = Path("/opt/homebrew/bin/lark-cli")
APPROVED_APP_ID = "cli_aaf9ea19d4b8dbe4"

RUNNER_CASES = [
    pytest.param(
        (RUN_004, "LARK_CLI", "APP_NAME", "SECRET_PATH", "APP_ID"), id="e2e004"
    ),
    pytest.param(
        (RUN_013, "LARK_CLI", "LARK_APP_NAME", "LARK_SECRET_PATH", "LARK_APP_ID"),
        id="e2e013",
    ),
]


def load_runner(path: Path, name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


@pytest.mark.parametrize("case", RUNNER_CASES)
def test_lark_cli_path_comes_from_the_environment(
    case, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # type: ignore[no-untyped-def]
    path, cli_attr, *_rest = case
    configured = tmp_path / "bin" / "lark-cli"
    monkeypatch.setenv("MOBE_E2E_LARK_CLI", str(configured))
    module = load_runner(path, f"runner_settings_cli_set_{path.stem}")
    assert getattr(module, cli_attr) == configured


@pytest.mark.parametrize("case", RUNNER_CASES)
@pytest.mark.parametrize("value", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_lark_cli_path_defaults_when_not_configured(
    case, value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    path, cli_attr, *_rest = case
    if value is None:
        monkeypatch.delenv("MOBE_E2E_LARK_CLI", raising=False)
    else:
        monkeypatch.setenv("MOBE_E2E_LARK_CLI", value)
    module = load_runner(path, f"runner_settings_cli_default_{path.stem}")
    assert getattr(module, cli_attr) == DEFAULT_LARK_CLI


def test_e2e004_preflight_blocks_on_the_configured_missing_lark_cli(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A runner without lark-cli stops at A1 with exit code 2 (BLOCKED).

    This is the state a hosted runner reaches until a user identity or a
    bot-only driver exists; the workflow maps exit code 2 to a red BLOCKED.
    """

    missing = tmp_path / "absent" / "lark-cli"
    monkeypatch.setenv("MOBE_E2E_LARK_CLI", str(missing))
    module = load_runner(RUN_004, "runner_settings_preflight_block")
    assert module.run_contract() == 2
    captured = capsys.readouterr()
    assert f"required executable is missing: {missing}" in captured.err
    assert "RESULT BLOCKED E2E-004 feishu-roundtrip verified=0/" in captured.err
    assert "ASSERT PASS" not in captured.out


@pytest.mark.parametrize("case", RUNNER_CASES)
def test_test_app_name_and_secret_file_carry_no_personal_handle(
    case,
) -> None:  # type: ignore[no-untyped-def]
    path, _cli_attr, name_attr, secret_attr, app_id_attr = case
    module = load_runner(path, f"runner_settings_name_{path.stem}")
    assert getattr(module, name_attr) == "mobe-e2e"
    secret_path = getattr(module, secret_attr)
    assert secret_path == Path.home() / ".mobe" / "secrets" / "lark-mobe-e2e.json"
    assert getattr(module, app_id_attr) == APPROVED_APP_ID
