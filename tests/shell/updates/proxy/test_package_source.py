"""An update downloads its dependencies from the source that is fast now (#2509).

Which source is fast is decided by a stand-in: the measurement has its own
tests in tests/kernel/package_source.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.cli.commands.common import pending_restart
from mobe.kernel import package_source
from tests.shell.updates.proxy.test_uv_child import _CliError, _setup_install

OFFICIAL = package_source.OFFICIAL_SOURCE
MIRROR = package_source.MIRROR_SOURCES[0]


def _choice(source: Any, **fields: Any) -> package_source.PackageSourceChoice:
    return package_source.PackageSourceChoice(source, "finished first", 0.5, measured=True, **fields)


class _Update:
    """One update with a uv that ends as told; ``clock`` moves only while uv runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.wheel, self.tool_dir = _setup_install(monkeypatch, tmp_path)
        self.first, self.second = _choice(MIRROR), _choice(OFFICIAL)
        self.ends: list[int | None] = [0]
        self.runs: list[tuple[str | None, float]] = []
        self.asked_again: list[package_source.PackageSourceChoice] = []
        self.clock, self.resolved = 0.0, {}
        monkeypatch.setattr(package_source, "choose_package_source", lambda env: self.first)
        monkeypatch.setattr(package_source, "next_package_source", self._next)
        self.gone = True
        monkeypatch.setattr(pending_restart._updates().staging, "run_owned", self._run)
        monkeypatch.setattr(pending_restart, "subprocess", SimpleNamespace(
            run=self._run_unchosen, TimeoutExpired=subprocess.TimeoutExpired,
            CompletedProcess=subprocess.CompletedProcess,
        ))
        monkeypatch.setattr(pending_restart, "time", SimpleNamespace(monotonic=lambda: self.clock))

    def _next(self, env: Any, failed: package_source.PackageSourceChoice) -> Any:
        self.asked_again.append(failed)
        return self.second

    def _run(self, command: list[str], env: dict[str, str], timeout: float, options: Any) -> Any:
        self.runs.append((env.get("UV_DEFAULT_INDEX"), timeout))
        code = self.ends[len(self.runs) - 1]
        self.clock += timeout if code is None else 10
        return None if code is None else subprocess.CompletedProcess(command, code, "", ""), self.gone

    def _run_unchosen(self, command: list[str], *, env: dict[str, str], timeout: float, **options: Any) -> Any:
        return self._run(command, env, timeout, options)[0]

    def install(self) -> Any:
        return pending_restart._install_channel_wheel(
            uv="uv", wheel=self.wheel, resolved=self.resolved, tool_dir=str(self.tool_dir)
        )

    @property
    def sources(self) -> list[str]:
        return [item["name"] for item in self.resolved.get("packageSources", [])]


@pytest.fixture
def update(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Update:
    return _Update(monkeypatch, tmp_path)


def test_the_chosen_mirror_is_used_for_this_uv_child_only(update: _Update, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UV_DEFAULT_INDEX", raising=False)
    update.install()
    assert update.runs == [(MIRROR.index_url, 600.0)]
    assert update.asked_again == []
    assert update.sources == [MIRROR.name]
    assert "UV_DEFAULT_INDEX" not in pending_restart.os.environ


def test_no_second_run_while_the_first_may_still_be_there(update: _Update) -> None:
    update.gone, update.ends = False, [2]
    with pytest.raises(_CliError, match="exit 2"):
        update.install()
    assert len(update.runs) == 1 and update.asked_again == []


def test_no_second_run_over_remains(update: _Update, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending_restart._updates().staging, "clear_attempt", lambda stage, wheel: False)
    update.ends = [2]
    with pytest.raises(_CliError, match="exit 2"):
        update.install()
    assert len(update.runs) == 1


def test_a_fast_official_source_adds_no_index(update: _Update) -> None:
    update.first = _choice(OFFICIAL)
    update.install()
    assert update.runs == [(None, 900.0)]
    assert update.asked_again == []


@pytest.mark.parametrize(("ended", "left"), [(2, 890.0), (None, 300.0)], ids=["failed", "too-slow"])
def test_a_mirror_that_fails_is_followed_by_the_official_source(
    update: _Update, ended: int | None, left: float
) -> None:
    update.ends = [ended, 0]
    update.install()
    assert update.runs == [(MIRROR.index_url, 600.0), (None, left)]
    assert update.sources == [MIRROR.name, OFFICIAL.name]


def test_an_official_source_that_fails_is_followed_by_a_mirror(update: _Update) -> None:
    update.first, update.second, update.ends = _choice(OFFICIAL), _choice(MIRROR), [2, 0]
    update.install()
    assert update.runs == [(None, 900.0), (MIRROR.index_url, 890.0)]


def test_two_sources_are_the_most(update: _Update) -> None:
    update.ends = [2, 3]
    with pytest.raises(_CliError, match="exit 3") as failed:
        update.install()
    assert len(update.runs) == 2 and len(update.asked_again) == 1
    assert [item["name"] for item in failed.value.data["packageSources"]] == [MIRROR.name, OFFICIAL.name]


def test_both_runs_together_stay_within_the_limit_of_an_update(update: _Update) -> None:
    update.ends = [None, None]
    with pytest.raises(_CliError, match="timed out after 900s"):
        update.install()
    assert update.clock == 900.0


def test_an_official_source_that_used_all_the_time_is_not_followed(update: _Update) -> None:
    update.first, update.ends = _choice(OFFICIAL), [None]
    with pytest.raises(_CliError, match="timed out after 900s"):
        update.install()
    assert len(update.runs) == 1 and update.asked_again == []


def test_an_index_of_the_user_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    choose, following = package_source.choose_package_source, package_source.next_package_source
    update = _Update(monkeypatch, tmp_path)
    monkeypatch.setattr(package_source, "choose_package_source", choose)
    monkeypatch.setattr(package_source, "next_package_source", following)
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://packages.example/simple")
    update.ends = [2]
    with pytest.raises(_CliError, match="exit 2"):
        update.install()
    assert update.runs == [("https://packages.example/simple", 900.0)]
    assert update.sources == []


@pytest.mark.parametrize("record", [
    '[tool.options]\nindex = [{ url = "https://packages.example/simple", default = true }]\n',
    '[tool.options]\nno-index = true\n',
    "not a record [",
], ids=["index", "no-index", "unreadable"])
def test_an_index_in_the_record_of_the_tool_in_use_is_the_users(update: _Update, record: str) -> None:
    (update.tool_dir / "mobe" / "uv-receipt.toml").write_text(record, encoding="utf-8")
    update.install()
    assert update.runs == [(None, 900.0)]
    assert update.sources == []


def test_a_uv_that_cannot_run_is_not_tried_again(update: _Update, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: Any, **options: Any) -> Any:
        raise OSError("no uv")

    monkeypatch.setattr(pending_restart._updates().staging, "run_owned", missing)
    with pytest.raises(_CliError, match="cannot run uv"):
        update.install()
    assert update.asked_again == []
