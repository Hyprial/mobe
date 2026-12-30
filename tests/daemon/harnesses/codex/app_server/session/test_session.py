from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
import pytest
from mobe.core.edge.adapters.harness.codex import (
    THREAD_START_TIMEOUT_SECONDS_DEFAULT,
    _git_metadata_roots, _server_request_response,
    _spawn_managed_codex,
    _OwnedProcessGroup,
)

from ..support import _git_repo


def test_posix_codex_spawn_preserves_new_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}
    sentinel = object()

    async def spawn(*command: str, **options: object) -> object:
        observed["command"] = command
        observed["options"] = options
        return sentinel

    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.asyncio.create_subprocess_exec", spawn)

    result = asyncio.run(
        _spawn_managed_codex(
            ("codex", "app-server"),
            _OwnedProcessGroup(),
            cwd="/work",
        )
    )

    assert result is sentinel
    assert observed == {
        "command": ("codex", "app-server"),
        "options": {"cwd": "/work", "start_new_session": True},
    }


def test_git_metadata_roots_plain_clone(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "clone")
    assert _git_metadata_roots(repo) == [str((repo / ".git").resolve())]


def test_git_metadata_roots_linked_worktree_covers_git_dir_and_common_dir(
    tmp_path: Path,
) -> None:
    main = _git_repo(tmp_path / "main")
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked), "-b", "probe"],
        check=True,
    )
    # The linked worktree's `.git` is a FILE; the real metadata is elsewhere.
    assert (linked / ".git").is_file()
    roots = _git_metadata_roots(linked)
    git_dir = (main / ".git" / "worktrees" / "linked").resolve()
    common_dir = (main / ".git").resolve()
    assert str(git_dir) in roots
    assert str(common_dir) in roots
    assert roots == [str(git_dir), str(common_dir)]


def test_git_metadata_roots_empty_cwd_grants_future_git_directory(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "plain"
    cwd.mkdir()
    assert _git_metadata_roots(cwd) == [str(cwd / ".git")]


def test_git_metadata_roots_empty_symlink_cwd_grants_given_and_resolved_paths(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    cwd = tmp_path / "linked-cwd"
    cwd.symlink_to(target, target_is_directory=True)

    assert _git_metadata_roots(cwd) == [
        str(cwd / ".git"),
        str((target / ".git").resolve()),
    ]


def test_git_metadata_roots_subdirectory_is_not_a_worktree_root(
    tmp_path: Path,
) -> None:
    repo = _git_repo(tmp_path / "clone")
    nested = repo / "src"
    nested.mkdir()
    # cwd below the root already works (layout F); do not grant anything.
    assert _git_metadata_roots(nested) == []


def test_thread_start_default_budget_covers_the_measured_session_start() -> None:
    # 9-43 s measured on hq (2026-09-05/06, three samples per run); the budget
    # must clear the slowest sample with margin, not the fastest.
    assert THREAD_START_TIMEOUT_SECONDS_DEFAULT >= 60.0


def test_unattended_client_answers_request_user_input_with_no_answers() -> None:
    """A blocking question must not be left open (schema requires answers)."""

    answer = _server_request_response(
        13,
        "item/tool/requestUserInput",
        {
            "threadId": "t",
            "turnId": "u",
            "itemId": "i",
            "questions": [{"id": "q", "header": "h", "question": "?"}],
            "isBlocking": True,
        },
    )
    assert answer == {"id": 13, "result": {"answers": {}}}
