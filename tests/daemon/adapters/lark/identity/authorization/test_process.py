"""Real official SDK and owned process, talking only to a loopback stand-in.

#1975 follow-up: starting a worker is how these tests arrange a scene, not what
they assert, so waiting for the worker's first request uses one generous shared
limit instead of 8 s.  Under CPU pressure two Python starts take longer than
that, and the test then failed on its own arrangement.  A timeout reports the
worker's process state only: never its environment, its standard error or any
response text, because all of those can hold credentials.
"""

import base64
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from mobe.core.edge.adapters.platform.lark.interface import create_lark_authorization_service
from mobe.kernel import create_owned_process_group
from mobe.core.edge.adapters.platform.lark.credentials.authorization.process import AuthorizationEffect
from tests.daemon.adapters.lark.identity.authorization.test_service import home as home
from tests.support.runtime.parked_calls import (
    ParkedCall,
    assert_still_parked,
    release,
    returns_while_parked,
)

WORKER_REQUEST_LIMIT_SECONDS = 45.0

INVENTORY_ATTEMPT_TIMEOUTS = (3.0, 9.0, 27.0)

INVENTORY_STATUS_LIMIT_SECONDS = 90.0


def _process_state(process: subprocess.Popen) -> str:
    """Say whether a worker process is still alive, and its exit code if it left."""

    code = process.poll()
    return "the worker process is still alive" if code is None else f"the worker process exited with code {code}"


def _pid_state(pid: int) -> str:
    """Same for a worker that is not this process's child, without reading it."""

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return f"no process {pid} exists"
    except OSError as error:
        return f"process {pid} could not be probed: {type(error).__name__}"
    return f"process {pid} exists"


def _await_worker_request(standin, state) -> None:
    """Wait for the worker's first request, and say what is known if it never comes.

    ``state`` is a zero-argument callable returning the worker's process state,
    used only when the wait runs out: an authorize worker is created on the
    service's own thread, so the test may not have a handle to it when the wait
    starts.  Only the wait's own failure is new; the assertions about what the
    product does afterwards are unchanged.  A worker that never starts is
    reported by its process state, which is all the test can know from here.
    """

    assert standin.hung.wait(WORKER_REQUEST_LIMIT_SECONDS), (
        f"the worker sent no request within {WORKER_REQUEST_LIMIT_SECONDS:g}s: {state()}"
    )


class Standin:
    """Loopback stand-in for the accounts and open APIs.

    ``parked`` holds a request until the test releases it.  ``hung`` and
    ``release`` are its events under their older names; ``parked.returned``
    says the handler left the park, which is how a test tells "the other side
    is still stuck" without a stopwatch (#1975).
    """

    def __init__(self):
        self.approve = threading.Event()
        self.parked = ParkedCall()
        self.release = self.parked.release
        self.hung = self.parked.entered
        self.fail = None
        self.hang = None
        self.malformed = False
        self.granted = False
        self.actions = []

    def next_attempt(self) -> None:
        """Start again with a stand-in nobody has parked or returned from yet.

        A repeated attempt must not read the previous attempt's events: the
        request that matters now is the next one, and a stand-in that is still
        parked from an earlier attempt would make the new one look reached.
        """

        self.parked = ParkedCall()
        self.release = self.parked.release
        self.hung = self.parked.entered

    def response(self, path, form):
        if self.hang and (self.hang == path or form.get("action", [None])[0] == self.hang):
            self.parked()
        if path.endswith("tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": "fixture-tenant-token"}
        if path.endswith("application/v6/scopes"):
            if self.malformed:
                return {"code": 0}
            return {"code": 0, "data": {"scopes": [
                {"scope_name": name, "scope_type": "tenant", "grant_status": int(self.granted)}
                for name in ("im:message", "im:message.group_at_msg:readonly")
            ]}}
        action = form.get("action", [None])[0]
        self.actions.append(action)
        if action == "init":
            return {"supported_auth_methods": ["client_secret"]}
        if action == "begin":
            return {"device_code": "fixture-device-secret", "interval": 0.03, "expires_in": 60,
                    "verification_uri_complete": "https://accounts.feishu.cn/authorize?user_code=fixture"}
        if action == "poll":
            if self.fail:
                return {"error": self.fail, "error_description": "fixture-error-secret"}
            if not self.approve.is_set():
                return {"error": "authorization_pending"}
            self.granted = True
            return {"client_id": "cli_test", "client_secret": "fixture-sdk-secret"}
        raise AssertionError(f"unexpected stand-in path {path}")


@pytest.fixture
def standin(monkeypatch):
    state = Standin()

    class Handler(BaseHTTPRequestHandler):
        def respond(self, form):
            body = json.dumps(state.response(self.path, form)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.respond(parse_qs(body.decode()))

        def do_GET(self):  # noqa: N802
            self.respond({})

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("MOBE_LARK_ACCOUNTS_DOMAIN", origin)
    monkeypatch.setenv("MOBE_LARK_BASE_URL", origin)
    monkeypatch.setenv("MOBE_LARK_APP_SECRET", "ambient-secret-must-not-be-inherited")
    yield state
    state.release.set()
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def wait_status(service, identity, status):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = service.operation(identity)
        if result["status"] == status:
            return result
        time.sleep(0.02)
    pytest.fail(f"did not reach {status}: {result}")


def test_real_sdk_callback_and_independent_grants_never_expose_secrets(home, tmp_path, standin):
    effects = []

    def registrar(job):
        result = AuthorizationEffect(job)
        effects.append(result)
        return result

    service = create_lark_authorization_service(home, tmp_path, registrar=registrar)
    try:
        initial = service.status("test")
        assert initial["authorization"] == "unauthorized"
        op = service.start("test")
        pending = wait_status(service, op["operationId"], "awaiting_user")
        query = parse_qs(urlsplit(pending["verificationUrl"]).query)
        assert query["clientID"] == ["cli_test"]
        assert "createOnly" not in query and "app_preset" not in query
        encoded = query["addons"][0]
        addons = json.loads(gzip.decompress(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))))
        assert addons["scopes"]["tenant"] == ["im:message", "im:message.group_at_msg:readonly"]
        standin.approve.set()
        completed = wait_status(service, op["operationId"], "succeeded")
        assert completed["authorization"]["authorization"] == "authorized"
        assert "message-send" in completed["authorization"]["capabilities"]
        assert isinstance(completed["authorization"]["checkedAt"], (int, float))
        assert not any(secret in json.dumps([initial, pending, completed]) for secret in (
            "fixture-secret-never-return", "fixture-sdk-secret", "fixture-device-secret", "fixture-tenant-token"))
    finally:
        service.close()
    assert all(effect._process.poll() is not None and not effect._root.exists() for effect in effects)


def test_worker_environment_excludes_ambient_credentials(home, tmp_path, standin, monkeypatch):
    captured = []
    original = subprocess.Popen

    def spawn(*args, **kwargs):
        # Patching subprocess.Popen on the shared module also intercepts
        # subprocess.run: on Darwin the owned-process liveness probe runs
        # ``ps`` through it without an env kwarg.  Only the authorization
        # worker passes an explicit env, which is the call under test.
        if "env" in kwargs:
            captured.append(kwargs["env"])
        return original(*args, **kwargs)

    monkeypatch.setattr("mobe.core.edge.adapters.platform.lark.credentials.authorization.process.subprocess.Popen", spawn)
    monkeypatch.setenv("OPENAI_API_KEY", "ambient-ai-credential")
    monkeypatch.setenv("MOBE_LARK_APP_ID", "ambient-app")
    service = create_lark_authorization_service(home, tmp_path)
    try:
        assert service.status("test")["authorization"] == "unauthorized"
    finally:
        service.close()
    assert captured
    assert all("MOBE_LARK_APP_SECRET" not in env and "OPENAI_API_KEY" not in env
               and "MOBE_LARK_APP_ID" not in env and env["HOME"] != str(home)
               for env in captured)


@pytest.mark.parametrize("code,status", [("access_denied", "denied"), ("expired_token", "expired")])
def test_real_sdk_typed_failures_preserve_prior_grants(home, tmp_path, standin, code, status):
    standin.granted, standin.fail = True, code
    service = create_lark_authorization_service(home, tmp_path)
    try:
        assert service.status("test")["authorization"] == "authorized"
        op = service.start("test")
        result = wait_status(service, op["operationId"], status)
        assert result["authorization"]["authorization"] == "authorized"
        assert "fixture-error-secret" not in str(result)
    finally:
        service.close()


def test_real_hung_sdk_is_cancelled_and_reaped(home, tmp_path, standin):
    """Cancelling a worker blocked in SDK I/O reaps it, however slow it started."""

    standin.hang = "init"
    workers = []

    def registrar(job):
        effect = AuthorizationEffect(job)
        workers.append(effect._process)  # noqa: SLF001
        return effect

    service = create_lark_authorization_service(home, tmp_path, registrar=registrar)
    try:
        op = service.start("test")
        _await_worker_request(
            standin,
            lambda: (
                _process_state(workers[-1])
                if workers
                else "the service has not created its worker yet"
            ),
        )
        before = time.monotonic()
        assert service.cancel(op["operationId"])["status"] == "cancelled"
        service.close()
        assert time.monotonic() - before < 2
    finally:
        standin.release.set()
        service.close()


def test_inventory_network_deadline_does_not_leave_a_worker(home, tmp_path, standin):
    """A hung scope query yields "unconfirmed" while the other side is still stuck.

    #1975: judged by the event, not by "status() took under 5s".  The stand-in
    holds the scope request until this test releases it, so it cannot answer on
    its own; status() must come back while that request is still parked.  A
    slower machine changes only when status() comes back.  A product that waited
    for the answer would not return within the guard's bound, which fails with
    the stand-in's state.

    #1975 follow-up: a worker that starts so late that the inventory deadline
    is already over before its request reaches the stand-in proves nothing --
    status() returned without there being a hung query to wait for.  That
    attempt is not a verdict, so the test releases it and tries again with a
    longer inventory_timeout, a fixed number of times; only an attempt whose
    request had arrived is judged.  The first attempt keeps the original 3s,
    so a normally started worker is measured exactly as before.  A product
    that waits for ever still fails in the first attempt, at the guard's
    constant bound, and a request that never arrives at all fails below with
    the attempts and the worker's process state, never its output.
    """

    standin.hang = "/open-apis/application/v6/scopes"
    result = None
    for attempt, timeout in enumerate(INVENTORY_ATTEMPT_TIMEOUTS, start=1):
        workers = []

        def registrar(job):
            effect = AuthorizationEffect(job)
            workers.append(effect._process)  # noqa: SLF001
            return effect

        service = create_lark_authorization_service(
            home, tmp_path, inventory_timeout=timeout, registrar=registrar
        )
        try:
            result = returns_while_parked(
                service.status,
                "test",
                parked=standin.parked,
                patience=timeout,
                patience_name="inventory_timeout",
                limit=INVENTORY_STATUS_LIMIT_SECONDS,
            )
            arrived = standin.hung.is_set()
            if arrived:
                assert_still_parked(standin.parked, "scope inventory request")
        finally:
            standin.release.set()
            service.close()
            if standin.hung.is_set():
                release(standin.parked)
        if arrived:
            break
        if attempt < len(INVENTORY_ATTEMPT_TIMEOUTS):
            standin.next_attempt()
    else:
        state = _process_state(workers[-1]) if workers else "no worker was created"
        pytest.fail(
            f"in {len(INVENTORY_ATTEMPT_TIMEOUTS)} attempts, with inventory_timeout "
            f"{INVENTORY_ATTEMPT_TIMEOUTS}s, the scope inventory request never reached "
            "the stand-in before status() returned, so 'status() does not wait for a "
            f"hung scope query' was never exercised: {state}"
        )
    assert result["authorization"] == "unconfirmed"


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group orphan probe")
@pytest.mark.parametrize("binding_enabled", [True, False], ids=["bound", "disabled-control"])
def test_host_crash_stops_a_worker_blocked_in_sdk_io(home, tmp_path, standin, binding_enabled):
    standin.hang = "init"
    script = """
import json, subprocess, sys
from mobe.core.edge.adapters.platform.lark.credentials.authorization.process import AuthorizationEffect
if sys.argv[3] == 'disabled':
    spawn = subprocess.Popen
    def without_binding(argv, **kwargs):
        mutation = ('from mobe.core.edge.adapters.platform.lark.credentials.authorization import worker; '
                    'worker.bind_current_process_to_parent = lambda *args, **kwargs: lambda: None; worker.main()')
        return spawn([argv[0], '-c', mutation, argv[-1]], **kwargs)
    subprocess.Popen = without_binding
effect = AuthorizationEffect({'action':'authorize', 'home':sys.argv[1], 'stateDir':sys.argv[2], 'adapter':'test', 'appId':'cli_test'})
print(json.dumps({'pid':effect._process.pid, 'root':str(effect._root)}), flush=True)
sys.stdin.readline()
"""
    parent = subprocess.Popen([sys.executable, "-c", script, str(home), str(tmp_path),
                               "enabled" if binding_enabled else "disabled"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    owner = create_owned_process_group(label="authorization orphan test")
    try:
        record = json.loads(parent.stdout.readline())
        owner.register(record["pid"])
        _await_worker_request(standin, lambda: _pid_state(record["pid"]))
        parent.kill()
        parent.wait(timeout=3)
        deadline = time.monotonic() + 3
        while not owner.stopped() and time.monotonic() < deadline:
            time.sleep(0.02)
        from pathlib import Path
        if binding_enabled:
            assert owner.stopped(), "orphaned authorization worker survived its host"
            assert not Path(record["root"]).exists()
        else:
            assert not owner.stopped(), "disabled binding must fail the orphan-stop oracle"
    finally:
        owner.force_close()
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=3)
        for pipe in (parent.stdin, parent.stdout, parent.stderr):
            pipe.close()
        standin.release.set()
        if "record" in locals():
            shutil.rmtree(record["root"], ignore_errors=True)
