"""Temporary probe (issue #2804): normal commands cannot store a model key in mobe's own key store.

Delete this file together with ``provider_keys`` / ``provider_key_management``.

A real daemon and the real CLI run against a disposable home, once with default
settings and once with ``providerKeys.authority = owner-keys``. Run with ``-s``:
the record of every command is printed.

The user's model gateway cannot be reached:
``MAGPIE_ADDR`` names a loopback port this test holds bound and never listens on,
so the ``127.0.0.1:3425`` fallback is never used; ``HOME`` and ``XDG_CONFIG_HOME``
are inside the disposable root and hold no ``magpie/gateway.json``; and the first
``magpie`` on ``PATH`` is a stub that logs its arguments and exits 1, so no
service of the real program is queried, installed or started.

The direct call runs inside the daemon process, on its own application object.
The bootstrap only remembers that object; it replaces no signer, service, gate
or store. Before the call it gives this device a user signing key and marks it
bound, more than a signed-in device has, so that a refusal under ``owner-keys``
comes from the production signer itself and not from a missing key.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from mobe.identity import DeviceRecord, read_device_record, write_device_record
from mobe.kernel import secure_private_directory
from tests.daemon.channels.mcp.lifecycle.test_mcp_channel_owner_migration_e2e import (
    IsolatedHarness,
    _blocking_wait_until,
)
from tests.daemon.onboarding.wire.wire_support import commit_test_account
from tests.support.runtime._tmp import mobe_test_tmp_root

_OWNER = "probe-owner"
_SUBJECT = "ou_" + "7" * 32
_DEVICE_UID = "11111111111141118111111111111111"
_AGENT = "probe"
_SECRET_STORE = {f"home/agents/{_AGENT}/secrets.sqlite{suffix}" for suffix in ("", "-wal", "-shm")}

_BOOTSTRAP = """
import json, os, runpy, sys, threading, time, traceback
from pathlib import Path

side = Path(os.environ["PROBE_SIDE"])


def publish(name, value):
    (side / (name + ".tmp")).write_text(json.dumps(value))
    os.replace(side / (name + ".tmp"), side / name)


def call(app):
    from mobe.core.edge.adapters.provider.provider_key_management import context

    while not (side / "request.json").exists():
        time.sleep(0.05)
    request = json.loads((side / "request.json").read_text())
    result = {"applicationClass": type(app).__name__}
    try:
        store = app._user_key_signer_for().store
        store.mark_bound(store.ensure()["keyId"])
        signer = app._user_key_signer_for()
        result["signer"] = {"enabled": signer.enabled, "hasSubject": bool(signer.store.subject),
                            "hasDeviceUid": bool(signer.store.device_uid)}
    except Exception as error:
        result["signer"] = {"error": type(error).__name__, "code": getattr(error, "code", None)}
    stage = "service_for"
    try:
        service = context.service_for(app)
        result["service"] = type(service).__name__
        stage = "login"
        service.login(provider="anthropic", kind="api-key", secret=request["secret"])
        result.update(stored=True, stage=stage)
    except Exception as error:
        result.update(stored=False, stage=stage, error=type(error).__name__,
                      code=getattr(error, "code", None))
    publish("result.json", result)


def answer(app):
    try:
        call(app)
    except Exception:
        publish("result.json", {"error": traceback.format_exc()[-3000:]})


try:
    from mobe.core.app.application import DaemonApplication

    original = DaemonApplication.__init__

    def remember(self, *args, **kwargs):
        original(self, *args, **kwargs)
        threading.Thread(target=answer, args=(self,), daemon=True).start()

    DaemonApplication.__init__ = remember
except Exception:
    publish("bootstrap-error.json", {"error": traceback.format_exc()[-3000:]})
sys.argv = ["mobe", "daemon", "run"]
runpy.run_module("mobe.cli", run_name="__main__", alter_sys=True)
"""


@pytest.fixture
def directories() -> Iterator[tuple[Path, Path]]:
    """``root`` is byte-searched for keys; ``side`` holds what the test itself writes them into."""

    paths = []
    for prefix in ("mobe-probe-", "mobe-side-"):
        path = Path(tempfile.mkdtemp(prefix=prefix, dir=mobe_test_tmp_root())).resolve()
        secure_private_directory(path, create=True)
        paths.append(path)
    yield paths[0], paths[1]
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)


def _hits(root: Path, value: str) -> list[str]:
    needles = (value.encode(), base64.b64encode(value.encode()).rstrip(b"="))
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            continue
        if any(needle in data for needle in needles):
            found.append(path.relative_to(root).as_posix())
    return found


def _key_store_files(root: Path) -> list[str]:
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if not path.is_dir()
        and any("provider-key" in part or "provider-grant" in part for part in path.relative_to(root).parts)
    )


def _code(stdout: str, stderr: str) -> object:
    for text in (stdout, stderr):
        for line in reversed([text, *text.splitlines()]):
            try:
                document = json.loads(line)
            except ValueError:
                continue
            if isinstance(document, dict):
                error = document.get("error")
                if isinstance(error, dict) and error.get("code"):
                    return error["code"]
                if document.get("code"):
                    return document["code"]
    return None


@pytest.mark.parametrize("authority", ["default", "owner-keys"])
def test_no_normal_command_stores_a_key(authority: str, directories: tuple[Path, Path]) -> None:
    root, side = directories
    harness = IsolatedHarness(root)
    harness.environment.pop("MOBE_USER_ID", None)
    commit_test_account(harness.home, owner=_OWNER, issuer="https://issuer.invalid", user_id=_SUBJECT)
    settings_path = harness.home / "settings.json"
    if authority == "owner-keys":
        settings = json.loads(settings_path.read_text())
        settings["providerKeys"] = {"authority": "owner-keys"}
        settings_path.write_text(json.dumps(settings))

    stub_log = side / "magpie-calls.log"
    stub_directory = root / "stub-bin"
    stub_directory.mkdir(mode=0o700)
    stub = stub_directory / "magpie"
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{stub_log}"\nexit 1\n', encoding="utf-8")
    stub.chmod(0o700)

    unused = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    unused.bind(("127.0.0.1", 0))
    gateway_address = f"127.0.0.1:{unused.getsockname()[1]}"
    gateway_receipt = Path(harness.environment["XDG_CONFIG_HOME"]) / "magpie" / "gateway.json"
    harness.environment.update(
        MAGPIE_ADDR=gateway_address,
        PATH=os.pathsep.join((str(stub_directory), harness.environment.get("PATH", ""))),
        PROBE_SIDE=str(side),
    )
    assert shutil.which("magpie", path=harness.environment["PATH"]) == str(stub)
    assert not gateway_receipt.exists()

    (side / "bootstrap.py").write_text(_BOOTSTRAP, encoding="utf-8")
    records: list[dict] = []
    keys: dict[str, str] = {}
    direct: dict = {}
    device_record = "not reached"

    def fake(label: str) -> str:
        keys[label] = f"sk-probe-{authority}-{label}-0123456789abcdef"
        return keys[label]

    def cli(label: str, argv: list[str], *, stdin: str = "", key: str | None = None) -> dict:
        done = subprocess.run(
            [sys.executable, "-m", "mobe.cli", *argv], env=harness.environment,
            input=stdin, capture_output=True, text=True, timeout=45, check=False,
        )
        record = {
            "label": label, "command": "mobe " + " ".join(argv), "exit": done.returncode,
            "code": _code(done.stdout, done.stderr),
            "stdout": done.stdout[-1500:], "stderr": done.stderr[-1500:],
            "keyFoundIn": None if key is None else _hits(root, key),
            "keyStoreFiles": _key_store_files(root),
        }
        records.append(record)
        return record

    try:
        harness.start_daemon(command=[sys.executable, str(side / "bootstrap.py")])
        existing = read_device_record(harness.home)
        if existing is None or existing.device_uid is None:
            write_device_record(harness.home, DeviceRecord(
                "test", _OWNER, "nodekey:testserver", "nodekey:testclient", device_uid=_DEVICE_UID, name="test"))
            device_record = "written by the test"
        else:
            device_record = "written by the daemon"
        work = root / "work"
        work.mkdir()
        harness.ipc("agent.create", {"name": _AGENT, "cwd": str(work)})

        key = fake("provider-login")
        cli("provider-login", ["provider", "login", "anthropic", "--stdin", "--json"],
            stdin=key + "\n", key=key)

        key = fake("setup-token")
        cli("setup-token", ["agent", "provider", "login", "claude", "--actor", _AGENT, "--setup-token", "--json"],
            stdin=key + "\n", key=key)

        for provider, filename, document in (
            ("claude", ".credentials.json", lambda value: {"claudeAiOauth": {"accessToken": value}}),
            ("codex", "auth.json", lambda value: {"OPENAI_API_KEY": value}),
        ):
            key = fake(f"{provider}-source")
            source = side / provider / filename
            source.parent.mkdir(mode=0o700)
            source.write_text(json.dumps(document(key)), encoding="utf-8")
            source.chmod(0o600)
            cli(f"{provider}-source", ["agent", "provider", "login", provider, "--actor", _AGENT,
                                       "--source", str(source), "--force", "--json"], key=key)

        first = fake("secret-set")
        secret = ["--agent", _AGENT, "--service", "probe", "--field", "PROBE_API_KEY", "--no-validate", "--json"]
        written = cli("secret-set", ["agent", "secret", "set", *secret], stdin=first + "\n", key=first)
        listed = cli("secret-list", ["agent", "secret", "list", "--agent", _AGENT, "--json"], key=first)
        second = fake("secret-rotate")
        rotated = cli("secret-rotate", ["agent", "secret", "rotate", *secret], stdin=second + "\n", key=second)

        entry = fake("secret-grant")
        cli("secret-grant", ["agent", "secret", "grant", _AGENT, "--grant-id", "probe-grant",
                             "--source", "user-provider", "--entry-id", entry, "--field-name", "PROBE_API_KEY",
                             "--environment-name", "PROBE_API_KEY", "--revision", "1", "--json"])
        cli("secret-grants", ["agent", "secret", "ls", _AGENT, "--json"])

        key = fake("update-create")
        request = {"provider": "probe-custom", "action": "create", "secret": key, "custom": {
            "label": "probe", "baseUrl": "https://model.invalid/v1", "models": ["probe-model"], "protocol": "chat"}}
        try:
            answer = json.dumps(harness.ipc("user.provider.update", request))
        except AssertionError as error:
            answer = str(error)
        records.append({"label": "update-create", "command": "ipc user.provider.update action=create",
                        "answer": answer.replace(key, "<key>"), "keyFoundIn": _hits(root, key),
                        "keyStoreFiles": _key_store_files(root)})

        key = fake("direct-login")
        (side / "request.tmp").write_text(json.dumps({"secret": key}), encoding="utf-8")
        os.replace(side / "request.tmp", side / "request.json")
        try:
            _blocking_wait_until(lambda: (side / "result.json").exists(), timeout=45.0)
            direct.update(json.loads((side / "result.json").read_text()))
        except AssertionError as error:
            direct["error"] = f"no answer from the daemon: {error}"
    finally:
        try:
            if harness.daemon is not None:
                harness.stop_daemon()
        except Exception as error:
            print(f"stop_daemon failed: {error!r}")
        unused.close()
        bootstrap_error = side / "bootstrap-error.json"
        final = {label: _hits(root, value) for label, value in keys.items()}
        audit = []
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                audit += [line for line in path.read_bytes().decode("utf-8", "replace").splitlines()
                          if '"provider-key/' in line]
        stub_calls = stub_log.read_text(encoding="utf-8").splitlines() if stub_log.exists() else []
        print(f"\n===== probe: authority={authority} =====")
        print(json.dumps({
            "isolation": {"MAGPIE_ADDR": gateway_address, "magpie": str(stub), "stubCalls": stub_calls,
                          "HOME": harness.environment["HOME"], "gatewayReceiptExists": gateway_receipt.exists()},
            "settings": json.loads(settings_path.read_text()),
            "deviceRecord": device_record,
            "bootstrapError": bootstrap_error.read_text() if bootstrap_error.exists() else None,
        }, indent=2))
        for record in records:
            print(json.dumps(record, indent=2))
        print(json.dumps({"directLogin": direct, "providerKeySigningAudit": audit,
                          "finalKeyLocations": final, "finalKeyStoreFiles": _key_store_files(root)}, indent=2))
        exits = {record["label"]: record.get("exit") for record in records}
        print(json.dumps({"verdict": {
            "authority": authority,
            "keysFoundInKeyStore": sorted(label for label, locations in final.items() if any(
                "provider-key" in name or "provider-grant" in name for name in locations)),
            "keyStoreFilesExceptLocks": [
                name for name in _key_store_files(root) if not name.endswith(".lock")],
            "directCallStored": direct.get("stored"),
            "directCallStageAndCode": [direct.get("stage"), direct.get("code")],
            "secretSetListRotateExits": [exits.get(name) for name in ("secret-set", "secret-list", "secret-rotate")],
            "secretSetFoundIn": final.get("secret-set"),
            "secretRotateFoundIn": final.get("secret-rotate"),
        }}, indent=2))

    assert not gateway_receipt.exists()
    for record in records:
        assert not [name for name in record["keyStoreFiles"] if not name.endswith(".lock")], record["label"]
    assert not [name for name in _key_store_files(root) if not name.endswith(".lock")]
    for label, locations in final.items():
        assert not [name for name in locations if "provider-key" in name or "provider-grant" in name], (
            label, locations)

    assert written["exit"] == 0, written
    assert listed["exit"] == 0 and "PROBE_API_KEY" in listed["stdout"], listed
    assert rotated["exit"] == 0, rotated
    for label, value_record in (("secret-set", written), ("secret-rotate", rotated)):
        assert value_record["keyFoundIn"], (label, "the byte search did not find a stored value")
        assert set(value_record["keyFoundIn"]) <= _SECRET_STORE, value_record
    assert set(final["secret-set"]) <= _SECRET_STORE, final["secret-set"]
    assert final["secret-rotate"] and set(final["secret-rotate"]) <= _SECRET_STORE, final["secret-rotate"]

    assert direct.get("applicationClass") == "DaemonApplication", direct
    assert direct.get("stored") is False, direct
    if authority == "owner-keys":
        assert direct["signer"] == {"enabled": False, "hasSubject": True, "hasDeviceUid": True}, direct
        assert (direct["stage"], direct["code"]) == ("login", "USER_KEY_UNBOUND"), direct
    else:
        assert (direct["stage"], direct["code"]) == ("service_for", "PROVIDER_STORE_UNAVAILABLE"), direct
