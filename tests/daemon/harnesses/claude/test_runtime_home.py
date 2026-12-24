from __future__ import annotations

import dataclasses
from pathlib import Path
import pytest
from mobe.core.domain.cells.kinds.agent.runtime.context import resolve_agent_runtime_context
from mobe.kernel import harden_private_path, posix_metadata_enforced
from tests.support.windows_suite.private_paths import make_nonprivate
from mobe.core.edge.adapters.harness.claude.runtime import ClaudeRuntimeError, prepare_claude_runtime_context, validate_claude_auth_environment
from mobe.kernel import ipc_errors

from .support import _configured_claude_launch
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE


def test_claude_native_view_is_idempotent_and_rejects_drift(tmp_path: Path) -> None:
    registry, context, _channel, _launch = _configured_claude_launch(tmp_path)
    try:
        prepare_claude_runtime_context(context)
        prepare_claude_runtime_context(context)
        settings = context.roots.native_root / "settings.json"
        settings.write_text('{"model":"drifted"}\n', encoding="utf-8")

        with pytest.raises(ClaudeRuntimeError, match="projection drifted"):
            prepare_claude_runtime_context(context)
    finally:
        registry.close()


def test_claude_native_view_switches_to_a_new_config_revision(tmp_path: Path) -> None:
    registry, first, _channel, _launch = _configured_claude_launch(tmp_path)
    try:
        extra = first.roots.config_source / "native" / "claude" / "obsolete.md"
        extra.write_text("remove-me\n", encoding="utf-8")
        first_with_extra = resolve_agent_runtime_context(
            registry=registry,
            agent_name="claude-worker",
            harness="claude",
            cwd=str(tmp_path / "work"),
            tool_profile=TEST_TOOL_PROFILE,
        )
        assert first_with_extra is not None
        prepare_claude_runtime_context(first_with_extra)
        assert (first_with_extra.roots.native_root / "obsolete.md").is_file()

        extra.unlink()
        source = first.roots.config_source / "native" / "claude" / "settings.json"
        source.write_text('{"model":"p23-revision-two"}\n', encoding="utf-8")
        second = resolve_agent_runtime_context(
            registry=registry,
            agent_name="claude-worker",
            harness="claude",
            cwd=str(tmp_path / "work"),
            tool_profile=TEST_TOOL_PROFILE,
        )
        assert second is not None
        assert second.config_revision != first_with_extra.config_revision

        prepare_claude_runtime_context(second)

        settings = second.roots.native_root / "settings.json"
        assert settings.is_file()
        assert not settings.is_symlink()
        assert settings.read_text() == '{"model":"p23-revision-two"}\n'
        assert not (second.roots.native_root / "obsolete.md").exists()
    finally:
        registry.close()


def test_claude_native_view_rejects_session_root_collision(tmp_path: Path) -> None:
    registry, context, _channel, _launch = _configured_claude_launch(tmp_path)
    try:
        (context.roots.native_root / "projects").mkdir()

        with pytest.raises(ClaudeRuntimeError, match="authorized session root"):
            prepare_claude_runtime_context(context)
    finally:
        registry.close()


def test_claude_runtime_rejects_missing_p2_credential(tmp_path: Path) -> None:
    native_root = tmp_path / "native-claude"
    native_root.mkdir()

    with pytest.raises(ClaudeRuntimeError) as raised:
        validate_claude_auth_environment(native_root, {})

    assert raised.value.code == ipc_errors.HARNESS_CREDENTIAL_MISSING
    assert str(native_root / ".credentials.json") in str(raised.value)

    credentials = native_root / ".credentials.json"
    credentials.touch()
    harden_private_path(credentials, mode=0o600)
    with pytest.raises(ClaudeRuntimeError) as empty:
        validate_claude_auth_environment(native_root, {})
    assert empty.value.code == ipc_errors.HARNESS_CREDENTIAL_MISSING


def test_claude_runtime_accepts_each_supported_credential_source(
    tmp_path: Path,
) -> None:
    native_root = tmp_path / "native-claude"
    native_root.mkdir()
    credentials = native_root / ".credentials.json"
    credentials.write_text("P23_FILE_SENTINEL_NOT_A_SECRET\n", encoding="utf-8")
    harden_private_path(credentials, mode=0o600)

    validate_claude_auth_environment(native_root, {})

    credentials.unlink()
    validate_claude_auth_environment(
        native_root,
        {"ANTHROPIC_AUTH_TOKEN": "P23_ENV_SENTINEL_NOT_A_SECRET"},
    )


def test_claude_runtime_preserves_credential_shape_rejections(
    tmp_path: Path,
) -> None:
    native_root = tmp_path / "native-claude"
    native_root.mkdir()
    credentials = native_root / ".credentials.json"
    credentials.write_text("P23_FILE_SENTINEL_NOT_A_SECRET\n", encoding="utf-8")
    make_nonprivate(credentials)
    reason = "mode must be 0600" if posix_metadata_enforced() else "unsafe-acl"

    with pytest.raises(ClaudeRuntimeError, match=reason) as wrong_mode:
        validate_claude_auth_environment(native_root, {})
    assert wrong_mode.value.code is None

    credentials.unlink()
    target = tmp_path / "credential-target"
    target.write_text("P23_FILE_SENTINEL_NOT_A_SECRET\n", encoding="utf-8")
    credentials.symlink_to(target)
    with pytest.raises(ClaudeRuntimeError, match="must be a regular file") as symlink:
        validate_claude_auth_environment(native_root, {})
    assert symlink.value.code is None


@pytest.mark.parametrize("removed", ["projects", "settings.json"])
def test_authority_prepared_claude_view_is_verified_without_recreation(tmp_path, removed):
    from mobe.kernel import manysys

    registry, context, _channel, _launch = _configured_claude_launch(tmp_path)
    try:
        prepare_claude_runtime_context(context)
        prepared = dataclasses.replace(context, authority_prepared=True)
        prepare_claude_runtime_context(prepared)
        missing = context.roots.native_root / removed
        if removed == "projects":
            manysys.unlink_directory_link(missing)
        else:
            missing.unlink()
        with pytest.raises(ClaudeRuntimeError, match="authority-prepared"):
            prepare_claude_runtime_context(prepared)
        assert not missing.exists() and not manysys.is_directory_link(missing)
    finally:
        registry.close()
