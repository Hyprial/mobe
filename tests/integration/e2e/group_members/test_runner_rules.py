"""Offline rules of the group member scenario: key custody, the public report and the encrypted videos."""

import base64
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E = Path(__file__).resolve().parents[4] / "contract/e2e"
KEY = "model-key-for-tests"


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.syspath_prepend(str(E2E))
    spec = importlib.util.spec_from_file_location("group_members_runner", E2E / "run-group-members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv(module.API_KEY_ENV, KEY)
    monkeypatch.delenv(module.RECIPIENT_ENV, raising=False)
    return module


def full_report(scene, **changes):
    row = {"status": "PASS", "startA": 1.5, "endA": 2, "startB": 1, "endB": 2}
    return {"status": "PASS", "step": "complete", "leak": False, "video": False, "addRequests": 1,
            "removeRequests": 1, "firstMessageListed": False, "removedNotice": False, "lateSends": ["NO_BOX", "NOT_LISTED"], "items": {item: dict(row) for item in scene.ITEMS}, **changes}


def test_key_leaves_the_environment_and_may_be_absent(scene, monkeypatch):
    assert scene.check_settings(*scene.take_settings()) == (KEY, None)
    assert scene.API_KEY_ENV not in scene.os.environ
    assert scene.check_settings(*scene.take_settings()) == ("", None)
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


def test_without_a_key_no_agent_starts(scene, tmp_path):
    commands = []

    def command(*args, **_):
        commands.append(args)
        return {"agent": {"agentId": "a.example1"}}

    assert scene.start_agent(SimpleNamespace(command=command, env={}), "", tmp_path / "workspace") == "a.example1"
    assert [args[:2] for args in commands] == [("agent", "create")]


def test_plain_videos_are_refused_on_a_hosted_runner(scene, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MOBE_E2E_ARTIFACTS", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(scene, "run", lambda *_: pytest.fail("started"))
    assert scene.main(["--plain-video"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "PLAIN_VIDEO_REFUSED"


def test_unasked_questions_are_reported_as_not_run_and_never_as_passed(scene):
    def parse(value, answers):
        return scene.parse_report(json.dumps(value) + "\n", segment="group-members", exit_code=0, answers=answers)

    unasked = full_report(scene)
    for item in scene.QUESTIONS:
        unasked["items"][item]["status"] = "NOT_RUN"
    assert parse(unasked, False)[0].status == "PASS"
    for value, answers in ((unasked, True), (full_report(scene), False)):
        with pytest.raises(AssertionError):
            parse(value, answers)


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
        (full_report(scene, lateSends=["REFUSED"]), 0), (full_report(scene, lateSends=["REFUSED", "ACCEPTED"]), 0),
    ]:
        with pytest.raises(AssertionError):
            parse(bad, code)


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


def test_a_message_after_the_removal_must_be_refused(scene, monkeypatch):
    def post(code, data=None):
        def request(*_args):
            if code:
                raise scene.RequestPortError(code, "refused", data)
            return {"ok": True}
        monkeypatch.setattr(scene, "daemon_request", request)
        return scene.refused_post(None, "bob", "g.example00")

    assert post("CONVERSATION_NOT_MEMBER", {"reason": "removed"}) == {"code": "CONVERSATION_NOT_MEMBER", "reason": "removed"}
    assert post("CONVERSATION_NOT_FOUND") == {"code": "CONVERSATION_NOT_FOUND", "reason": ""}
    assert post("DAEMON_UNAVAILABLE") == {}
    for code in (None, "OUTCOME_UNKNOWN"):
        with pytest.raises(AssertionError):
            post(code)


@pytest.mark.parametrize("notice", [None, False, True])
def test_the_removal_notice_is_recorded_and_does_not_decide(scene, notice):
    verdict, facts = scene.parse_report(json.dumps(full_report(scene, removedNotice=notice)), segment="group-members", exit_code=0)
    assert verdict.status == "PASS" and facts["removedNotice"] is notice
