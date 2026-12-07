"""message.send resourcePaths go through path_authz for every caller kind.

The gap this closes: any socket caller could name any file the daemon can
read (``~/.mobe/secrets`` included) and have it uploaded to the owner's chat.
"""

from __future__ import annotations
from tests.support.runtime._owned_applications import owned_applications as owned_applications

import os
from pathlib import Path

import pytest

from mobe.core.edge.adapters.platform.lark import LarkSdkGateway
from mobe.core.app.application import DaemonApplication, DaemonRequestError
from mobe.core.app.daemon_wiring import daemon_dependencies as _deep_module_daemon_dependencies
from mobe.core.domain.messaging.inbox import LocalFirstDeliveryTransport, MemoryDeliveryTransport
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.daemon.routing.test_route_outbound import FakeChatGateway, FakeInbox, _home
from tests.support.golden.app import OWNER_UID
from tests.support.identity.cell_push import edit_gateway, install_cell, push_cell

OWNER_TARGET = BOUND_TARGET
ACTOR_NAME = "worker"
ACTOR = f"agent:alice:sender-mac:{ACTOR_NAME}"
SESSION = "session-worker"
APP_NAME = "kanban"
APP_SESSION = "session-kanban"
OTHER_APP_NAME = "calendar"
OTHER_APP_SESSION = "session-calendar"
IMPOSTOR_NAME = "not-kanban"
IMPOSTOR_SESSION = "session-not-kanban"


@pytest.fixture
def gated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = Path(os.path.realpath(tmp_path))
    monkeypatch.delenv("MOBE_SENDER_AUTH_MODE", raising=False)  # observe
    home = _home(root)
    repo = root / "repo"
    repo.mkdir()
    outside = root / "outside"
    outside.mkdir()
    gateway = FakeChatGateway()
    state = home / "state"
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id="sender-mac",
        mobe_home=home,
        owner="alice",
        user_id=OWNER_UID,
        **_deep_module_daemon_dependencies(),
    )
    pin_owner(app, monkeypatch, "alice")
    app._local_delivery = LocalFirstDeliveryTransport(MemoryDeliveryTransport())
    app._inbox = FakeInbox()
    app._harnesses = object()  # type: ignore[assignment]
    app._presence = object()  # type: ignore[assignment]
    monkeypatch.setattr(
        LarkSdkGateway, "from_credentials", lambda app_id, secret, **_: gateway
    )
    edit_gateway(app, defaultRoute="py-test")
    app.handle("agent.create", {"name": ACTOR_NAME})
    app.handle(
        "session.register",
        {
            "actor": ACTOR_NAME,
            "sessionRef": SESSION,
            "cwd": str(repo),
            "command": ["test-carrier"],
            "source": "claude-channel",
            "runtime": "claude_interactive",
        },
    )
    app_homes: dict[str, Path] = {}
    for name, session_ref, app_dir in (
        (APP_NAME, APP_SESSION, APP_NAME),
        (OTHER_APP_NAME, OTHER_APP_SESSION, OTHER_APP_NAME),
        (IMPOSTOR_NAME, IMPOSTOR_SESSION, APP_NAME),
    ):
        agent_home = home / "apps" / app_dir / "agent-home"
        reports = home / "apps" / app_dir / "reports"
        agent_home.mkdir(parents=True, exist_ok=True)
        reports.mkdir(parents=True, exist_ok=True)
        app.handle("agent.create", {"name": name})
        app.handle(
            "session.register",
            {
                "actor": name,
                "sessionRef": session_ref,
                "cwd": str(agent_home),
                "command": ["test-app-carrier"],
                "source": "claude-channel",
                "runtime": "claude_interactive",
            },
        )
        app_homes[name] = agent_home
    live_runtime = app._cell_runtime
    for name in (ACTOR_NAME, *app_homes):
        agent = app.agents.require(name)
        install_cell(app, push_cell(agent, {
            agent.uri: ("harness", None), "im": ("adapter", "alicesmith-mobe-e2e"),
        }))
    workspace = home / "agents" / ACTOR_NAME / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    yield {
        "app": app,
        "gateway": gateway,
        "live_runtime": live_runtime,
        "home": home,
        "repo": repo,
        "outside": outside,
        "workspace": workspace,
        "app_homes": app_homes,
        "app_reports": home / "apps" / APP_NAME / "reports",
        "other_app_reports": home / "apps" / OTHER_APP_NAME / "reports",
    }
    app._cell_runtime = live_runtime


def _ipc_send(app: DaemonApplication, sender: dict[str, str], path: Path):
    return app.handle(
        "message.send",
        {
            **sender,
            "to": [OWNER_TARGET],
            "summary": "see attachment",
            "message": "see attachment",
            "idempotencyKey": f"op-{path.name}",
            "resourcePaths": [{"path": str(path), "kind": "file"}],
        },
        _trusted_message_origin="ipc",
    )


_SESSION = {"from": ACTOR_NAME, "sessionRef": SESSION}
_APP_SESSION = {"from": APP_NAME, "sessionRef": APP_SESSION}
_OTHER_APP_SESSION = {"from": OTHER_APP_NAME, "sessionRef": OTHER_APP_SESSION}
_IMPOSTOR_SESSION = {"from": IMPOSTOR_NAME, "sessionRef": IMPOSTOR_SESSION}
_OPERATOR = {"from": OWNER_TARGET}


def _refused(gated, sender: dict[str, str], path: Path) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as failure:
        _ipc_send(gated["app"], sender, path)
    assert failure.value.code == "ATTACHMENT_PATH_REFUSED"
    assert gated["gateway"].calls == []
    assert gated["gateway"].file_calls == []
    return failure.value


def test_session_attaches_from_its_cwd_and_workspace(gated) -> None:
    (gated["repo"] / "diff.patch").write_text("cwd bytes")
    (gated["workspace"] / "report.txt").write_text("workspace bytes")

    _ipc_send(gated["app"], _SESSION, gated["repo"] / "diff.patch")
    _ipc_send(gated["app"], _SESSION, gated["workspace"] / "report.txt")

    sent = [(name, data) for _chat, name, data, _type, _key in gated["gateway"].file_calls]
    assert sent == [("diff.patch", b"cwd bytes"), ("report.txt", b"workspace bytes")]


def test_session_cannot_attach_outside_its_roots(gated) -> None:
    (gated["outside"] / "private.txt").write_text("not yours")

    error = _refused(gated, _SESSION, gated["outside"] / "private.txt")
    assert error.data["reason"] == "outside-allowed-roots"


def test_session_symlink_to_mobe_secrets_is_refused_without_the_path(gated) -> None:
    link = gated["repo"] / "creds.txt"
    link.symlink_to(gated["home"] / "secrets" / "lark-alicesmith-mobe-e2e.json")

    error = _refused(gated, _SESSION, link)
    assert error.data["reason"] == "mobe-home"
    assert "path" not in error.data
    assert "secrets" not in str(error)


def test_unauthenticated_claim_may_attach_nothing(gated) -> None:
    # Observe mode lets an unauthenticated agent claim send text; it must not
    # let that claim make the daemon read files.
    (gated["repo"] / "diff.patch").write_text("cwd bytes")

    error = _refused(gated, {"from": ACTOR_NAME}, gated["repo"] / "diff.patch")
    assert error.data["reason"] == "caller-not-authenticated"


def _select_receiving_device(gated, *, interrupt_install=False):
    from mobe.core.app.user_key.ipc import signer_for
    from mobe.core.domain.cells.kinds.user.device import DeviceRecord, write_device_record
    from mobe.core.domain.cells.kinds.user.interface import DeviceEvent, DeviceRegistry, ReceivingDevice
    from mobe.core.domain.cells.model import CellBinding
    from mobe.core.domain.cells.ports import CellSpec
    from mobe.identity import IdentityCredential, identity_credential_path, write_identity_credential

    app = gated["app"]
    runtime = app._cell_runtime = gated["live_runtime"]
    assert runtime.identity.home_bound and runtime.identity.authority == OWNER_TARGET
    write_identity_credential(IdentityCredential(1, app.user_issuer, "fixture-only", "2026-01-01T00:00:00Z", 1),
                              identity_credential_path(mobe_home=app.mobe_home))
    device_uid = "11111111111141118111111111111111"
    device = "d." + device_uid
    write_device_record(app.mobe_home, DeviceRecord(
        app.node_id, app.owner, "nodekey:testserver", "nodekey:testclient", device_uid=device_uid, name="fixture",
    ))
    store = signer_for(app).store
    store.ensure()
    key = store.load_for_signing()
    event = DeviceEvent.sign(runtime.identity, device, 1, "active", key.key_id, key.public_key, key.private_key)
    registry = DeviceRegistry(runtime.identity, [event])
    cell = runtime.ensure(CellSpec(kind="user", binding=CellBinding.subject("u." + app.user_id),
                                   members=registry.members(), params={"user.issuer": app.user_issuer}))
    assert cell.has_member(device)
    service = app._user_device_delivery(lambda: registry)
    policy = ReceivingDevice(device, 1, "alicesmith-mobe-e2e", "py-test")
    vote = service.approve_initial(policy, expect_revision=cell.revision)
    if interrupt_install:
        def interrupt(*args, **kwargs):
            raise OSError("journal did not commit")

        with pytest.MonkeyPatch.context() as fault:
            fault.setattr(service.journal, "install", interrupt)
            with pytest.raises(OSError, match="journal did not commit"):
                service.select_initial(policy, {device: vote}, expect_revision=cell.revision)
        service = app._user_device_delivery(lambda: registry)
        assert service.local_copy_permit(OWNER_TARGET) is None
    committed = service.select_initial(policy, {device: vote}, expect_revision=cell.revision)
    assert ReceivingDevice.from_cell(runtime.lookup(committed.cell_id)) == policy
    edit_gateway(app, defaultRoute="allen-dm")
    return service, registry, policy


def test_replaying_signed_selection_finishes_interrupted_install_without_new_revision(gated):
    service, _, policy = _select_receiving_device(gated, interrupt_install=True)
    assert service.local_copy_permit(OWNER_TARGET).selection == policy


def test_default_adapter_route_alone_does_not_select_a_receiving_device(gated):
    path = gated["outside"] / "not-selected.txt"
    path.write_text("no external copy")
    [delivery] = _ipc_send(gated["app"], _OPERATOR, path)["deliveries"]
    assert delivery["accepted"] and not delivery["pushed"]
    assert not gated["gateway"].calls and not gated["gateway"].file_calls


@pytest.mark.parametrize("sender", [_OPERATOR, {**_OPERATOR, "onBehalfOf": ACTOR_NAME}], ids=["own-route", "sender-cell"])
def test_operator_attaches_anywhere_but_the_mobe_home(gated, sender) -> None:
    if sender == _OPERATOR:
        _select_receiving_device(gated)
    path = gated["outside"] / "notes.txt"
    path.write_text("operator bytes")

    first = _ipc_send(gated["app"], sender, path)
    replay = _ipc_send(gated["app"], sender, path)
    assert replay["deliveries"] == first["deliveries"]
    assert first["deliveries"][0]["accepted"] and first["deliveries"][0]["pushed"]
    assert first["deliveries"][0]["via"] == ("selected-device" if sender == _OPERATOR else "cell")
    assert [row[:3] for row in gated["gateway"].file_calls] == [("oc_group_chat", "notes.txt", b"operator bytes")]
    assert [row[0] for row in gated["gateway"].calls] == ["oc_group_chat"]

    gated["gateway"].calls.clear()
    gated["gateway"].file_calls.clear()
    error = _refused(
        gated, sender, gated["home"] / "secrets" / "lark-alicesmith-mobe-e2e.json"
    )
    assert error.data["reason"] == "mobe-home"


def test_selected_operator_route_is_not_a_fallback_for_an_unbound_agent(gated):
    app = gated["app"]
    _select_receiving_device(gated)
    app.handle("agent.create", {"name": "no-adapter"})
    path = gated["outside"] / "no-agent-route.txt"
    path.write_text("operator acting for an agent")
    [delivery] = _ipc_send(app, {**_OPERATOR, "onBehalfOf": "no-adapter"}, path)["deliveries"]
    assert delivery["accepted"] and not delivery["pushed"]
    assert not gated["gateway"].calls and not gated["gateway"].file_calls


def test_selected_copy_fences_concurrent_submissions(gated, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    app, gateway = gated["app"], gated["gateway"]
    _select_receiving_device(gated)
    entered, resume = Event(), Event()
    path = gated["outside"] / "one.txt"
    path.write_bytes(b"one upload")
    post = gateway.send_chat

    def block(*args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return post(*args, **kwargs)

    monkeypatch.setattr(gateway, "send_chat", block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_ipc_send, app, _OPERATOR, path)
        try:
            assert entered.wait(5)
            [overlap] = _ipc_send(app, _OPERATOR, path)["deliveries"]
            assert overlap["accepted"] and overlap["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
        finally:
            resume.set()
        [settled] = first.result(timeout=5)["deliveries"]
    assert settled["pushed"] and settled["messageId"] == overlap["messageId"]
    assert _ipc_send(app, _OPERATOR, path)["deliveries"] == [settled]
    assert len(gateway.calls) == len(gateway.file_calls) == 1


def test_selected_copy_reopens_original_receiver_receipt_after_sender_settlement_interrupt(gated, monkeypatch):
    app = gated["app"]
    service, registry, _ = _select_receiving_device(gated)
    path = gated["outside"] / "replay.txt"
    path.write_text("one local copy")
    with monkeypatch.context() as fault:
        def lost(*args):
            raise OSError("sender receipt not committed")

        fault.setattr(app._user_push_attempts, "settle", lost)
        [first] = _ipc_send(app, _OPERATOR, path)["deliveries"]
    assert first["accepted"] and first["pushCode"] == "SUBMIT_OUTCOME_UNKNOWN"
    assert app._user_device_delivery(lambda: registry) is not service
    del app._user_push_attempts
    [replay] = _ipc_send(app, _OPERATOR, path)["deliveries"]
    assert replay["messageId"] == first["messageId"] and replay["pushed"]
    assert replay["resourceDeliveries"][0]["kind"] == "file"
    assert len(gated["gateway"].file_calls) == len(gated["gateway"].calls) == 1


def _retarget_selected_route(app):
    from tests.daemon.routing.test_route_outbound import ROUTES

    edit_gateway(app, routes=[{**r, "nativeId": "oc_reconfigured"} if r["name"] == "py-test" else r for r in ROUTES])


def test_an_already_reserved_operator_copy_cannot_move_to_a_different_chat(gated, monkeypatch):
    app, gateway = gated["app"], gated["gateway"]
    _select_receiving_device(gated)
    reserve = app._user_push_attempts.reserve

    def retarget_after_reservation(*args):
        result = reserve(*args)
        _retarget_selected_route(app)
        return result

    path = gated["outside"] / "reserved.txt"
    path.write_text("fixed recipient")
    with monkeypatch.context() as fault:
        fault.setattr(app._user_push_attempts, "reserve", retarget_after_reservation)
        [first] = _ipc_send(app, _OPERATOR, path)["deliveries"]
    assert first["accepted"] and not first["pushed"] and first["pushCode"] == "TARGET_UNRESOLVED"
    assert _ipc_send(app, _OPERATOR, path)["deliveries"] == [first]
    assert not gateway.calls and not gateway.file_calls


@pytest.mark.parametrize("interrupt", ["login", "generation", "roster", "fence", "retarget"])
def test_selected_copy_preserves_text_receipt_if_admission_changes_before_file(gated, monkeypatch, interrupt):
    from mobe.core.domain.cells.kinds.user.interface import DeviceRegistry
    from mobe.core.runtime.ports.interface import HandoffError
    from mobe.identity import IdentityCredential, identity_credential_path, write_identity_credential

    app, gateway = gated["app"], gated["gateway"]
    service, registry, policy = _select_receiving_device(gated)
    send_text = gateway.send_chat

    def after_text(*args, **kwargs):
        native = send_text(*args, **kwargs)
        if interrupt == "login":
            identity_credential_path(mobe_home=app.mobe_home).unlink()
        elif interrupt == "generation":
            write_identity_credential(IdentityCredential(1, app.user_issuer, "fixture-only", "2026-01-02T00:00:00Z", 2),
                                      identity_credential_path(mobe_home=app.mobe_home))
        elif interrupt == "retarget":
            _retarget_selected_route(app)
        elif interrupt == "roster":
            app._user_device_delivery(lambda: DeviceRegistry(registry.identity, ()))
        else:
            with pytest.raises(HandoffError, match="waiting for original operation receipts"):
                service.journal.release(policy.document(), {**policy.document(), "epoch": 2})
        return native

    monkeypatch.setattr(gateway, "send_chat", after_text)
    path = gated["outside"] / "not-posted.txt"
    path.write_text("not a confirmed upload")
    [delivery] = _ipc_send(app, _OPERATOR, path)["deliveries"]
    assert delivery["accepted"] and delivery["pushed"] and delivery["pushCode"] == "TARGET_UNRESOLVED"
    assert "resourceDeliveries" not in delivery
    assert len(gateway.calls) == 1 and not gateway.file_calls


def _assert_home_refusal_without_path(
    gated, sender: dict[str, str], path: Path
) -> None:
    error = _refused(gated, sender, path)
    assert error.data["reason"] == "mobe-home"
    assert "path" not in error.data
    assert str(path) not in str(error)


def test_app_actor_attaches_from_its_reports_directory(gated) -> None:
    report = gated["app_reports"] / "daily.html"
    report.write_text("<h1>daily</h1>")

    _ipc_send(gated["app"], _APP_SESSION, report)

    assert gated["gateway"].file_calls[0][1:3] == (
        "daily.html",
        b"<h1>daily</h1>",
    )


@pytest.mark.parametrize("sender", [_OTHER_APP_SESSION, _SESSION, _IMPOSTOR_SESSION])
def test_other_actor_cannot_attach_an_apps_report(gated, sender) -> None:
    report = gated["app_reports"] / "daily.html"
    report.write_text("private report")

    _assert_home_refusal_without_path(gated, sender, report)


@pytest.mark.parametrize("target_kind", ["secrets", "other-app"])
def test_app_reports_symlink_escape_is_refused_without_the_path(
    gated, target_kind: str
) -> None:
    if target_kind == "secrets":
        target = gated["home"] / "secrets" / "lark-alicesmith-mobe-e2e.json"
    else:
        target = gated["other_app_reports"] / "private.html"
        target.write_text("other app")
    link = gated["app_reports"] / "daily.html"
    link.symlink_to(target)

    _assert_home_refusal_without_path(gated, _APP_SESSION, link)


@pytest.mark.parametrize("sibling", ["agent-home", "other"])
def test_app_actor_cannot_attach_an_app_sibling(gated, sibling: str) -> None:
    path = gated["home"] / "apps" / APP_NAME / sibling / "private.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not a report")

    _assert_home_refusal_without_path(gated, _APP_SESSION, path)


def test_app_actor_cannot_attach_another_apps_report(gated) -> None:
    report = gated["other_app_reports"] / "private.html"
    report.write_text("other app")

    _assert_home_refusal_without_path(gated, _APP_SESSION, report)


def test_case_variant_reports_path_with_different_identity_is_refused(gated) -> None:
    variant = gated["home"] / "apps" / APP_NAME.upper() / "reports"
    variant.mkdir(parents=True, exist_ok=True)
    if os.path.samestat(os.stat(variant), os.stat(gated["app_reports"])):
        pytest.skip("case variant is the same directory on this filesystem")
    report = variant / "daily.html"
    report.write_text("different directory")

    _assert_home_refusal_without_path(gated, _APP_SESSION, report)


def test_managed_worker_cwd_comes_from_its_harness_spec(
    gated, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A PAC worker has no interactive session record; its root is the cwd
    # its launch spec registered.
    from dataclasses import replace

    from mobe.kernel import HarnessLaunchSpec

    app = gated["app"]
    spec = HarnessLaunchSpec(
        harness="codex", name="wf-node", headless=True, cwd=str(gated["repo"])
    )
    with_worker = replace(app.desired_state.load(), harnesses=(spec,))
    monkeypatch.setattr(app.desired_state, "load", lambda: with_worker)
    worker = app._canonical_harness_uri(spec.name, spec)

    assert app._registered_session_cwd(worker) == str(gated["repo"])
    assert app._registered_session_cwd("agent:alice:sender-mac:nobody") is None


def test_app_reports_require_the_exact_home_layout_cwd(tmp_path: Path) -> None:
    """An actor named like the app gains no reports root from a cwd that only
    LOOKS like the layout (elsewhere on disk) or reaches it through a symlink
    from outside; only ``<home>/apps/<app>/agent-home`` itself proves it."""

    from mobe.core.edge.api.path_authz import session_attachment_policy

    home = (tmp_path / "home").resolve()
    real_cwd = home / "apps" / "kanban" / "agent-home"
    real_cwd.mkdir(parents=True)
    missing = session_attachment_policy(
        home, actor_name="kanban", workspace=None, cwd=real_cwd
    )
    assert missing.own_app_reports is None  # no real reports dir, no root
    (home / "apps" / "kanban" / "reports").mkdir()
    lookalike = (tmp_path / "elsewhere" / "apps" / "kanban" / "agent-home").resolve()
    lookalike.mkdir(parents=True)

    exact = session_attachment_policy(
        home, actor_name="kanban", workspace=None, cwd=real_cwd
    )
    assert exact.own_app_reports == home / "apps" / "kanban" / "reports"

    elsewhere = session_attachment_policy(
        home, actor_name="kanban", workspace=None, cwd=lookalike
    )
    assert elsewhere.own_app_reports is None


@pytest.mark.parametrize("target_kind", ["secrets", "other-agent-workspace", "app-dir"])
def test_reports_root_replaced_by_a_symlink_is_not_an_attachment_root(
    gated, target_kind: str
) -> None:
    """The reports ROOT must be the real ``<home>/apps/<app>/reports``
    directory.  Replaced by a symlink (to ``secrets/``, another agent's
    workspace, or the app dir itself), it is dropped, as ``_own_workspace``
    drops a symlinked workspace; containment must not follow the link."""

    import shutil

    home = gated["home"]
    reports = gated["app_reports"]
    if target_kind == "secrets":
        target_dir = home / "secrets"
        target_file = target_dir / "lark-alicesmith-mobe-e2e.json"
    elif target_kind == "other-agent-workspace":
        target_dir = home / "agents" / "victim" / "workspace"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / "private.txt"
        target_file.write_text("victim data")
    else:
        target_dir = reports.parent
        target_file = target_dir / "agent-home" / "CLAUDE.md"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("app identity")
    assert target_file.exists()
    shutil.rmtree(reports)
    reports.symlink_to(target_dir, target_is_directory=True)

    path = reports / target_file.relative_to(target_dir)
    error = _refused(gated, _APP_SESSION, path)
    assert error.data["reason"] in {"mobe-home", "other-agent-home"}
    assert "path" not in error.data
    assert str(path) not in str(error)


@pytest.mark.parametrize("root_kind", ["reports", "workspace"])
def test_root_swapped_for_a_symlink_after_the_policy_is_built_is_not_followed(
    tmp_path: Path, root_kind: str
) -> None:
    """Race: the root passes validation when the policy is built and is then
    replaced by a symlink to ``secrets/``.  Containment must judge the root
    itself (lstat), never follow it, so the secret stays refused."""

    import shutil

    from mobe.core.edge.api.path_authz import (
        PathRefused,
        read_authorized_file,
        session_attachment_policy,
    )

    home = (tmp_path / "home").resolve()
    secrets = home / "secrets"
    secrets.mkdir(parents=True)
    (secrets / "lark.json").write_text("node-secret")
    cwd = home / "apps" / "kanban" / "agent-home"
    cwd.mkdir(parents=True)
    reports = home / "apps" / "kanban" / "reports"
    reports.mkdir()
    workspace = home / "agents" / "kanban" / "workspace"
    workspace.mkdir(parents=True)

    policy = session_attachment_policy(
        home, actor_name="kanban", workspace=workspace, cwd=cwd
    )
    root = reports if root_kind == "reports" else workspace
    assert root in (policy.own_app_reports, policy.own_workspace)

    shutil.rmtree(root)
    root.symlink_to(secrets, target_is_directory=True)

    with pytest.raises(PathRefused):
        read_authorized_file(root / "lark.json", policy, max_bytes=1 << 20)


def test_app_reports_hardlink_to_a_secret_is_refused_without_the_path(gated) -> None:
    """The st_nlink rule also covers the app reports root (#1204): a link in
    reports to ``secrets/`` is refused, and the refusal names no path."""

    secret = gated["home"] / "secrets" / "lark-alicesmith-mobe-e2e.json"
    link = gated["app_reports"] / "daily.html"
    os.link(secret, link)

    error = _refused(gated, _APP_SESSION, link)
    assert error.data["reason"] == "hardlinked"
    assert "path" not in error.data
    assert str(link) not in str(error)
