"""Isolated two-manager v3 check through the daemon method registry and OrgFS."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.domain.cells.kinds.org.cell_actor.sync import (
    ensure_owner_org_cell,
    owner_org_cell_bound,
)
from mobe.core.domain.cells.kinds.org.network.authorities import install_policy
from mobe.core.domain.cells.kinds.org.network.preview import read
from mobe.core.domain.cells.kinds.user.onboarding.credentials.credential_store import (
    IDENTITY_GENERATION_KEY,
)
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.domain.cells.kinds.org.network.rename import rename_org
from mobe.kernel import DaemonRequestError, atomic_json_write
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    ORG_META_DOC,
    _active_modes,
    write_default_acl_policy,
)
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    DeviceRecord,
    _OrgApp,
    address_path,
    uid_for,
    write_device_record,
)
from tests.daemon.org_membership.invites.test_join_late_bodies import (
    METHOD_REGISTRY,
    FakeNetwork,
    OrgFsRuntime,
    TailnetDeviceOwners,
    _service,
    close_org_cell_actors,
    ipc,
)


def log(*args):
    print(*args, flush=True)


def scenario(root, child):
    lock = threading.RLock()

    def exchange(obj):
        with lock:
            child.stdin.write(json.dumps(obj) + "\n")
            child.stdin.flush()
            line = child.stdout.readline()
            if not line:
                raise RuntimeError("closed")
            return json.loads(line)

    space = str(uuid.uuid4())
    org = "group-" + space
    owner, member = exchange(space)
    net = FakeNetwork()
    calls = Counter()
    apps = []

    def make(side, row):
        name = row["owner"]
        node = row["deviceId"]

        def rpc(op, params, *, timeout=None):
            calls[op] += 1
            result = exchange(dict(side=side, op=op, params=params))
            if "failure" in result:
                log("fail", op, result["failure"])
                raise ForwardingSidecarError("refused", code=result["failure"], cause="remote-error")
            if op == "member-announce" and side == "client":
                reconcile_invitations(apps[0])
            return result

        rpc.invite_preview_capable = True
        adapter = SimpleNamespace(local=row, membership_request=rpc)
        duid = uuid.uuid4().hex
        app = _OrgApp(
            root,
            owner=name,
            node_id=node,
            user_id=uid_for("user:" + name),
            device_uid=duid,
            sidecar=adapter,
        )
        apps.append(app)
        home = app.mobe_home
        app.epoch = "test"
        app._ipc_peer = SimpleNamespace(pid=os.getpid())
        write_device_record(
            home,
            DeviceRecord(
                device_id=node,
                owner=name,
                server_public=row["serverPublic"],
                client_public=row["masterPublic"],
                device_uid=duid,
                name="test",
            ),
        )
        address_path(home).write_text(row["address"])
        (home / "secrets").mkdir(exist_ok=True)
        atomic_json_write(home / "secrets" / "login.json", {IDENTITY_GENERATION_KEY: 1})
        rt = OrgFsRuntime(
            home / "state",
            node_id=node,
            author="user:" + name,
            actor_host=app._actor_hosts.host_for("orgfs"),
        )
        app._runtime = app._orgfs_runtime = rt
        rt.bind_transport(
            net.add_node(node),
            supplier_online=net.online_for(node),
            holder_candidates=lambda: net.peers_of(node),
            observe_supplier_online=net.observe_for(node),
        )
        rt.bind_device_owner_hint(
            TailnetDeviceOwners(lambda: rpc("membership-status", {}), ttl=0)
        )
        service = _service(
            rt,
            home,
            adapter,
            org_cell_bound=lambda o, s: owner_org_cell_bound(app, org=o, space_id=s),
            request_redial=lambda: reconcile_invitations(apps[0]),
        )
        app._tailnet_service = service._tailnet_port()
        app._test_service = service
        return app

    original = ipc._request_service
    try:
        authority = make("authority", owner)
        joiner = make("client", member)
        ipc._request_service = lambda app: app._test_service
        fs = authority._runtime.facade
        fs.create_space(org, space_id=space)
        acl = fs.create_space(org + "-acl").space_id
        write_default_acl_policy(fs, acl)
        install_policy(fs, acl, "ordinary", owner["deviceId"])
        fs.update_space_meta(space, {"aclSpaceId": acl, "orgName": "Studio"})
        authority._test_service._store.ensure_org_directory_roots(org)
        fs.write_text(space, ORG_META_DOC, json.dumps({"state": "active"}))
        assert ensure_owner_org_cell(authority, org=org, space_id=space, parent=None)
        log("created")
        link = authority._test_service.invite(org)["link"]
        log("issued", len(read(authority.mobe_home, space)))

        def snapshot():
            return (
                exchange(dict(op="snapshot")),
                [_active_modes(fs, s) for s in (space, acl)],
                joiner._runtime.facade.spaces(),
            )

        def preview():
            out = METHOD_REGISTRY.invoke(joiner, "org.join.preview", {"link": link})
            assert out["name"] == "Studio" and out["spaceId"] == space and len(out) == 4
            return out["operationId"]

        before = snapshot()
        calls.clear()
        with ExitStack() as stack:
            writes = []
            for service in (authority._test_service, joiner._test_service):
                for method in (
                    "invite_if_member_row",
                    "invite",
                    "write_text",
                    "update_space_meta",
                    "join",
                ):
                    facade = service._fs
                    writes.append(
                        stack.enter_context(
                            patch.object(facade, method, wraps=getattr(facade, method))
                        )
                    )
            preview()
            assert all(write.call_count == 0 for write in writes)
        assert (
            before == snapshot()
            and calls["invite-confirm-v1"]
            == calls["invite-redeem"]
            == calls["member-announce"]
            == 0
        )
        log("cancel stable, no storage mutations", dict(calls))
        stale = preview()
        rename_org(authority._test_service, org, space, "Renamed")
        rename_org(authority._test_service, org, space, "Studio")
        denied = snapshot()
        try:
            METHOD_REGISTRY.invoke(joiner, "org.join.confirm", {"operationId": stale})
            raise AssertionError("stale preview accepted")
        except DaemonRequestError as error:
            assert error.code == "INVITE_INVALID"
        assert denied == snapshot() and calls["member-announce"] == 0
        log("superseded revision denied", dict(calls))
        link = authority._test_service.invite(org)["link"]
        calls.clear()
        token = preview()
        with patch.object(
            fs, "invite_if_member_row", wraps=fs.invite_if_member_row
        ) as cas:
            result = METHOD_REGISTRY.invoke(
                joiner, "org.join.confirm", {"operationId": token}
            )
            assert [call.args[0] for call in cas.call_args_list] == [space, acl]
        assert result["spaceId"] == space
        assert (
            _active_modes(fs, space)["user:bob"] == "rw"
            and _active_modes(fs, acl)["user:bob"] == "ro"
        )
        assert calls["invite-confirm-v1"] == 1 and calls["invite-redeem"] == 0
        try:
            METHOD_REGISTRY.invoke(joiner, "org.join.confirm", {"operationId": token})
            raise AssertionError("replayed")
        except DaemonRequestError as error:
            assert error.code == "INVITE_INVALID"
        assert calls["invite-confirm-v1"] == calls["member-announce"] == 1
        assert len(result["steps"]) == 4
        log("joined", len(result["steps"]), dict(calls))
    finally:
        log("counts", dict(calls))
        ipc._request_service = original
        for app in reversed(apps):
            close_org_cell_actors(app)
            net.forget(app.node_id)
            if hasattr(app, "_orgfs_runtime"):
                app._orgfs_runtime.close()
            app.close()


def main():
    here = Path(__file__).resolve().parent
    module = here.parents[2] / "sidecar" / "mobe-tailcat"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        os.environ.update(
            MOBE_HOME=str(root / "isolated-home"),
            HARNESS_STATE_DIR=str(root / "state"),
            MOBE_PEER_DISCOVERY="0",
        )
        executable = root / "pair.exe"
        overlay = root / "overlay.json"
        fixture = module / "internal" / "membership" / "decisiontest" / "pair_test.go"
        overlay.write_text(
            json.dumps(
                {"Replace": {fixture.as_posix(): (here / "pair_test.go").as_posix()}}
            ),
            encoding="utf-8",
        )
        subprocess.run(
            [
                "go",
                "test",
                "-c",
                "-overlay",
                str(overlay),
                "-o",
                str(executable),
                "./internal/membership/decisiontest",
            ],
            cwd=module,
            check=True,
        )
        with subprocess.Popen(
            [str(executable), "-test.run=^TestPrivatePair$"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as child:
            try:
                scenario(root, child)
            finally:
                child.stdin.close()
            if child.wait(timeout=60):
                raise RuntimeError("Tailcat fixture failed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        while exc:
            log(type(exc).__name__, getattr(exc, "code", None))
            for frame in traceback.extract_tb(exc.__traceback__)[-8:]:
                log(Path(frame.filename).name, frame.name, frame.lineno)
            exc = exc.__cause__ or exc.__context__
        sys.exit(1)
