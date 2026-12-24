#!/usr/bin/env python3
# Decisions (D4 E2E-033 model branch smoke, 2026-12-08):
# - No login, no org and no sidecar: a loopback TCP forwarder stands in for Bob's
#   service mapping. What runs for real is the Magpie under test (two isolated
#   gateways) and the recipient adapter the daemon composes, called in a child
#   with Bob's role environment, the ledger path and the guard on PATH.
# - The child imports this checkout's src first and reports which file it loaded,
#   so a shared virtual environment cannot pass another worktree off as this one.
# - The verdict is PASS, FAIL or BLOCKED (exit 0, 1, 3); the private root is
#   removed unless --keep, and the summary never carries the upstream key or the
#   recipient's management key.
"""E2E-033 model branch smoke: two isolated Magpies, a synthetic upstream, the real adapter."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path
from secrets import token_hex
from tempfile import mkdtemp
from typing import Any, Sequence

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _model_gateway_fixture import (  # noqa: E402
    GUARD_EXIT,
    MODEL,
    UPSTREAM,
    IsolatedMagpie,
    ModelPrerequisite,
    StreamWatch,
    SyntheticUpstream,
    add_local_provider,
    admin_token,
    close_all,
    files_containing,
    guard_role,
    magpie_binary,
    magpie_version,
    provider_id,
    proxy_v2_answer,
)

ORG = "group-demo"
GRANTOR = "mobe:e2e-033-smoke-alice"
SOURCE = Path(__file__).resolve().parents[2] / "src"
ADAPTER = """
import json, sys
from pathlib import Path
import mobe
from mobe.core.app.composition import build_grant_gateways
from mobe.core.edge.adapters.provider.magpie.grants import OwnedOrigin
state, org, grantor, grant_id, port = Path(sys.argv[1]), *sys.argv[2:5], sys.argv[5]
gateways = build_grant_gateways(state)
wanted = {} if port == "-" else {OwnedOrigin(org, grantor, grant_id): {"loopbackHost": "127.0.0.1", "actualPort": int(port)}}
states = gateways.reconcile(wanted, lambda origin: False)
print(json.dumps({"module": mobe.__file__, "states": [[*key, value] for key, value in states.items()]}))
"""


class Forwarder:
    """A loopback TCP forwarder standing in for the recipient's service mapping."""

    def __init__(self, target: int) -> None:
        self.target = target
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            try:
                upstream = socket.create_connection(("127.0.0.1", self.target), timeout=10)
            except OSError:
                client.close()
                continue
            upstream.settimeout(None)
            for source, sink in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(source, sink), daemon=True).start()

    @staticmethod
    def _pipe(source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for side in (source, sink):
                try:
                    side.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        self.server.close()


def role_env(root: Path) -> dict[str, str]:
    """The same layout the E2E gives each daemon: HOME is the role root."""

    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update(
        HOME=str(root), XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"),
        XDG_STATE_HOME=str(root / "local-state"), HARNESS_STATE_DIR=str(root / "state"),
    )
    for name in ("config", "cache", "local-state", "state", "state/service-grants"):
        (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    return env


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


def reconcile(env: dict[str, str], root: Path, grant_id: str, port: int | None) -> dict[str, Any]:
    child_env = {**env, "PYTHONPATH": str(SOURCE), "PYTHONDONTWRITEBYTECODE": "1"}
    completed = subprocess.run(
        [sys.executable, "-B", "-c", ADAPTER, str(root / "state"), ORG, GRANTOR, grant_id, "-" if port is None else str(port)],
        env=child_env, capture_output=True, text=True, timeout=90, check=False,
    )
    if completed.returncode != 0:
        raise AssertionError("the recipient adapter child failed")
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    if not str(Path(result["module"]).resolve()).startswith(str(SOURCE)):
        raise AssertionError("the adapter child imported mobe from another checkout")
    return result


def smoke(root: Path, binary: str, checks: dict[str, Any], protected: set[str]) -> None:
    upstream = SyntheticUpstream()
    protected.add(upstream.key)
    magpies: dict[str, IsolatedMagpie] = {}
    forwarder: Forwarder | None = None
    try:
        envs = {}
        for role in ("a", "b"):
            envs[role] = role_env(root / role)
            guard_role(envs[role], root / role, binary, free_port())
        refused = subprocess.run(
            ["magpie", "daemon", "status"], env=envs["b"], capture_output=True, timeout=20, check=False
        ).returncode
        checks["guardRefusesDaemonCommands"] = refused == GUARD_EXIT
        checks["magpieVersion"] = magpie_version(binary, envs["a"])
        for role in ("a", "b"):
            magpies[role] = IsolatedMagpie(binary, envs[role], root / role / "magpie-serve.log")
            checks[f"gateway-{role}"] = magpies[role].start()
        alice, bob = magpies["a"], magpies["b"]
        add_local_provider(alice, upstream.url, upstream.key)
        nonce = token_hex(8)
        checks["aliceLocalTurn"] = alice.chat(f"{UPSTREAM}/{MODEL}", nonce) == (200, f"e2e-033:{nonce}")
        checks["proxyV2AnswerFromAliceMagpie"] = proxy_v2_answer(alice.port)
        forwarder = Forwarder(alice.port)
        bob.behind = alice
        grant_id = "sg." + "a" * 26
        ident = provider_id(ORG, GRANTOR, grant_id)
        bob.expect(ident, forwarder.port)
        applied = reconcile(envs["b"], root / "b", grant_id, forwarder.port)
        checks["applyStates"] = [row[3] for row in applied["states"]]
        token = admin_token(root / "b")
        protected.add(token)
        provider = bob.providers(token).get(ident) or {}
        checks["providerShape"] = {
            "nameIsId": provider.get("name") == ident,
            "chatIsMapping": provider.get("chat") == f"http://127.0.0.1:{forwarder.port}/v1",
            "noKey": not provider.get("keyList"),
            "noPreset": provider.get("preset") == "",
        }
        model = f"{ident}/{UPSTREAM}/{MODEL}"
        checks["bobListsGrantedModel"] = model in bob.models()
        nonce = token_hex(8)
        status, content = bob.chat(model, nonce)
        posts = [call for call in upstream.calls if call["method"] == "POST"]
        checks["bobTurnThroughAlice"] = (
            status == 200 and content == f"e2e-033:{nonce}" and bool(posts)
            and posts[-1]["model"] == MODEL and posts[-1]["authorized"] is True
        )
        fast = StreamWatch(bob, model, "fast")
        fast.join(30)
        checks["bobStreamOutcome"] = fast.outcome
        ledger = root / "b" / "state" / "service-grants" / "gateway-ledger.json"
        checks["ledger"] = {
            "mode": oct(stat.S_IMODE(ledger.stat().st_mode)),
            "recordsOrigin": [ORG, GRANTOR, grant_id] in json.loads(ledger.read_text(encoding="utf-8"))["owned"],
        }
        checks["upstreamKeyFiles"] = {
            "a-outside-magpie-config": files_containing(root / "a", upstream.key, exclude=(root / "a" / "config" / "magpie",)),
            "b-anywhere": files_containing(root / "b", upstream.key),
        }
        held = StreamWatch(bob, model, f"slow:{token_hex(4)}")
        withdrawn = reconcile(envs["b"], root / "b", grant_id, None)
        checks["withdrawStates"] = [row[3] for row in withdrawn["states"]]
        checks["providerGone"] = ident not in bob.providers(token)
        checks["modelUnlisted"] = model not in bob.models()
        checks["freshTurnAfterWithdrawStatus"] = bob.chat(model, "after-withdraw", timeout=15)[0]
        checks["ledgerReleased"] = json.loads(ledger.read_text(encoding="utf-8"))["owned"] == []
        held.join(40)
        checks["heldStreamAfterWithdraw"] = {"outcome": held.outcome, "chunks": held.chunks, "judgement": "recorded only"}
        checks["unexpectedHosts"] = sorted({host for item in magpies.values() for host in item.unexpected_hosts()})
        checks["adapterModule"] = "this checkout"
    finally:
        closers = {f"magpie-{role}": magpie.stop for role, magpie in magpies.items()}
        if forwarder is not None:
            closers["forwarder"] = forwarder.close
        closers["upstream"] = upstream.close
        checks["cleanupFailed"] = close_all(closers)


def verdict(checks: dict[str, Any]) -> str:
    shape = checks.get("providerShape", {})
    passed = (
        checks.get("guardRefusesDaemonCommands") is True
        and checks.get("aliceLocalTurn") is True
        and checks.get("applyStates") == ["ready"]
        and bool(shape) and all(shape.values())
        and checks.get("bobListsGrantedModel") is True
        and checks.get("bobTurnThroughAlice") is True
        and checks.get("bobStreamOutcome") == "completed"
        and checks.get("ledger") == {"mode": "0o600", "recordsOrigin": True}
        and not any(checks.get("upstreamKeyFiles", {"missing": ["unchecked"]}).values())
        and checks.get("withdrawStates") == ["removed"]
        and checks.get("providerGone") is True
        and checks.get("modelUnlisted") is True
        and checks.get("freshTurnAfterWithdrawStatus") != 200
        and checks.get("ledgerReleased") is True
        and checks.get("unexpectedHosts") == []
        and checks.get("cleanupFailed") == []
    )
    return "PASS" if passed else "FAIL"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="Keep the private root for inspection.")
    args = parser.parse_args(argv)
    checks: dict[str, Any] = {"scenario": "E2E-033-model-smoke"}
    protected: set[str] = set()
    root = None
    try:
        binary = magpie_binary()
        root = Path(mkdtemp(prefix="mobe-033-model-smoke-"))
        smoke(root, binary, checks, protected)
        result = verdict(checks)
    except ModelPrerequisite as error:
        checks["blocked"] = str(error)
        result = "BLOCKED"
    except (AssertionError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        checks["error"] = type(error).__name__ + (f": {error}" if isinstance(error, AssertionError) else "")
        result = "FAIL"
    finally:
        if root is not None and not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    checks["result"] = result
    payload = json.dumps(checks, indent=2, sort_keys=True)
    if any(value and value in payload for value in protected):
        payload = json.dumps({"scenario": checks["scenario"], "result": "FAIL", "error": "summary held a protected value"})
        result = "FAIL"
    print(payload, flush=True)
    if root is not None and args.keep:
        print(f"RESULT info E2E-033-model-smoke private root kept at {root}", flush=True)
    print(f"RESULT {result} E2E-033-model-smoke", flush=True)
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 3}[result]


if __name__ == "__main__":
    raise SystemExit(main())
