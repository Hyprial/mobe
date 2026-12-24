"""#2639: a Codex start writes mobe's own files and leaves the rest of CODEX_HOME alone."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.domain.cells.kinds.agent.runtime import resolve_agent_runtime_context
from mobe.core.edge.adapters.harness.codex import native_env
from mobe.core.edge.adapters.harness.codex import (
    CodexAgentHomeError,
    _validate_codex_native_load,
    prepare_codex_runtime_context,
)
from mobe.core.edge.adapters.harness.codex.projection import (
    codex_projection_body_for_model_vendor,
    files as own_files,
    portable_relative_name,
    write_codex_files,
)
from mobe.core.runtime.agent.home.config import AgentConfig, build_native_projection
from mobe.core.runtime.ports.interface import AgentConfigError
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE

from ..support import _native_responses

OWN = 'cli_auth_credentials_store = "file"\nmodel = "first"\n'
CHANGED = 'cli_auth_credentials_store = "file"\nmodel = "second"\n'
CONFIG = "native/codex/config.toml"
AGENTS = "native/codex/AGENTS.md"
SKILL = "shared/skills/mine/SKILL.md"


class Agent:
    def __init__(self, tmp_path: Path, provider: str | None = None) -> None:
        self.source = tmp_path / "personality"
        self.source.mkdir()
        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        (tmp_path / "mobe").mkdir()
        self.registry = AgentRegistry(
            tmp_path / "state" / "agents.sqlite3",
            owner="owner",
            machine="node",
            mobe_home=tmp_path / "mobe",
        )
        self.registry.create(
            "worker",
            cwd=str(tmp_path / "work"),
            config={
                "sources": [{"path": str(self.source), "required": True}],
                "discovery": "explicit-only",
            },
            provider=provider,
        )
        self.registry.ensure_home("worker")

    def put(self, relative: str, text: str) -> None:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def drop(self, relative: str) -> None:
        (self.source / relative).unlink()

    def context(self):  # type: ignore[no-untyped-def]
        context = resolve_agent_runtime_context(
            registry=self.registry,
            agent_name="worker",
            harness="codex",
            cwd=self.registry.require("worker").cwd,
            tool_profile=TEST_TOOL_PROFILE,
        )
        assert context is not None
        return context

    def start(self):  # type: ignore[no-untyped-def]
        return prepare_codex_runtime_context(self.context())

    @property
    def home(self) -> Path:
        return self.context().roots.native_root

    @property
    def record(self) -> Path:
        context = self.context()
        return (
            context.roots.agent_home / "state" / "config" / context.entity_token
            / "codex-written-files.json"
        )


@pytest.fixture
def agent(tmp_path: Path):  # type: ignore[no-untyped-def]
    built = Agent(tmp_path)
    yield built
    built.registry.close()


def _kept(prepared) -> list:  # type: ignore[no-untyped-def]
    return [notice for notice in prepared.notices if notice.code == "CODEX_CONFIG_FILE_KEPT"]


def _leave_codex_files(home: Path, outside: Path) -> dict[str, bytes]:
    files = {
        "HOST_NOTES.md": b"never heard of\n",
        "tmp/path/codex-arg0AbC123/.lock": b"",
        "rules/default.rules": b"allow\n",
        "state_9.sqlite": b"state",
    }
    for relative, body in files.items():
        path = home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    (home / "tmp" / "path" / "codex-arg0AbC123" / "apply_patch").symlink_to(outside / "codex")
    (home / "skills").mkdir(exist_ok=True)
    (home / "skills" / "linked").symlink_to(outside)
    return files


def test_stop_and_start_twice_leaves_codex_and_user_files(agent: Agent) -> None:
    agent.put(CONFIG, OWN)
    agent.start()
    home = agent.home
    files = _leave_codex_files(home, agent.outside)

    agent.start()
    agent.start()

    assert {name: (home / name).read_bytes() for name in files} == files
    assert (home / "tmp" / "path" / "codex-arg0AbC123" / "apply_patch").is_symlink()
    assert (home / "skills" / "linked").is_symlink()
    assert list(agent.outside.iterdir()) == []


def test_trust_written_by_codex_does_not_stop_a_start_and_the_source_wins(
    agent: Agent,
) -> None:
    agent.put(CONFIG, OWN)
    agent.start()
    config = agent.home / "config.toml"
    config.write_text(
        OWN + '[projects."/elsewhere"]\ntrust_level = "trusted"\n', encoding="utf-8"
    )

    agent.start()

    assert config.read_text(encoding="utf-8") == OWN


def test_changed_source_is_written_and_recorded_outside_the_codex_home(
    agent: Agent,
) -> None:
    agent.put(CONFIG, OWN)
    agent.put(SKILL, "one\n")
    agent.start()
    agent.put(CONFIG, CHANGED)
    agent.put(SKILL, "two\n")

    prepared = agent.start()

    home = agent.home
    assert (home / "config.toml").read_text(encoding="utf-8") == CHANGED
    assert (home / "skills" / "mine" / "SKILL.md").read_text(encoding="utf-8") == "two\n"
    assert _kept(prepared) == []
    assert not agent.record.is_relative_to(home)
    assert json.loads(agent.record.read_text(encoding="utf-8"))["files"] == {
        "config.toml": hashlib.sha256(CHANGED.encode()).hexdigest(),
        "skills/mine/SKILL.md": hashlib.sha256(b"two\n").hexdigest(),
    }


def test_files_that_left_the_source_are_removed_and_folders_stay(agent: Agent) -> None:
    for relative in (CONFIG, AGENTS, SKILL):
        agent.put(relative, OWN)
    agent.start()
    for relative in (CONFIG, AGENTS, SKILL):
        agent.drop(relative)

    prepared = agent.start()

    home = agent.home
    assert not (home / "config.toml").exists()
    assert not (home / "AGENTS.md").exists()
    assert not (home / "skills" / "mine" / "SKILL.md").exists()
    assert (home / "skills" / "mine").is_dir()
    assert _kept(prepared) == []


def test_an_edited_file_that_left_the_source_is_kept_and_named_once(agent: Agent) -> None:
    agent.put(CONFIG, OWN)
    agent.put(AGENTS, "from the source\n")
    agent.start()
    edited = agent.home / "AGENTS.md"
    edited.write_text("edited by the user\n", encoding="utf-8")
    agent.drop(AGENTS)

    first = agent.start()
    second = agent.start()

    assert edited.read_text(encoding="utf-8") == "edited by the user\n"
    [notice] = _kept(first)
    assert "AGENTS.md" in notice.message
    assert notice.path == str(agent.home / "AGENTS.md")
    assert _kept(second) == []


def test_a_linked_config_is_replaced_and_never_written_through(agent: Agent) -> None:
    agent.put(CONFIG, OWN)
    agent.start()
    elsewhere = agent.outside / "config.toml"
    elsewhere.write_text("model = 'theirs'\n", encoding="utf-8")
    config = agent.home / "config.toml"
    config.unlink()
    config.symlink_to(elsewhere)

    agent.start()

    assert not config.is_symlink()
    assert config.read_text(encoding="utf-8") == OWN
    assert elsewhere.read_text(encoding="utf-8") == "model = 'theirs'\n"


def test_a_linked_parent_folder_refuses_and_nothing_is_written_outside(
    agent: Agent,
) -> None:
    agent.put(SKILL, "one\n")
    (agent.home / "skills").symlink_to(agent.outside)

    with pytest.raises(CodexAgentHomeError, match="skills is a link"):
        agent.start()

    assert list(agent.outside.iterdir()) == []


def test_a_source_file_named_sessions_cannot_replace_the_session_link(
    agent: Agent,
) -> None:
    agent.put("native/codex/sessions", "not a folder\n")

    with pytest.raises(CodexAgentHomeError, match="a folder is in its place"):
        agent.start()

    sessions = agent.home / "sessions"
    assert sessions.is_symlink()
    assert sessions.resolve() == agent.context().roots.session_root.resolve()


def test_a_later_preparation_writes_nothing(agent: Agent) -> None:
    agent.put(CONFIG, OWN)
    prepared = agent.start()
    config = agent.home / "config.toml"
    config.write_text(CHANGED, encoding="utf-8")
    record = agent.record.read_bytes()

    prepare_codex_runtime_context(replace(prepared, authority_prepared=True))

    assert config.read_text(encoding="utf-8") == CHANGED
    assert agent.record.read_bytes() == record


@pytest.mark.parametrize("damage", ["not json", "outside path", "link"])
def test_an_unusable_record_removes_nothing(agent: Agent, damage: str) -> None:
    agent.put(CONFIG, OWN)
    agent.put(AGENTS, "from the source\n")
    agent.start()
    victim = agent.home.parent / "victim"
    victim.write_text("theirs\n", encoding="utf-8")
    victim.chmod(0o600)
    record = agent.record
    valid = record.read_bytes()
    elsewhere = agent.outside / "record.json"
    if damage == "not json":
        record.write_text("{", encoding="utf-8")
    elif damage == "outside path":
        value = json.loads(valid)
        value["files"]["../victim"] = hashlib.sha256(b"theirs\n").hexdigest()
        record.write_text(json.dumps(value), encoding="utf-8")
    else:
        elsewhere.write_bytes(valid)
        elsewhere.chmod(0o600)
        record.unlink()
        record.symlink_to(elsewhere)
    agent.drop(AGENTS)

    agent.start()

    assert (agent.home / "AGENTS.md").read_text(encoding="utf-8") == "from the source\n"
    assert victim.read_text(encoding="utf-8") == "theirs\n"
    assert not record.is_symlink()
    if damage == "link":
        assert elsewhere.read_bytes() == valid


def test_an_agent_made_before_the_record_keeps_what_the_source_no_longer_names(
    agent: Agent,
) -> None:
    home = agent.home
    for name in ("config.toml", "AGENTS.md"):
        (home / name).write_text("written by an older mobe\n", encoding="utf-8")
        (home / name).chmod(0o600)
    agent.put(AGENTS, "from the source\n")

    prepared = agent.start()

    assert (home / "config.toml").read_text(encoding="utf-8") == "written by an older mobe\n"
    assert (home / "AGENTS.md").read_text(encoding="utf-8") == "from the source\n"
    assert _kept(prepared) == []
    agent.drop(AGENTS)
    agent.start()
    assert not (home / "AGENTS.md").exists()
    assert (home / "config.toml").exists()


def test_custom_provider_file_is_rewritten_and_then_removed_as_its_own(
    tmp_path: Path,
) -> None:
    agent = Agent(tmp_path, provider="deepseek")
    try:
        agent.put(CONFIG, OWN)
        agent.start()
        agent.put(CONFIG, CHANGED)
        agent.start()
        config = agent.home / "config.toml"
        body = config.read_text(encoding="utf-8")
        assert 'cli_auth_credentials_store = "ephemeral"' in body
        assert 'model = "second"' in body

        agent.drop(CONFIG)
        prepared = agent.start()

        assert not config.exists()
        assert _kept(prepared) == []
    finally:
        agent.registry.close()


def test_a_config_readable_by_others_passes_the_native_load_check(tmp_path: Path) -> None:
    native_root, workspace, initialize, config, account, skills = _native_responses(tmp_path)
    (native_root / "config.toml").chmod(0o644)

    evidence = _validate_codex_native_load(
        initialize=initialize, config_read=config, account_read=account,
        skills_list=skills, native_root=native_root, cwd=workspace, model_provider="openai",
    )

    assert evidence.codex_home == str(native_root)


@pytest.mark.parametrize(
    "name",
    [
        "..\\victim",
        "link\\victim",
        "C:\\x\\victim",
        "C:victim",
        "\\\\host\\share\\x",
        "a.md:stream",
        "skills/a.md:stream",
        "auth.json.",
        "link /victim",
    ],
)
def test_a_name_windows_would_read_differently_is_unusable_there(name: str) -> None:
    assert not portable_relative_name(name, PureWindowsPath)


@pytest.mark.parametrize("flavour", [PurePosixPath, PureWindowsPath])
def test_only_a_plain_relative_name_is_usable(flavour: type) -> None:
    assert portable_relative_name("skills/mine/SKILL.md", flavour)
    for name in ("", ".", "./a", "a/./b", "a//b", "a/", "../a", "a/../b", "/a"):
        assert not portable_relative_name(name, flavour), name


def test_a_bad_source_name_refuses_before_anything_changes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    record = tmp_path / "record" / "written.json"
    write_codex_files(home, {"a.md": b"one"}, record=record)
    before = record.read_bytes()

    with pytest.raises(CodexAgentHomeError, match="rename it in the config source"):
        write_codex_files(home, {"../victim": b"two"}, record=record)

    assert (home / "a.md").read_bytes() == b"one"
    assert record.read_bytes() == before
    assert not (tmp_path / "victim").exists()


def _private_file(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def test_a_failed_start_claims_only_what_it_wrote(agent: Agent) -> None:
    names = ("a.md", "b.md", "m.md", "z.md")
    for name in names:
        agent.put(f"native/codex/{name}", "same\n")
    home = agent.home
    for name in ("a.md", "z.md"):
        _private_file(home / name, "same\n")
    (home / "m.md").mkdir()

    with pytest.raises(CodexAgentHomeError, match="a folder is in its place"):
        agent.start()

    assert set(json.loads(agent.record.read_bytes())["files"]) == {"b.md"}
    (home / "m.md").rmdir()
    for name in names:
        agent.drop(f"native/codex/{name}")
    agent.start()

    assert not (home / "b.md").exists()
    assert (home / "a.md").exists()
    assert (home / "z.md").exists()


def test_a_crash_between_write_and_record_leaves_the_file_unclaimed(
    agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent.put(AGENTS, "from the source\n")
    record = agent.record
    real = own_files.write_private_file_atomic

    def fail_on_record(path, body, **options):  # type: ignore[no-untyped-def]
        if Path(path) == record:
            raise OSError("stopped here")
        return real(path, body, **options)

    with monkeypatch.context() as patch:
        patch.setattr(own_files, "write_private_file_atomic", fail_on_record)
        with pytest.raises(CodexAgentHomeError, match="cannot record"):
            agent.start()

    assert (agent.home / "AGENTS.md").exists()
    assert not record.exists()
    agent.drop(AGENTS)
    agent.start()
    assert (agent.home / "AGENTS.md").exists()


def test_a_dropped_entry_stays_dropped_when_the_start_then_fails(agent: Agent) -> None:
    agent.put(CONFIG, OWN)
    agent.put(AGENTS, "from the source\n")
    agent.start()
    agent.drop(AGENTS)
    agent.put("native/codex/m.md", "new\n")
    home = agent.home
    (home / "m.md").mkdir()

    with pytest.raises(CodexAgentHomeError, match="a folder is in its place"):
        agent.start()

    assert not (home / "AGENTS.md").exists()
    assert set(json.loads(agent.record.read_bytes())["files"]) == {"config.toml"}
    _private_file(home / "AGENTS.md", "from the source\n")
    (home / "m.md").rmdir()
    agent.start()
    assert (home / "AGENTS.md").exists()


def test_a_rename_of_case_only_deletes_nothing_and_says_nothing(agent: Agent) -> None:
    agent.put("native/codex/agents.md", "first\n")
    agent.start()
    home = agent.home
    if not (home / "AGENTS.md").exists():
        os.link(home / "agents.md", home / "AGENTS.md")
    (home / "agents.md").write_text("edited\n", encoding="utf-8")
    agent.drop("native/codex/agents.md")
    agent.put(AGENTS, "second\n")

    prepared = agent.start()

    assert (home / "AGENTS.md").read_text(encoding="utf-8") == "second\n"
    assert (home / "agents.md").exists()
    assert _kept(prepared) == []
    assert set(json.loads(agent.record.read_bytes())["files"]) == {"AGENTS.md"}


@pytest.mark.parametrize(
    "item", ["native/codex/Auth.json", "native/claude/.Credentials.json", "native/pi/Models.json"]
)
def test_a_login_name_is_refused_in_any_case(tmp_path: Path, item: str) -> None:
    path = tmp_path / "source" / item
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(AgentConfigError, match="credential-bearing"):
        AgentConfig(str(tmp_path / "source")).freeze_manifest()


def test_two_codex_items_that_differ_only_in_case_are_both_named(tmp_path: Path) -> None:
    source = tmp_path / "source"
    items = ("native/codex/skills/x/skill.md", "shared/skills/x/SKILL.md")
    for item in items:
        path = source / item
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    manifest = AgentConfig(str(source)).freeze_manifest()

    with pytest.raises(AgentConfigError, match="differ only in case") as refused:
        build_native_projection(manifest, "codex")

    assert all(item in str(refused.value) for item in items)
    build_native_projection(manifest, "claude")


def test_config_toml_in_another_case_keeps_the_ephemeral_store() -> None:
    body = codex_projection_body_for_model_vendor("Config.toml", OWN.encode(), "deepseek")

    assert b'cli_auth_credentials_store = "ephemeral"' in body


def test_a_linked_config_without_a_source_fails_the_native_load_check(tmp_path: Path) -> None:
    native_root, workspace, initialize, config, account, skills = _native_responses(tmp_path)
    elsewhere = _private_file(tmp_path / "theirs.toml", "model = 'theirs'\n")
    (native_root / "config.toml").unlink()
    (native_root / "config.toml").symlink_to(elsewhere)

    with pytest.raises(CodexAgentHomeError, match="must be a regular file"):
        _validate_codex_native_load(
            initialize=initialize, config_read=config, account_read=account,
            skills_list=skills, native_root=native_root, cwd=workspace, model_provider="openai",
        )


def test_the_sessions_link_is_judged_by_the_platform_link_check(
    agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = replace(agent.start(), authority_prepared=True)
    sessions = agent.home / "sessions"
    for is_link in (True, False):
        asked: list[Path] = []

        def answer(path, is_link=is_link, asked=asked):  # type: ignore[no-untyped-def]
            asked.append(Path(path))
            return is_link

        with monkeypatch.context() as patch:
            patch.setattr(native_env.manysys, "is_directory_link", answer)
            if is_link:
                prepare_codex_runtime_context(prepared)
            else:
                with pytest.raises(CodexAgentHomeError, match="not bound"):
                    prepare_codex_runtime_context(prepared)
        assert asked == [sessions]


def test_a_receipt_of_another_harness_is_refused(agent: Agent) -> None:
    context = agent.context()
    claude = resolve_agent_runtime_context(
        registry=agent.registry,
        agent_name="worker",
        harness="claude",
        cwd=agent.registry.require("worker").cwd,
        tool_profile=TEST_TOOL_PROFILE,
    )
    assert claude is not None
    receipt = replace(
        claude.projection_receipt, projection_root=str(context.roots.projection_root)
    )

    with pytest.raises(CodexAgentHomeError, match="belongs to 'claude'"):
        prepare_codex_runtime_context(replace(context, projection_receipt=receipt))
