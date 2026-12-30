"""Codex works in the folder mobe made for its Agent; anywhere else it waits for a person to trust the folder."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "contract" / "e2e"))

import _terminal_agents  # noqa: E402
import _terminal_checks  # noqa: E402

from mobe.core.edge.adapters.harness.codex.interface import _trusted  # noqa: E402


@pytest.mark.parametrize("through", ["start_agent", "AgentUnderTest"])
@pytest.mark.parametrize(("harness", "asks"), [("codex", False), ("pi", True)])
def test_only_codex_works_in_the_folder_mobe_made(tmp_path: Path, monkeypatch, through: str, harness: str, asks: bool) -> None:
    home, chosen, used = tmp_path / "home", tmp_path / "work" / harness, []
    made = home / "agents" / "worker" / "workspace"

    def command(*args: str, **_options: object) -> dict[str, object]:
        if args[:2] == ("agent", "create"):
            made.mkdir(parents=True)
        if args[:2] == ("agent", "start"):
            used.append(Path(args[args.index("--cwd") + 1]))
        return {"ok": True, "running": True}

    daemon = SimpleNamespace(env={"MOBE_HOME": str(home)}, command=command)
    for module in (_terminal_agents, _terminal_checks):
        monkeypatch.setattr(module, "configure_model", lambda *_args: None)
    if through == "start_agent":
        _terminal_agents.start_agent(daemon, harness, "worker", chosen)
    else:
        _terminal_checks.AgentUnderTest(daemon, "driver", harness, "worker", "nick", chosen, "model").start()

    [folder] = used
    assert folder.is_dir() and folder == (chosen if asks else made)
    assert _trusted(folder, made) is not asks
