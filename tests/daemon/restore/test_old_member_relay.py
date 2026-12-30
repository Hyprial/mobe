"""Restore Claude and Pi members launched with the old member relay (#2473).

World runs the real daemon and inbox. The fake hc holds real idle children and
paints the input box of each harness. The member's batch and reply requests
stand in for tools that run after the harness receives a notice.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import get_ident
from traceback import extract_stack
from uuid import uuid4

import pytest

from mobe.core.app.application import restore
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.notices import NOTICE
from mobe.core.app.terminals.supervisor.naming import (
    member_terminal_labels,
    member_terminal_name,
    reconcile_orphan_terminals,
)
from mobe.kernel import child_state_environment, write_private_file_atomic
from tests.daemon.routing.presence.restart_world import SETTLE_SECONDS, Host, World
from tests.daemon.terminals.fake_hc.server import _FakeError


def _program_name(argv):
    index = 0
    if argv and Path(argv[0]).name == "env":
        index = 1
        while index < len(argv):
            token = argv[index]
            if token == "--":
                index += 1
                break
            if token == "-u" and index + 1 < len(argv):
                index += 2
                continue
            if token.startswith("-") or "=" in token:
                index += 1
                continue
            break
    return Path(argv[index]).name if index < len(argv) else ""


class MemberHost(Host):
    def _terminal_run(self, params):
        with self._lock:
            record = super()._terminal_run(params)
            program = self.programs[record["address"]]
            program.look = _program_name(params["argv"])
        return record

    def _dispatch(self, method, params, stream):
        if method == "terminal.kill" and self.kills == "unconfirmed":
            return super()._dispatch("terminal.get", params, stream)
        if method == "terminal.rm":
            with self._lock:
                record = self._require_terminal(str(params.get("terminal")))
                if record.state == "live":
                    raise _FakeError("live", f"{record.address} is still running; kill it first")
                return super()._dispatch(method, params, stream)
        return super()._dispatch(method, params, stream)


@pytest.fixture
def make_world(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("MOBE_SERVICE_AUTOINSTALL", "0")
    find = shutil.which

    with ExitStack() as cleanup:
        def open_world(harness):
            built = World(tmp_path_factory.mktemp("hc"), harness=harness, others=("asker",), host_type=MemberHost, save_models=True)
            cleanup.callback(built.close)
            monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: (
                built.row.command[0] if name == harness else find(name, *args, **kwargs)))
            built.start_host()
            host = built.host
            assert host is not None
            host.kills = "ends"
            return built

        yield open_world


@pytest.fixture(params=["claude", "pi"])
def world(make_world, request):
    return make_world(request.param)


def _legacy_config(world, folder, member, session, actor):
    token = "a" * 64
    relay = str(folder / "relay.sock")
    write_private_file_atomic(folder / "member-report.sha256", sha256(token.encode()).digest())
    if world.harness == "pi":
        config = folder / "carrier.json"
        payload = {"member": member, "relay": relay, "reportToken": token,
                   "channelBuildVersion": "0.5.6.2", "channelProtocolVersion": 2}
    else:
        config = folder / "mcp.json"
        args = [
            "-m", "mobe.core.edge.api.mcp.entry", "claude-channel", "--actor", actor, "--member", member,
            "--member-relay", relay, "--session-ref", session, "--cwd", world.row.cwd,
            "--command", world.row.command[0], "--recovery-signal", str(folder / "recover"),
            "--turn-signal-dir", str(folder / "turns"),
        ]
        env = {**child_state_environment(world.home, world.app.state_dir), "MOBE_MEMBER_REPORT_TOKEN": token}
        payload = {"mcpServers": {"mobe": {"type": "stdio", "command": sys.executable, "args": args, "env": env}}}
    write_private_file_atomic(config, json.dumps(payload).encode())
    return config


def _launch_folder(world, record):
    return world.app.state_dir / f"{world.harness}-member-{record.labels['mobe.launch_id']}"


def _old_terminal(world, *, agent=None, member=None, session=None, name=None):
    agent = agent or world.agent
    member, session = member or world.member, session or world.session
    identity = agent.agent_id, member, "tui"
    launch = uuid4().hex
    folder = world.app.state_dir / f"{world.harness}-member-{launch}"
    write_private_file_atomic(folder / "session-ref", session.encode(), exclusive=True)
    actor = world.app._canonical_harness_uri(agent.actor, replace(world.row, name=agent.actor, member=member))
    config = _legacy_config(world, folder, member, session, actor)
    argv = [world.row.command[0], "--session-id", session]
    env = {}
    if world.harness == "claude":
        argv += ["--strict-mcp-config", "--mcp-config", str(config)]
    else:
        argv += list(world.row.args)
        env["MOBE_PI_MEMBER_CONFIG"] = str(config)
    record = HcClient(world.endpoint).terminal_run(
        argv, labels={**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch},
        name=name or member_terminal_name(*identity), env=env,
    )
    world.known_launches.add(launch)
    return record, world.programs[-1], config


def _record(world, terminal):
    return HcClient(world.endpoint).terminal_get(terminal.address)


def _listed(world):
    return next(row for row in world.app.handle("agent.list", {})["agents"] if row["actor"] == "writer")


def _results(world):
    return {item["member"]: item["result"] for item in _listed(world).get("oldPrograms", ())}


def _live_member(world):
    rows = HcClient(world.endpoint).terminal_list(all=True)
    (record,) = [r for r in rows if r.state == "live" and r.labels.get("mobe.member") == world.member
                 and r.labels.get("mobe.agent") == world.agent.agent_id]
    return record


def _replacement(world, old):
    assert world.wait(world.running), world.measure("the replacement did not become ready")
    assert len(world.starts()) == 1, world.measure("expected one replacement")
    record = _live_member(world)
    assert record.address != old.address
    return record


def _assert_resumed(world, record):
    argv = record.argv
    if world.harness == "claude":
        assert "--resume" in argv and argv[argv.index("--resume") + 1] == world.session, argv
        assert "--session-id" not in argv, argv
    else:
        assert "--session-id" in argv and argv[argv.index("--session-id") + 1] == world.session, argv
        directory = world.conversation.parent
        assert "--session-dir" in argv and Path(argv[argv.index("--session-dir") + 1]) == directory, argv
        assert json.loads(world.conversation.read_text().splitlines()[0])["id"] == world.session
    assert _listed(world).get("restoreStatus") != "new-session"


def _request(world, text):
    sender = world.app.agents.require("asker").uri
    answer = world.app.handle("message.send", {"from": sender, "to": [world.address], "summary": text, "message": text})
    assert answer["ok"], answer
    (delivery,) = answer["deliveries"]
    assert delivery["accepted"], answer
    message = delivery["messageId"]
    assert world.wait(lambda: message in _pending(world)), world.measure("the request did not reach the member")
    return message


def _batch(world):
    result = world.app.handle("message.pending.batch", {"from": world.address, "sessionRef": world.session})
    assert result["ok"], result
    return [item["messageId"] for item in result["items"] if item.get("kind") != "notice"]


def _reply(world, message, text):
    result = world.app.handle("message.reply", {
        "from": world.address, "sessionRef": world.session, "messageId": message, "summary": text, "message": text,
    })
    assert result["ok"] and result["replied"] and result["acknowledged"], result


def _answers(world, message):
    sender = world.app.agents.require("asker").uri
    bodies = [json.loads(row.payload) for row in world.app._inbox.pending_messages(sender) if row.intent == "reply"]
    return [body["message"] for body in bodies if body.get("replyTo") == message]


def _pending(world):
    return [row.message_id for row in world.app._inbox.pending_messages(world.address)]


def _running_member(world):
    world.restart_daemon()
    assert world.wait(world.running), world.measure("setting up the pre-update member")
    return _live_member(world)


def _open_turn(folder):
    write_private_file_atomic(folder / "turns" / "state" / "open-turn", json.dumps({
        "reportId": uuid4().hex, "origin": "read", "started": True,
    }).encode(), exclusive=True)


def _upgrade(world, old, monkeypatch, *, open_turn=False):
    folder = _launch_folder(world, old)
    _legacy_config(world, folder, world.member, world.session, world.address)
    if world.harness == "claude":
        if open_turn:
            _open_turn(folder)
        else:
            assert not (folder / "turns" / "state" / "open-turn").exists()
    world.save_the_conversation()
    process = world.programs[-1]
    assert process.pid == old.pid and process.poll() is None
    alive_at_spawn = []
    spawn = Host._spawn_program

    def observe_spawn(host, params):
        alive_at_spawn.append(process.poll() is None)
        return spawn(host, params)

    monkeypatch.setattr(Host, "_spawn_program", observe_spawn)
    world.reopen()
    world.restart_daemon()

    assert process.poll() is not None, world.measure("the old program survived the restore")
    assert alive_at_spawn == [False], world.measure("expected one spawn after the old child exited",
                                                   alive_at_spawn=alive_at_spawn)
    replacement = _replacement(world, old)
    _assert_resumed(world, replacement)
    assert _results(world) == {world.member: "ended"}
    return replacement


def _notice(world, terminal):
    world.host.emit_status(terminal.address, {"state": "idle"})
    program = world.host.programs[terminal.address]
    assert world.wait(lambda: NOTICE in program.sent), world.measure("the pending request was never announced")


def _assert_running_member_survives_list_failure(world, replacement, monkeypatch):
    """Exercise the terminal fallback when the caller's status snapshot omits the member."""
    host = world.host
    process = world.programs[-1]
    binding = world.app._agent_liveness.binding
    original_binding = binding(world.address)
    assert original_binding is not None and world.published()
    assert process.pid == replacement.pid and process.poll() is None and world.running()
    assert world.stored() == "running" and len(world.starts()) == 1
    client = HcClient(world.endpoint)
    core_id = client.hello().core.id
    harnesses = world.app._harnesses
    status = harnesses.status
    caller = get_ident()
    member_id = f"{world.harness}:{world.member}"
    refused_lists = []

    def refuse_list(params):
        refused_lists.append(params)
        raise _FakeError("internal", "could not read the terminal list")

    liveness = world.app._agent_liveness
    live_binding = liveness.live_binding

    def status_for_start():
        rows = status()
        return [row for row in rows if row["id"] != member_id] if get_ident() == caller else rows

    def live_binding_for_start(actor):
        if get_ident() == caller and actor == world.address:
            return None
        return live_binding(actor)

    with monkeypatch.context() as fault:
        fault.setattr(host, "_terminal_list", refuse_list)
        with monkeypatch.context() as stale:
            stale.setattr(harnesses, "status", status_for_start)
            stale.setattr(liveness, "live_binding", live_binding_for_start)
            answer = world.start_by_hand()
        assert refused_lists and client.hello().core.id == core_id
        seen = world.measure("manual start while hc cannot list terminals", answer=answer,
                             replacement_alive=process.poll() is None, refused_lists=len(refused_lists),
                             binding_preserved=binding(world.address) == original_binding)
        assert not answer["ok"] and answer["code"] in {
            "TERMINAL_HOST_UNAVAILABLE", "TERMINAL_STILL_FINISHING",
        }, seen
        assert world.stored() == "running", seen
        assert binding(world.address) == original_binding, seen
        assert world.published() and world.running() and process.poll() is None, seen
        assert len(world.starts()) == 1, seen

    assert _live_member(world).labels["mobe.launch_id"] == replacement.labels["mobe.launch_id"]
    assert NOTICE not in host.programs[replacement.address].sent
    world.send("notify the same member after hc recovers")
    _notice(world, replacement)
    assert process.poll() is None and world.running() and len(world.starts()) == 1


def test_manual_start_preserves_the_replacement_when_hc_cannot_list_terminals(world, monkeypatch):
    old = _running_member(world)
    replacement = _upgrade(world, old, monkeypatch)
    _assert_running_member_survives_list_failure(world, replacement, monkeypatch)


@pytest.mark.parametrize(("harness", "open_turn"), [
    pytest.param("claude", True, id="claude-just-answered-open-turn"),
    pytest.param("claude", False, id="claude-idle-no-open-turn"),
    pytest.param("pi", False, id="pi-with-status-after-upgrade"),
])
def test_upgrade_resumes_and_reads_the_waiting_request_once(make_world, monkeypatch, harness, open_turn):
    world = make_world(harness)
    old = _running_member(world)
    answered = None
    if open_turn:
        answered = _request(world, "answered before the update")
        assert _batch(world) == [answered]
        _reply(world, answered, "original answer")
        assert world.wait(lambda: _answers(world, answered) == ["original answer"])
    waiting = _request(world, "unread before the update")
    assert not world.app._inbox.has_fetched(waiting) and _pending(world) == [waiting]

    replacement = _upgrade(world, old, monkeypatch, open_turn=open_turn)
    _notice(world, replacement)

    assert not world.app._inbox.has_fetched(waiting) and _pending(world) == [waiting]
    assert _batch(world) == [waiting] and world.app._inbox.has_fetched(waiting)
    _reply(world, waiting, "answer after the update")
    assert _pending(world) == [] and _batch(world) == []
    assert world.wait(lambda: _answers(world, waiting) == ["answer after the update"])
    assert not world.wait(lambda: len(_answers(world, waiting)) > 1, SETTLE_SECONDS)
    if answered is not None:
        assert _answers(world, answered) == ["original answer"]


def test_pi_with_no_old_status_is_replaced_and_notified_only_after_idle(make_world, monkeypatch):
    world = make_world("pi")
    old = _running_member(world)
    assert _record(world, old).status is None
    old_program = world.host.programs[old.address]
    waiting = _request(world, "unread while hc has no Pi status")
    assert not world.app._inbox.has_fetched(waiting) and _pending(world) == [waiting]

    replacement = _upgrade(world, old, monkeypatch)
    assert not old_program.typed
    assert _record(world, replacement).status is None
    program = world.host.programs[replacement.address]
    assert not world.wait(lambda: bool(program.typed), SETTLE_SECONDS), program.typed
    assert _record(world, replacement).status is None
    assert not world.app._inbox.has_fetched(waiting) and _pending(world) == [waiting]

    _notice(world, replacement)
    assert _batch(world) == [waiting]
    assert world.app._inbox.has_fetched(waiting) and _pending(world) == [waiting]


def test_fetched_unanswered_request_is_announced_again_and_gets_one_reply(world, monkeypatch):
    old = _running_member(world)
    message = _request(world, "read before the update")
    assert _batch(world) == [message]
    assert world.app._inbox.has_fetched(message) and _pending(world) == [message]
    assert _answers(world, message) == []
    world.host.emit_status(old.address, {"state": "working"})

    replacement = _upgrade(world, old, monkeypatch, open_turn=True)
    _notice(world, replacement)

    assert world.app._inbox.has_fetched(message) and _pending(world) == [message]
    assert _batch(world) == [message]
    _reply(world, message, "answer after the update")
    assert _pending(world) == [] and _batch(world) == []
    assert world.wait(lambda: _answers(world, message) == ["answer after the update"])
    assert not world.wait(lambda: len(_answers(world, message)) > 1, SETTLE_SECONDS)


def test_answered_request_from_an_open_turn_is_not_announced_or_answered_again(world, monkeypatch):
    old = _running_member(world)
    message = _request(world, "answered before the update")
    assert _batch(world) == [message] and world.app._inbox.has_fetched(message)
    _reply(world, message, "answer before the update")
    assert _pending(world) == []
    assert world.wait(lambda: _answers(world, message) == ["answer before the update"])
    world.host.emit_status(old.address, {"state": "working"})

    replacement = _upgrade(world, old, monkeypatch, open_turn=True)
    world.host.emit_status(replacement.address, {"state": "idle"})
    program = world.host.programs[replacement.address]

    assert _batch(world) == [] and _pending(world) == []
    assert not world.wait(lambda: NOTICE in program.sent, SETTLE_SECONDS), program.sent
    assert _answers(world, message) == ["answer before the update"]


@pytest.mark.parametrize("failure", ["refused", "unconfirmed"])
def test_unconfirmed_stop_preserves_pending_work_and_manual_retry_is_safe(world, failure):
    old = _running_member(world)
    process = world.programs[-1]
    _legacy_config(world, _launch_folder(world, old), world.member, world.session, world.address)
    world.save_the_conversation()
    message = _request(world, "keep this request")
    world.host.kills = failure
    world.reopen()
    world.restart_daemon()

    assert world.wait(lambda: (
        _results(world) == {world.member: "not-ended"} and not (world.status() or {}).get("starting")
    )), world.measure("the failed stop did not settle", old_alive=process.poll() is None)
    assert process.poll() is None and world.starts() == [] and not world.running(), world.measure(
        "old program could not be confirmed stopped", old_alive=process.poll() is None)
    assert not world.app._inbox.has_fetched(message) and _pending(world) == [message]
    refused = world.start_by_hand()
    assert not refused["ok"], refused
    assert refused["error"] == (
        "The program from before the update could not be confirmed as ended, so no new one was started. "
        "The messages are kept. Try again; if that does not help, restart the computer."
    ), refused
    assert process.poll() is None and world.starts() == [] and _pending(world) == [message]

    world.host.kills = "ends"
    assert world.start_by_hand()["ok"], world.measure("manual retry after hc recovered")
    _replacement(world, old)
    assert process.poll() is not None and _results(world) == {world.member: "ended"}
    assert not world.app._inbox.has_fetched(message) and _pending(world) == [message]


def test_a_stored_stopped_member_does_not_restart(world):
    old, process, _ = _old_terminal(world)
    HcClient(world.endpoint).terminal_kill(old.address)
    assert process.poll() is not None
    desired = world.app.desired_state
    desired.remove_harness(world.harness, world.row.name, world.member)
    desired.upsert_harness(replace(world.row, status="stopped"), require_absent=True)
    assert world.stored() == "stopped"
    world.restart_daemon()
    assert world.stored() == "stopped" and not world.running() and world.starts() == [], world.measure("stopped member")


def test_current_program_with_no_hc_status_is_adopted_without_a_stop(world):
    old = _running_member(world)
    process = world.programs[-1]
    folder = _launch_folder(world, old)
    assert old.status is None
    assert (folder / "session-ref").read_text() == world.session
    if world.harness == "claude":
        args = json.loads((folder / "mcp.json").read_bytes())["mcpServers"]["mobe"]["args"]
        assert "agent-channel" in args and "claude-channel" not in args
    else:
        assert not (folder / "carrier.json").exists()
    world.reopen()
    world.restart_daemon()

    assert world.wait(world.running), world.measure("current program was not adopted")
    live = _live_member(world)
    assert live.address == old.address and live.status is None and world.starts() == []
    assert process.poll() is None and _results(world) == {}


def test_manual_start_leaves_other_agent_member_and_unlabelled_terminal_alone(world):
    old, process, _ = _old_terminal(world)
    sibling_session = str(uuid4())
    world.app.desired_state.upsert_harness(world.with_model(replace(world.row, member="reviewer", session_ref=sibling_session)))
    _, other_member, _ = _old_terminal(world, member="reviewer", session=sibling_session)
    other_session = str(uuid4())
    world.app.desired_state.upsert_harness(world.with_model(replace(world.row, name="asker", member="asker", session_ref=other_session)))
    other, other_agent, config = _old_terminal(
        world, agent=world.app.agents.require("asker"), member="asker", session=other_session,
    )
    env = {"MOBE_PI_MEMBER_CONFIG": str(config)} if world.harness == "pi" else {}
    HcClient(world.endpoint).terminal_run(other.argv, labels={}, env=env)
    unlabelled = world.programs[-1]
    world.app._start_runtime()
    assert world.start_by_hand()["ok"], world.measure("manual start of the editor")

    assert all(p.poll() is None for p in (other_member, other_agent, unlabelled))
    assert process.poll() is not None, world.measure("manual start left the old editor running")
    _replacement(world, old)


@pytest.mark.parametrize("config_kind", ["missing-config", "unreadable", "invalid-json", "unrelated-config"])
def test_unrecognizable_claude_is_adopted_and_explained(make_world, config_kind):
    if config_kind == "unreadable" and (os.name != "posix" or os.geteuid() == 0):
        pytest.skip("requires a non-root POSIX user who cannot read mode 000")
    world = make_world("claude")
    old, process, config = _old_terminal(world)
    mode = None
    try:
        if config_kind == "missing-config":
            config.unlink()
        elif config_kind == "unreadable":
            mode = stat.S_IMODE(config.stat().st_mode)
            config.chmod(0o000)
            with pytest.raises(PermissionError):
                config.read_bytes()
        elif config_kind == "invalid-json":
            config.write_bytes(b"{")
        elif config_kind == "unrelated-config":
            config.write_bytes(b'{"mcpServers":{"other":{"type":"stdio","command":"other","args":[]}}}')
        world.restart_daemon()

        assert process.poll() is None and world.starts() == [], world.measure("unrecognized process must survive")
        assert _results(world) == {world.member: "unknown"}, world.measure("unrecognized program result")
        assert world.wait(world.running), world.measure("unrecognized program was not adopted")
        assert _live_member(world).address == old.address
    finally:
        if mode is not None:
            config.chmod(mode)


def test_pi_with_no_launch_folder_stays_alive_and_is_unknown(make_world):
    world = make_world("pi")
    _, process, config = _old_terminal(world)
    config.parent.rename(world.home / "missing-launch")
    world.restart_daemon()

    assert process.poll() is None and world.starts() == [], world.measure("unrecognized Pi must survive")
    assert _results(world) == {world.member: "unknown"}, world.measure("unrecognized Pi result")


def _make_unrecognizable(world, config):
    if world.harness == "pi":
        config.parent.rename(world.home / "missing-launch")
    else:
        config.write_bytes(b"{")


def test_an_unrecognizable_member_does_not_block_a_known_legacy_member(world, monkeypatch):
    unknown, unknown_process, config = _old_terminal(world)
    _make_unrecognizable(world, config)
    reader, reader_session = "reader", str(uuid4())
    world.app.desired_state.upsert_harness(world.with_model(replace(world.row, member=reader, session_ref=reader_session)))
    old_reader, reader_process, reader_config = _old_terminal(world, member=reader, session=reader_session)
    if world.harness == "pi":
        reader_config.write_bytes(b"")

    launch_ids = {row.address: row.labels["mobe.launch_id"] for row in (unknown, old_reader)}
    kill_calls = []
    terminal_kill = HcClient.terminal_kill

    def record_kill(client, address):
        if client.socket_path != world.endpoint:
            return terminal_kill(client, address)
        call = {
            "address": address,
            "launch_id": launch_ids.get(address),
            "caller": [f"{'/'.join(Path(frame.filename).parts[-3:])}:{frame.lineno}:{frame.name}"
                       for frame in extract_stack(limit=6)[:-1]],
        }
        kill_calls.append(call)
        record = terminal_kill(client, address)
        call.update(launch_id=record.labels.get("mobe.launch_id"), state=record.state)
        return record

    monkeypatch.setattr(HcClient, "terminal_kill", record_kill)
    world.restart_daemon()

    seen = world.measure(
        "two members after restart", reader_alive=reader_process.poll() is None,
        unknown_address=unknown.address, unknown_launch_id=launch_ids[unknown.address],
        unknown_returncode=unknown_process.poll(), kill_calls=list(kill_calls),
    )
    assert reader_process.poll() is not None, seen
    assert f"{world.harness}:reader" in world.running_rows(), seen
    assert unknown_process.poll() is None and world.starts() == [], seen
    if world.harness == "claude":
        assert world.running() and _live_member(world).address == unknown.address, seen
    assert _results(world) == {"editor": "unknown", "reader": "ended"}, seen


@pytest.mark.parametrize("unknown_first", [True, False], ids=["unknown-first", "old-first"])
def test_unknown_record_does_not_hide_an_old_program_of_the_same_member(world, unknown_first):
    first = _old_terminal(world)
    second = _old_terminal(world, name="second-live-record")
    first_record, second_record = first[0], second[0]
    host = world.host
    with host._lock:
        host._require_terminal(second_record.address).name = first_record.name

    records = HcClient(world.endpoint).terminal_list(all=True)
    assert [row.address for row in records] == [first_record.address, second_record.address]
    assert all(row.name == first_record.name and row.state == "live" for row in records)
    assert first_record.labels["mobe.launch_id"] != second_record.labels["mobe.launch_id"]
    (_, unknown_process, config), (_, old_process, _) = (first, second) if unknown_first else (second, first)
    _make_unrecognizable(world, config)
    assert unknown_process.poll() is None and old_process.poll() is None

    world.restart_daemon()

    seen = world.measure("two records for one member", unknown_first=unknown_first)
    assert old_process.poll() is not None, seen
    assert unknown_process.poll() is None and world.starts() == [], seen
    assert _results(world) == {world.member: "unknown"}, seen


def test_claude_with_both_channel_markers_is_adopted_as_current(make_world):
    world = make_world("claude")
    current = _running_member(world)
    process = world.programs[-1]
    config = _launch_folder(world, current) / "mcp.json"
    payload = json.loads(config.read_bytes())
    servers = payload["mcpServers"]
    assert "agent-channel" in servers["mobe"]["args"]
    servers["legacy"] = {**servers["mobe"], "args": ["-m", "mobe.core.edge.api.mcp.entry", "claude-channel"]}
    config.write_text(json.dumps(payload), encoding="utf-8")
    world.reopen()
    world.restart_daemon()

    assert process.poll() is None, world.measure("current Claude was stopped")
    assert world.wait(world.running), world.measure("current Claude was not adopted")
    assert _live_member(world).address == current.address and world.starts() == []
    assert "oldPrograms" not in _listed(world)


@pytest.mark.parametrize("recovers", [False, True], ids=["list-stays-unreadable", "list-recovers"])
def test_restore_after_the_first_terminal_list_fails(world, monkeypatch, recovers):
    current = _running_member(world)
    process = world.programs[-1]
    world.reopen()
    host = world.host
    terminal_list = host._terminal_list
    failures = []

    def list_terminals(params):
        if not failures or not recovers:
            failures.append(True)
            raise _FakeError("internal", "could not read the terminal list")
        return terminal_list(params)

    monkeypatch.setattr(host, "_terminal_list", list_terminals)
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", 12.0)
    world.restart_daemon()

    assert failures, "the fake hc never refused a terminal list request"
    assert process.poll() is None and world.starts() == []
    if recovers:
        assert world.wait(world.running), world.measure("current program was not adopted after the list recovered")
        assert _live_member(world).address == current.address
        assert "startupFailure" not in _listed(world)
    else:
        assert len(failures) > 1, "restore did not read the terminal list again"
        assert not world.running(), world.measure("the list never recovered")
        row = _listed(world)
        assert "terminal host" in row.get("startupFailure", {}).get("message", ""), row
    assert "oldPrograms" not in _listed(world)


def test_orphan_reconcile_preserves_only_exact_unknown_terminal_generation():
    base = member_terminal_labels("agent-1", "editor", "tui", "digest")
    terminals = [
        {"address": "term-exact", "state": "live", "labels": {**base, "mobe.launch_id": "launch-exact"}},
        {"address": "term-other-launch", "state": "live", "labels": {**base, "mobe.launch_id": "launch-other"}},
        {"address": "term-other-addr", "state": "live", "labels": {**base, "mobe.launch_id": "launch-exact"}},
        {"address": "term-reader", "state": "live", "labels": {
            **member_terminal_labels("agent-1", "reader", "tui", "digest"), "mobe.launch_id": "launch-reader",
        }},
    ]
    preserved = (("agent-1", "editor", "core-1", "term-exact", "launch-exact"),)

    same_core = reconcile_orphan_terminals(
        terminals,
        (("agent-1", "reader"),),
        preserved_terminals=preserved,
        core_id="core-1",
    )
    other_core = reconcile_orphan_terminals(
        terminals,
        (("agent-1", "reader"),),
        preserved_terminals=preserved,
        core_id="core-2",
    )

    assert same_core == ("term-other-launch", "term-other-addr")
    assert other_core == ("term-exact", "term-other-launch", "term-other-addr")


def test_end_old_member_recheck_keeps_exact_unknown_protection_during_folder_check(tmp_path, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from mobe.core.app.terminals import members, old_codex
    from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence

    app = SimpleNamespace(state_dir=tmp_path, stop_event=Event())
    results = app.__dict__.setdefault("_old_codex", {})
    editor_live = ObservedTerminal(
        key=MemberTerminalKey("agent-1", "editor", "tui"),
        ref="term-exact",
        evidence=TerminalEvidence.LIVE,
        core_id="core-1",
        launch_id="launch-exact",
    )
    other_live = ObservedTerminal(
        key=MemberTerminalKey("agent-1", "other", "tui"),
        ref="term-other",
        evidence=TerminalEvidence.LIVE,
        core_id="core-1",
        launch_id="launch-other-member",
    )
    snapshots = {
        ("agent-1", "editor"): (editor_live,),
        ("agent-1", "other"): (other_live,),
    }
    host = SimpleNamespace(member_snapshot=lambda key: snapshots[(key.agent_id, key.member)])

    assert old_codex._end_old_member(app, host, ("agent-1", "editor"), "pi", results) is True
    assert old_codex._end_old_member(app, host, ("agent-1", "other"), "pi", results) is True
    editor_pin = ("agent-1", "editor", "core-1", "term-exact", "launch-exact")
    other_pin = ("agent-1", "other", "core-1", "term-other", "launch-other-member")
    assert set(members._preserved_unknown_terminals(app)) == {editor_pin, other_pin}

    editor_labels = member_terminal_labels("agent-1", "editor", "tui", "digest")
    other_labels = member_terminal_labels("agent-1", "other", "tui", "digest")
    terminals = [
        {"address": "term-exact", "state": "live", "labels": {**editor_labels, "mobe.launch_id": "launch-exact"}},
        {"address": "term-other-gen", "state": "live", "labels": {**editor_labels, "mobe.launch_id": "launch-stale"}},
        {"address": "term-other", "state": "live", "labels": {**other_labels, "mobe.launch_id": "launch-other-member"}},
    ]
    mid_sweeps = []
    real_exists = Path.exists

    def sweep_during_folder_check(path):
        if path == tmp_path / "pi-member-launch-exact" / "carrier.json":
            mid_sweeps.append(reconcile_orphan_terminals(
                terminals,
                (),
                preserved_terminals=members._preserved_unknown_terminals(app),
                core_id="core-1",
            ))
        return real_exists(path)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "exists", sweep_during_folder_check)
        assert old_codex._end_old_member(app, host, ("agent-1", "editor"), "pi", results) is True

    assert mid_sweeps == [("term-other-gen",)]
    assert results[("agent-1", "editor")] == "unknown"
    assert set(members._preserved_unknown_terminals(app)) == {editor_pin, other_pin}

    snapshots[("agent-1", "editor")] = ()
    assert old_codex._end_old_member(app, host, ("agent-1", "editor"), "pi", results) is True
    assert set(members._preserved_unknown_terminals(app)) == {other_pin}
