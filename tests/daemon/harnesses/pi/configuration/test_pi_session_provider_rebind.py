"""§8.1: a resumed Pi session must not silently keep a stale provider.

Production evidence (docs/notes/resident-pi-provider-credentials-2026-10-16.md
§8.1): an agent whose configuration was deepseek resumed a session whose file
recorded ``provider=zai-coding-cn`` and walked GLM into a 429.  Pi restores the
model recorded in the session file when the launch names none, so the session's
old vendor wins -- without a word.  The controlled loader is the single
authority at the session-open boundary: it rebinds to the agent's current
configuration and writes one auditable warning.

The tests drive the real installed Pi SDK through the shipped loader, so they
exercise the real restore path rather than a mock of it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi.loader import PI_CONTROLLED_LOADER
from tests.daemon.harnesses.pi.extension._pi_test_support import PI_RPC_DRIVER

NODE = shutil.which("node")
PI = shutil.which("pi")

FIXTURE = Path(__file__).resolve().parents[5] / "tests/fixtures/agent_home_p20/pi"


def _pi_package_root() -> Path | None:
    if PI is None:
        return None
    candidate = Path(PI).resolve()
    for parent in (candidate, *candidate.parents):
        manifest = parent / "package.json"
        if not manifest.is_file():
            continue
        try:
            body = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if body.get("name") == "@earendil-works/pi-coding-agent":
            return parent
    return None


PI_ROOT = _pi_package_root()

pytestmark = pytest.mark.skipif(
    NODE is None or PI_ROOT is None,
    reason="the real node and installed Pi SDK are required",
)


def _model_definition(model_id: str) -> dict[str, object]:
    return {
        "api": "openai-completions",
        "baseUrl": "http://127.0.0.1:9/v1",
        "models": [
            {
                "id": model_id,
                "name": model_id,
                "reasoning": False,
                "input": ["text"],
                "cost": {
                    "input": 0,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                },
                "contextWindow": 100_000,
                "maxTokens": 1_000,
            }
        ],
    }


def _selection_entries(provider: str, model: str) -> list[dict[str, object]]:
    return [
        {
            "type": "model_change",
            "id": "e1",
            "parentId": None,
            "timestamp": "2026-10-16T00:00:01.000Z",
            "provider": provider,
            "modelId": model,
        },
        {
            "type": "message",
            "id": "e2",
            "parentId": "e1",
            "timestamp": "2026-10-16T00:00:02.000Z",
            "message": {
                "role": "assistant",
                "provider": provider,
                "model": model,
                "content": [{"type": "text", "text": "recorded reply"}],
                "stopReason": "stop",
            },
        },
        {
            "type": "thinking_level_change",
            "id": "e3",
            "parentId": "e2",
            "timestamp": "2026-10-16T00:00:03.000Z",
            "thinkingLevel": "off",
        },
    ]


def _session_state(tmp_path: Path, recorded: tuple[str, str] | None, *, selected_model: bool = False):
    """Run the real loader over a session recording ``recorded``.

    The agent configuration is deepseek; ``recorded`` is what the session file
    claims.  Returns the ``get_state`` row, stderr, and the session file.  With
    ``selected_model`` the launch carries a model the user chose for the agent,
    and the shipped terminal command runs, which has to refuse before it opens.
    """

    fixture = tmp_path / "fixture"
    shutil.copytree(FIXTURE, fixture)
    repository = fixture / "workspace" / "repo"
    subprocess.run(
        ["git", "init", "-q", str(repository)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cwd = (repository / "nested").resolve()
    (cwd / ".pi").mkdir(exist_ok=True)
    shutil.copy2(repository / ".pi" / "settings.json", cwd / ".pi" / "settings.json")

    source = fixture / "native-root"
    projection_root = fixture / "projection-root"
    shutil.copytree(source, projection_root)
    (projection_root / "auth.json").unlink()
    native_root = fixture / "native-auth-root"
    native_root.mkdir()
    (native_root / "auth.json").write_text(
        json.dumps(
            {
                "deepseek": {"type": "api_key", "key": "sk-fake-deepseek"},
                "zai-coding-cn": {"type": "api_key", "key": "sk-fake-zai"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (projection_root / "settings.json").write_text(
        json.dumps(
            {
                "defaultProvider": "deepseek",
                "defaultModel": "deepseek-flash",
                "defaultProjectTrust": "ask",
                "enableInstallTelemetry": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    isolated_home = (tmp_path / "home").resolve()
    isolated_home.mkdir()
    session_root = (tmp_path / "sessions").resolve()
    session_root.mkdir()
    session_id = "rebind-session"
    session_file = session_root / f"2026-10-16T00-00-00-000Z_{session_id}.jsonl"
    header = {
        "type": "session",
        "version": 3,
        "id": session_id,
        "timestamp": "2026-10-16T00:00:00.000Z",
        "cwd": str(cwd),
    }
    entries: list[dict[str, object]] = [header]
    if recorded is not None:
        entries.extend(_selection_entries(*recorded))
    session_file.write_text(
        "\n".join(json.dumps(entry) for entry in entries) + "\n",
        encoding="utf-8",
    )

    payload = {
        "piPackageRoot": str(PI_ROOT),
        "cwd": str(cwd),
        "repositoryRoot": str(repository.resolve()),
        "projectionRoot": str(projection_root.resolve()),
        "nativeRoot": str(native_root.resolve()),
        "homeRoot": str(isolated_home),
        "projectTrusted": True,
        "sessionRoot": str(session_root),
        "sessionId": session_id,
        "receiptPath": str((session_root / "receipts" / "rpc.json").resolve()),
        "modelDefinitions": {
            "deepseek": _model_definition("deepseek-flash"),
            "zai-coding-cn": _model_definition("glm-4.6"),
        },
        "logicalModelBinding": selected_model,
    }
    completed = subprocess.run(
        [
            NODE or "node",
            *((str(PI_CONTROLLED_LOADER), "run-tui") if selected_model else (str(PI_RPC_DRIVER), str(PI_CONTROLLED_LOADER))),
            json.dumps(payload, separators=(",", ":")),
        ],
        input='{"id":"state","type":"get_state"}\n',
        check=False,
        cwd=cwd,
        env={
            "HOME": str(isolated_home),
            "PATH": os.environ.get("PATH", ""),
            "PI_CODING_AGENT_DIR": str(native_root.resolve()),
            "PI_OFFLINE": "1",
            "PI_TELEMETRY": "0",
        },
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    rows = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
    state = next((row for row in rows if row.get("id") == "state"), None)
    return state, completed.stderr, session_file


def _rebind_warnings(stderr: str) -> list[dict[str, object]]:
    warnings: list[dict[str, object]] = []
    for line in stderr.splitlines():
        prefix = "PI_CONTROLLED_LOADER_WARNING "
        if line.startswith(prefix):
            warnings.append(json.loads(line[len(prefix):]))
    return warnings


def test_a_stale_session_provider_is_rebound_to_the_agent_configuration(
    tmp_path: Path,
) -> None:
    """The session says zai; the agent's configuration is deepseek.

    Reusing zai would walk another vendor's quota silently, so the loader must
    rebind to deepseek and say so once, with no credential in the log.
    """

    state, stderr, session_file = _session_state(
        tmp_path, ("zai-coding-cn", "glm-4.6")
    )

    assert state is not None and state["success"] is True, stderr
    assert state["data"]["model"]["provider"] == "deepseek"
    assert state["data"]["model"]["id"] == "deepseek-flash"

    warnings = _rebind_warnings(stderr)
    assert len(warnings) == 1, stderr
    warning = warnings[0]
    assert warning["event"] == "session.provider.rebound"
    assert warning["sessionId"] == "rebind-session"
    assert warning["recordedProvider"] == "zai-coding-cn"
    assert warning["recordedModel"] == "glm-4.6"
    assert warning["configuredProvider"] == "deepseek"
    assert warning["configuredModel"] == "deepseek-flash"
    assert "sk-fake" not in stderr

    # Durable: the next resume must read deepseek, not the stale vendor.
    selections = [
        json.loads(line)
        for line in session_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        entry.get("type") == "model_change"
        and entry.get("provider") == "deepseek"
        and entry.get("modelId") == "deepseek-flash"
        for entry in selections
    )


def test_a_session_of_another_model_is_refused_for_a_selected_model(tmp_path: Path) -> None:
    state, stderr, session_file = _session_state(
        tmp_path, ("zai-coding-cn", "glm-4.6"), selected_model=True
    )

    assert state is None
    assert "MOBE_PI_START_FAILURE:MODEL_RESUME_MISMATCH" in stderr.splitlines()
    assert "sk-fake" not in stderr
    assert "deepseek" not in session_file.read_text(encoding="utf-8")


def test_a_matching_session_provider_is_left_alone(tmp_path: Path) -> None:
    """No drift, no rewrite: the guard must not fire on every resume."""

    state, stderr, session_file = _session_state(
        tmp_path, ("deepseek", "deepseek-flash")
    )

    assert state is not None and state["success"] is True, stderr
    assert state["data"]["model"]["provider"] == "deepseek"
    assert _rebind_warnings(stderr) == []

    selections = [
        json.loads(line)
        for line in session_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert (
        sum(1 for entry in selections if entry.get("type") == "model_change") == 1
    )
