"""Offline rules of the staging group member scenario: key custody, the public report and the encrypted videos."""

import base64
import importlib
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tests.support.ci_download import github_gate_policy as policy

E2E = policy.WORKFLOW_DIR.parents[1] / "contract/e2e"
KEY = "model-key-for-tests"


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    module = importlib.import_module("_staging_group_members")
    monkeypatch.setenv(module.API_KEY_ENV, KEY)
    monkeypatch.delenv(module.RECIPIENT_ENV, raising=False)
    return module


def full_report(scene, **changes):
    row = {"status": "PASS", "startA": 1.5, "endA": 2, "startB": 1, "endB": 2}
    return {"status": "PASS", "step": "complete", "leak": False, "video": False, "addRequests": 1,
            "removeRequests": 1, "firstMessageListed": False, "items": {item: dict(row) for item in scene.ITEMS}, **changes}


def test_key_leaves_the_environment_and_is_required(scene, monkeypatch):
    assert scene.check_settings(*scene.take_settings()) == (KEY, None)
    assert scene.API_KEY_ENV not in scene.os.environ
    with pytest.raises(scene.PrerequisiteUnavailable) as caught:
        scene.check_settings(*scene.take_settings())
    assert caught.value.item == "MODEL_KEY_MISSING"
    monkeypatch.setenv(scene.API_KEY_ENV, KEY)
    monkeypatch.setenv(scene.RECIPIENT_ENV, base64.b64encode(b"not a certificate").decode())
    with pytest.raises(scene.PrerequisiteUnavailable) as caught:
        scene.check_settings(*scene.take_settings())
    assert caught.value.item == "RECORDING_CERTIFICATE_INVALID"


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl command")
def test_certificate_may_be_wrapped_and_must_hold_an_rsa_key(scene, monkeypatch, tmp_path):
    for algorithm, accepted in (("rsa:2048", True), ("ed25519", False)):
        certificate = tmp_path / f"{accepted}.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", algorithm, "-nodes", "-subj", "/CN=recording", "-days", "1",
                        "-keyout", str(tmp_path / "key.pem"), "-out", str(certificate)], check=True, capture_output=True)
        monkeypatch.setenv(scene.API_KEY_ENV, KEY)
        monkeypatch.setenv(scene.RECIPIENT_ENV, base64.encodebytes(certificate.read_bytes()).decode())
        if accepted:
            assert scene.check_settings(*scene.take_settings()) == (KEY, certificate.read_bytes())
            continue
        with pytest.raises(scene.PrerequisiteUnavailable) as caught:
            scene.check_settings(*scene.take_settings())
        assert caught.value.item == "RECORDING_CERTIFICATE_INVALID"


def test_the_browser_receives_one_serialisable_line_with_the_device_name(scene, monkeypatch, tmp_path):
    received = []

    class Hosts(list):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def callback(self, *_):
            return None

    def browser(_script, *, stdin_payload, **_):
        received.append(json.loads(json.dumps(stdin_payload)))
        return SimpleNamespace(status="PASS"), full_report(scene)

    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path))
    accounts = [SimpleNamespace(email=f"{side}@mail.example.test") for side in "ab"]
    identities = [SimpleNamespace(owner=owner, user_id=owner) for owner in ("first", "second")]
    daemons = [SimpleNamespace(env={"PATH": ""}, executable="mobe", command=lambda *_a, **_k: {"conversationId": "g.example00"})
               for _ in "ab"]
    dm = SimpleNamespace(ExitStack=Hosts, create_org=lambda *_: ("space", "address", lambda: None))
    for name, value in {
        "join_via_org_request": lambda *_: (True, None, None), "wait_until": lambda *_a, **_k: ("first", "second"),
        "start_agent": lambda *_: "a.example00", "invoke_browser_acceptance": browser, "observe_invitation": lambda *_: {},
        "start_isolated_gui_host": lambda *_a, **_k: SimpleNamespace(launch_url="http://localhost:1/"),
        "members": lambda *_: {"user:first", "a.example00"},
    }.items():
        monkeypatch.setattr(scene, name, value)
    monkeypatch.setattr(scene.shutil, "which", lambda *_a, **_k: "/usr/bin/pi")
    monkeypatch.setattr(scene.socket, "gethostname", lambda: "Runner-1.example.test")
    evidence = {}
    config = SimpleNamespace(accounts=accounts)
    scene.scenario(dm, config, KEY, None)(
        None, tmp_path, daemons, identities, "https://issuer.example.test", set(), evidence, None, lambda: None)
    assert received[0]["host"] == "Runner-1" and "Runner-1" in received[0]["protected"]
    assert KEY not in json.dumps(received) and KEY not in json.dumps(evidence)
    assert evidence["groupMembers"]["firstMessageListed"] is False


def test_only_the_agent_secret_command_receives_the_key(scene, monkeypatch, tmp_path):
    commands, requests = [], []

    def command(*args, stdin=None, **_):
        commands.append((args, stdin))
        return {"agent": {"agentId": "a.example1"}, "running": True}

    daemon = SimpleNamespace(command=command, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    monkeypatch.setattr(scene, "daemon_request", lambda _daemon, method, params: requests.append((method, params)))
    monkeypatch.setattr(scene.subprocess, "run", lambda *args, **kwargs: None)
    assert scene.start_agent(daemon, KEY, tmp_path / "workspace") == "a.example1"
    assert [args[:3] for args, stdin in commands if stdin] == [("agent", "secret", "set")]
    assert [stdin for _, stdin in commands if stdin] == [KEY + "\n"]
    assert KEY not in str([args for args, _ in commands]) and KEY not in str(requests) and KEY not in str(daemon.env)
    ((method, params),) = requests
    assert method == "agent.secret.grant" and params["actor"] == scene.AGENT
    assert params["environmentNames"] == [scene.API_KEY_ENV]


def test_report_accepts_only_the_closed_public_shape(scene):
    def parse(value, exit_code=0):
        return scene.parse_report(json.dumps(value) + "\n", segment="group-members", exit_code=exit_code)

    verdict, facts = parse(full_report(scene))
    assert verdict.status == "PASS" and set(facts["items"]) == set(scene.ITEMS)
    failed = full_report(scene, status="FAIL", step="09", removeRequests=0)
    failed["items"]["09"]["status"] = "FAIL"
    assert parse(failed, 1)[0].status == "FAIL"
    not_run = full_report(scene)
    not_run["items"]["10B"]["status"] = "NOT_RUN"
    for bad, code in [
        (full_report(scene), 1), (full_report(scene, note="private"), 0), (full_report(scene, step="a name"), 0),
        (full_report(scene, leak=True), 0), (full_report(scene, leak=True, video=True, status="FAIL"), 1),
        (full_report(scene, addRequests=2), 0), (full_report(scene, removeRequests=True), 0), (not_run, 0),
    ]:
        with pytest.raises(AssertionError):
            parse(bad, code)


@pytest.mark.parametrize(("answer", "expected"), [
    ({"link": "mobe://join#v4.x", "invite": "mobe-invite:v4:x"}, {"status": "ISSUED", "code": None}),
    ({"link": "mobe://join#v3.x"}, {"status": "INVALID", "code": None}),
    ({}, {"status": "INVALID", "code": None}),
    ("ACCOUNT_VERIFICATION_REQUIRED", {"status": "REFUSED", "code": "ACCOUNT_VERIFICATION_REQUIRED"}),
    ("a free text answer", {"status": "REFUSED", "code": "UNCLASSIFIED"}),
])
def test_invitation_observation_keeps_the_link_private(scene, monkeypatch, answer, expected):
    def request(*_args, **_kwargs):
        if isinstance(answer, str):
            raise scene.RequestPortError(answer, "private detail")
        return answer

    monkeypatch.setattr(scene, "daemon_request", request)
    protected = set()
    assert scene.observe_invitation(object(), "group-x", protected) == expected
    assert protected == (set(answer.values()) if isinstance(answer, dict) else set())


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl command")
def test_recording_leaves_only_encrypted_bytes(scene, monkeypatch, tmp_path):
    key, certificate = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=recording",
                    "-days", "1", "-keyout", str(key), "-out", str(certificate)], check=True, capture_output=True)
    monkeypatch.setenv(scene.RECIPIENT_ENV, base64.b64encode(certificate.read_bytes()).decode())
    _, recipient = scene.check_settings(*scene.take_settings())
    videos, root, output = tmp_path / "videos", tmp_path / "root", tmp_path / "recording.cms"
    videos.mkdir()
    root.mkdir()
    for side in "AB":
        (videos / f"{side}.webm").write_bytes(b"plain-video-" + side.encode() * 5000)
    facts = scene.keep_recording(videos, recipient, root, output)
    assert b"plain-video-" not in output.read_bytes()
    opened = subprocess.run(["openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-in", str(output),
                             "-inkey", str(key), "-recip", str(certificate)], check=True, capture_output=True).stdout
    assert scene.hashlib.sha256(opened).hexdigest() == facts["sha256"] and len(opened) == facts["bytes"]
