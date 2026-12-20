"""Owner-only daemon methods admit only the local operator process topology (#1582).

Each family is called through the real application dispatch, so an
undeclared refusal code would surface as ``DAEMON_ERROR`` here.  A peer the
daemon manages, sending no identity params, is refused with
``LOCAL_OPERATOR_REQUIRED``; the operator shell and the GUI host pass
admission: the bare application has no domain services, so an admitted call
fails later inside its handler, which is not an admission refusal.  Identity
params keep the authorization answer (or the schema answer where admission
runs after schema validation), never the topology code.
"""

from __future__ import annotations

import pytest

from mobe.kernel import DaemonRequestError

from .support import (
    GUI_HOST, LOCAL_OPERATOR_REQUIRED, MANAGED_PEER, OPERATOR_SHELL, bare_application, place_peer,
)

ADMISSION_CODES = {LOCAL_OPERATOR_REQUIRED, "CALLER_NOT_AUTHORIZED"}

CALLS = (
    ("user.provider.list", {}),
    ("user.provider.catalog", {}),
    ("agent.model.configure", {}),
    ("agent.model.status", {}),
    ("agent.model.cancel", {}),
    ("doctor.model-catalog", {}),
    ("userKey.status", {}),
    ("userKey.sign", {"purpose": "org.join", "payload": {}}),
    ("agent.destroy.preview", {"name": "worker"}),
    ("agent.destroy", {"operationId": "op-unknown"}),
    ("agent.reset.preview", {"name": "worker"}),
    ("agent.reset", {"operationId": "op-unknown"}),
    ("management.adapter.remove.preview", {"name": "lark-main"}),
    ("management.adapter.remove", {"operationId": "op-unknown"}),
)


def _call(app, method, params):
    return app.handle(method, dict(params), _trusted_message_origin="ipc")


@pytest.mark.parametrize(("method", "params"), CALLS)
def test_managed_peer_without_identity_params_is_refused(tmp_path, monkeypatch, method, params):
    app = place_peer(bare_application(tmp_path), monkeypatch, MANAGED_PEER)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, method, params)
    assert refused.value.code == LOCAL_OPERATOR_REQUIRED


@pytest.mark.parametrize(("method", "params"), CALLS)
def test_daemon_descendant_is_refused(tmp_path, monkeypatch, method, params):
    import os

    app = place_peer(bare_application(tmp_path), monkeypatch, 4004)
    from mobe.core.edge.api.ipc import router

    monkeypatch.setattr(router, "process_parent_pid", {4004: os.getpid()}.get)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, method, params)
    assert refused.value.code == LOCAL_OPERATOR_REQUIRED


@pytest.mark.parametrize("peer", [OPERATOR_SHELL, GUI_HOST])
@pytest.mark.parametrize(("method", "params"), CALLS)
def test_operator_shell_and_gui_host_pass_admission(tmp_path, monkeypatch, peer, method, params):
    app = place_peer(bare_application(tmp_path), monkeypatch, peer)
    try:
        _call(app, method, params)
    except DaemonRequestError as error:
        assert error.code not in ADMISSION_CODES, (method, error.code, str(error))
    except Exception:
        pass


@pytest.mark.parametrize(("method", "params"), CALLS)
def test_identity_params_keep_the_authorization_code(tmp_path, monkeypatch, method, params):
    app = place_peer(bare_application(tmp_path), monkeypatch, OPERATOR_SHELL)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, method, {**params, "actor": "synthetic-worker"})
    assert refused.value.code in {"CALLER_NOT_AUTHORIZED", "INVALID_ARGUMENT"}
