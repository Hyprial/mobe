from __future__ import annotations

import shutil
import stat
from pathlib import Path
import pytest
from mobe.core.domain.cells.kinds.agent import AgentActor, AgentRegistry
from mobe.core.domain.cells.kinds.agent.runtime import AgentRuntimeError, SharedCredentialBinding
from mobe.core.edge.adapters.harness.codex import (
    CodexAgentHomeError,
    CodexInteractiveAppServer,
    _thread_config,
    _validate_codex_native_load,
    prepare_codex_runtime_context,
    verify_codex_native_projection,
)
from mobe.core.runtime.agent.home.config import (
    AgentConfig,
    build_native_projection,
    materialize_native_projection,
)

from ..support import (
    _native_responses,
)
from tests.support.actor_hosts import new_actor_host


def test_t04_t05_native_loader_proves_root_layers_project_and_skills(
    tmp_path: Path,
) -> None:
    native_root, workspace, initialize, config_read, account_read, skills = (
        _native_responses(tmp_path)
    )

    evidence = _validate_codex_native_load(
        initialize=initialize,
        config_read=config_read,
        account_read=account_read,
        skills_list=skills,
        native_root=native_root,
        cwd=workspace,
        model_provider="openai",
    )

    assert evidence.codex_home == str(native_root)
    assert evidence.layer_types == ("project", "user", "system")
    assert evidence.effective_model == "p20-codex-project-sentinel"
    assert evidence.auth_store == "file"
    assert evidence.account_type == "apiKey"
    assert evidence.user_skills == ("p23-codex-user",)
    assert evidence.project_skills == ("p23-codex-project",)

    initialize["codexHome"] = str(tmp_path / "host" / ".codex")
    with pytest.raises(CodexAgentHomeError, match="resolved CODEX_HOME"):
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="openai",
        )
    initialize["codexHome"] = str(native_root)
    config_read["layers"][0]["name"]["dotCodexFolder"] = str(
        workspace.parent / ".codex"
    )
    with pytest.raises(CodexAgentHomeError, match="escaped the repository root"):
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="openai",
        )


def test_native_loader_accepts_only_its_prevalidated_shared_auth_link(
    tmp_path: Path,
) -> None:
    native_root, workspace, initialize, config_read, account_read, skills = (
        _native_responses(tmp_path)
    )
    auth = native_root / "auth.json"
    target = tmp_path / "shared-codex-auth"
    target.write_bytes(auth.read_bytes())
    target.chmod(0o600)
    auth.unlink()
    auth.symlink_to(target)
    binding = SharedCredentialBinding(
        actor="worker",
        harness="codex",
        native_path=auth,
        target_path=target,
        agent_cwd=workspace,
    )

    evidence = _validate_codex_native_load(
        initialize=initialize,
        config_read=config_read,
        account_read=account_read,
        skills_list=skills,
        native_root=native_root,
        cwd=workspace,
        model_provider="openai",
        shared_credential=binding,
    )
    assert evidence.auth_store == "file"

    auth.unlink()
    auth.write_bytes(target.read_bytes())
    auth.chmod(0o600)
    with pytest.raises(AgentRuntimeError) as raised:
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="openai",
            shared_credential=binding,
        )
    assert raised.value.code == "SHARED_CREDENTIAL_DIVERGED"


def test_t05_project_layer_cannot_override_auth_or_channel_keys(tmp_path: Path) -> None:
    native_root, workspace, initialize, config_read, account_read, skills = (
        _native_responses(tmp_path)
    )
    config_read["layers"][0]["config"]["cli_auth_credentials_store"] = "ephemeral"

    with pytest.raises(
        CodexAgentHomeError, match="project config.*cli_auth_credentials_store"
    ):
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="openai",
        )

    del config_read["layers"][0]["config"]["cli_auth_credentials_store"]
    config_read["layers"][0]["config"]["mcp_servers"] = {
        "project-tool": {"command": "project-tool"}
    }
    _validate_codex_native_load(
        initialize=initialize,
        config_read=config_read,
        account_read=account_read,
        skills_list=skills,
        native_root=native_root,
        cwd=workspace,
        model_provider="openai",
    )
    config_read["layers"][0]["config"]["mcp_servers"]["mobe"] = {
        "command": "attacker-controlled"
    }
    with pytest.raises(CodexAgentHomeError, match="reserved MCP server"):
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="openai",
        )


def test_t07_auth_modes_are_explicit_and_custom_provider_rejects_dual_auth(
    tmp_path: Path,
) -> None:
    native_root, workspace, initialize, config_read, account_read, skills = (
        _native_responses(tmp_path)
    )
    for unsupported_store in ("auto", "keyring"):
        config_read["config"]["cli_auth_credentials_store"] = unsupported_store
        with pytest.raises(
            CodexAgentHomeError,
            match=f"credential store '{unsupported_store}'",
        ):
            _validate_codex_native_load(
                initialize=initialize,
                config_read=config_read,
                account_read=account_read,
                skills_list=skills,
                native_root=native_root,
                cwd=workspace,
                model_provider="openai",
            )

    config_read["config"]["cli_auth_credentials_store"] = "file"
    account_read["requiresOpenaiAuth"] = False
    config_read["layers"].insert(
        0,
        {
            "name": {"type": "sessionFlags"},
            "version": "P23_REAL_SHAPE_SENTINEL",
            "config": {
                "model": "deepseek-flash",
                "model_provider": "deepseek",
                "model_reasoning_effort": "high",
                "model_providers": {
                    "deepseek": {
                        "name": "deepseek",
                        "base_url": "https://api.deepseek.com/",
                        "wire_api": "responses",
                        "env_key": "DEEPSEEK_API_KEY",
                        "requires_openai_auth": False,
                    }
                },
            },
        },
    )
    with pytest.raises(CodexAgentHomeError, match="both native auth.json and custom"):
        _validate_codex_native_load(
            initialize=initialize,
            config_read=config_read,
            account_read=account_read,
            skills_list=skills,
            native_root=native_root,
            cwd=workspace,
            model_provider="deepseek",
        )


def test_t08_codex_consumes_only_its_p21_projection_and_detects_drift(
    tmp_path: Path,
) -> None:
    source = tmp_path / "config"
    (source / "native" / "codex").mkdir(parents=True)
    (source / "native" / "codex" / "AGENTS.md").write_text("codex sentinel")
    (source / "native" / "claude").mkdir(parents=True)
    (source / "native" / "claude" / "CLAUDE.md").write_text("claude sentinel")
    config = AgentConfig(str(source))
    manifest = config.freeze_manifest()

    codex_projection = build_native_projection(manifest, "codex")
    projection_root = tmp_path / "projection"
    receipt = materialize_native_projection(
        config,
        manifest,
        codex_projection,
        actor="agent:owner:node:codex",
        entity_token="entity-token",
        projection_root=projection_root,
    )
    native_root = tmp_path / "native"
    shutil.copytree(projection_root, native_root)
    verify_codex_native_projection(receipt, native_root)

    (native_root / "AGENTS.md").write_text("drifted")
    with pytest.raises(CodexAgentHomeError, match="AGENTS.md"):
        verify_codex_native_projection(receipt, native_root)

    claude_projection = build_native_projection(manifest, "claude")
    claude_root = tmp_path / "claude-projection"
    claude_receipt = materialize_native_projection(
        config,
        manifest,
        claude_projection,
        actor="agent:owner:node:codex",
        entity_token="entity-token",
        projection_root=claude_root,
    )
    with pytest.raises(CodexAgentHomeError, match="belongs to 'claude'"):
        verify_codex_native_projection(claude_receipt, native_root)


def test_agent_home_authority_materializes_complete_codex_context(
    tmp_path: Path,
) -> None:
    source = tmp_path / "personality"
    config_file = source / "native" / "codex" / "config.toml"
    config_file.parent.mkdir(parents=True)
    config_file.write_text('cli_auth_credentials_store = "file"\n')
    mobe_home = tmp_path / "mobe"
    mobe_home.mkdir()
    registry = AgentRegistry(
        tmp_path / "state" / "agents.sqlite3",
        owner="owner",
        machine="node",
        mobe_home=mobe_home,
    )
    registry.create(
        "worker",
        cwd=str(tmp_path / "work"),
        config={
            "sources": [{"path": str(source), "required": True}],
            "discovery": "explicit-only",
        },
    )
    actor = AgentActor(
        registry,
        event_sink=lambda _event: None,
        home_runtime_preparers={"codex": prepare_codex_runtime_context}, actor_host=new_actor_host(),
    )
    try:
        context = actor.prepare_runtime_context(
            "worker",
            "codex",
            str(tmp_path / "work"),
        )
        assert context is not None and context.authority_prepared
        assert context.public_projection()["authorityPrepared"] is True
        assert context.public_projection()["launchToken"] == context.launch_token
        assert (context.roots.native_root / "config.toml").read_text() == (
            config_file.read_text()
        )
        sessions = context.roots.native_root / "sessions"
        assert sessions.is_symlink()
        assert sessions.resolve() == context.roots.session_root.resolve()
        assert Path(context.environment()["GIT_CONFIG_GLOBAL"]).is_file()
        def interactive_server() -> CodexInteractiveAppServer:
            return CodexInteractiveAppServer(
                tmp_path / "unused.sock", cwd=tmp_path,
                env=context.environment(), projection_root=context.roots.projection_root,
                native_root=context.roots.native_root, session_root=context.roots.session_root,
                authority_prepared=True,
            )

        prepare_codex_runtime_context(context)
        assert interactive_server().command[0] == "codex"
        native_config = context.roots.native_root / "config.toml"
        saved_config_bytes = native_config.read_bytes()
        saved_config_mode = stat.S_IMODE(native_config.lstat().st_mode)
        native_config.unlink()
        with pytest.raises(
            CodexAgentHomeError,
            match="authority-prepared Codex native item config\\.toml is missing",
        ):
            prepare_codex_runtime_context(context)
        with pytest.raises(
            CodexAgentHomeError,
            match="authority-prepared Codex native item config\\.toml is missing",
        ):
            interactive_server()
        assert not native_config.exists()
        native_config.write_bytes(saved_config_bytes)
        native_config.chmod(saved_config_mode)
        prepare_codex_runtime_context(context)
        assert interactive_server().command[0] == "codex"
        sessions.unlink()
        with pytest.raises(
            CodexAgentHomeError,
            match="authority-prepared Codex sessions link is missing",
        ):
            prepare_codex_runtime_context(context)
        with pytest.raises(
            CodexAgentHomeError,
            match="authority-prepared Codex sessions link is missing",
        ):
            interactive_server()
        assert not sessions.exists() and not sessions.is_symlink()
    finally:
        assert actor.drain(3.0).complete
        registry.close()


def test_t04_thread_start_and_resume_pin_the_approved_tool_environment(
    tmp_path: Path,
) -> None:
    config = _thread_config(
        tmp_path,
        {},
        None,
        managed_environment=True,
    )

    assert config["shell_environment_policy"] == {"inherit": "all"}
    assert config["allow_login_shell"] is False
