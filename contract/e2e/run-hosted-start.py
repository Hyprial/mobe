# Decision notes (S8b, 2026-12-07, t1rd ruling A applied to the remaining runners):
# - ``agent start --json`` answers ``ok``/``accepted``/``running`` and no
#   longer echoes the actor URI (the start already failed on dev at
#   ``answer["actor"]`` before this change).  That start keeps the created
#   identity is read where the identity lives: the registry row ``agent list``
#   shows for the worker after the start.
# Decision notes (#2464, 2026-12-25):
# - An Agent in a terminal cannot use a stored model key, so Pi gets its model
#   from an isolated Magpie.  The grant of a key is no longer part of this check.
# - The daemon types one line and no message text.  The model therefore reads
#   the inbox itself and acts only on what ``harness_read`` returned.
# - ``driver`` has no program and so no session.  Its owner sends and reads for
#   it, which is the operator form the daemon asks for.
# - After a daemon restart the running Pi connects again on its own, about a
#   second later.  Until then it is offline, so the check waits for it, 30 s at most.
# - Without Pi, Magpie or the pinned hc the scenario is BLOCKED (exit 2).
"""AT03: real CLI/daemon/Pi hosted identity and restart; loopback model only.

The old home includes a retired authority that must not prevent local starts.
AT09 grants exactly the driver principal in the worker ledger so harness_send
settles through the intended send-to path rather than TARGET_NOT_AUTHORIZED.
"""
import importlib.util
import json
import re
from pathlib import Path
import socket
import sqlite3
import shutil
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("hosted_registry", ROOT / "contract/e2e/run-hosted-registry.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

if str(ROOT / "contract/e2e") not in sys.path:
    sys.path.insert(0, str(ROOT / "contract/e2e"))
from _daemon_runner import teardown_guard  # noqa: E402
from _terminal_agents import ModelPrerequisite, ScriptedModel, end_private_hc, stage_private_hc  # noqa: E402
from _workflow_agents import WorkingModel, _read_messages, _text, missing_prerequisites  # noqa: E402


def request(path, method, params, *, ok=True):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(45)
        client.connect(str(path))
        client.sendall(json.dumps({"version": 1, "id": uuid.uuid4().hex, "method": method, "params": params}).encode() + b"\n")
        data = b""
        while b"\n" not in data:
            part = client.recv(65536)
            assert part, "closed before response"
            data += part
        result = json.loads(data.split(b"\n")[0])
        assert ("error" not in result) == ok, f"{method}: {result}"
        return result["result"] if ok else result["error"]


OPERATOR = "user:host-owner"
AT03_NONCE = re.compile(r"AT03_[a-f0-9]{32}")


class RoundModel(WorkingModel):
    """After each typed line: read, ask who it is, send the round's word to the driver, then settle what it read."""

    def __init__(self):
        super().__init__()
        self.expected = self.driver = self.round_nonce = self.problem = None

    def _decide(self, body):
        messages = body.get("messages") if isinstance(body, dict) else None
        typed = [
            index for index, message in enumerate(messages or ())
            if message.get("role") == "user" and self._notice in _text(message.get("content"))
        ]
        if not typed:
            return None
        answers = [_text(message.get("content")) for message in messages[typed[-1] + 1:] if message.get("role") == "tool"]
        if not answers:
            return "harness_read", {}, ""
        found = [(item.get("messageId"), AT03_NONCE.search(str(item.get("body") or ""))) for item in _read_messages(answers[0])]
        batch = [(message_id, nonce.group()) for message_id, nonce in found if nonce is not None]
        if not any(nonce == self.round_nonce for _, nonce in batch):
            return None
        if len(answers) == 1:
            return "harness_whoami", {}, ""
        if len(answers) == 2:
            if self.expected not in answers[1]:
                self.problem = f"harness_whoami does not name {self.expected}: {answers[1]}"
                return None
            return "harness_send", {"to": self.driver, "summary": self.round_nonce, "message": self.round_nonce}, ""
        if len(answers) - 3 < len(batch):
            return "harness_ack", {"messageId": batch[len(answers) - 3][0]}, ""
        return None


class Blocked(SystemExit):
    """This machine lacks something the scenario needs; that is no result about the product."""

    def __init__(self, reason):
        print(f"RESULT BLOCKED AT03 {reason}", flush=True)
        super().__init__(2)


class HostedPiScenario(base.Scenario):
    scope = "local-owner real Pi worker, identity and restart; synthetic loopback model, L0 only"

    def run(self):
        self.env["PATH"] = "/opt/homebrew/bin:" + self.env["PATH"]
        missing = missing_prerequisites()
        if missing:
            raise Blocked("; ".join(missing))
        try:
            with RoundModel() as provider, ScriptedModel(self, provider) as model:
                self.rounds(provider, model.name)
        except ModelPrerequisite as error:
            raise Blocked(str(error)) from error

    def rounds(self, provider, model):
        requests = provider.request_bodies
        pi = shutil.which("pi", path=self.env["PATH"])
        version = subprocess.run([pi, "--version"], cwd=self.root, env=self.env,
                                 capture_output=True, text=True, check=True)
        workspace = self.root / "worker-cwd"
        subprocess.run(["git", "init", "-q", str(workspace)], env=self.env,
                       stdin=subprocess.DEVNULL, capture_output=True, check=True)
        base.write_json(self.root / "harness.json", {
            "binary": pi, "resolvedBinary": str(Path(pi).resolve()), "version": version.stdout.strip(),
            "providerUrl": provider.openai_base_url, "model": model,
            "cwd": str(workspace), "credentials": "synthetic only",
        })
        with teardown_guard(
            self.stop_agents, self.stop, lambda: end_private_hc(self),
            record=lambda detail: print(f"RESULT FAIL teardown {detail}", flush=True),
        ):
            base.seed(self.root)
            if not stage_private_hc(self):
                raise Blocked("the pinned hc is not on PATH")
            first = self.start()
            listed = self.cli("agent", "list")["agents"]
            names = {row["actor"] for row in listed}
            assert "native" in names and "hosted" not in names, names
            driver = self.cli("agent", "create", "--name", "driver")["agent"]["uri"]
            assert driver == f"agent:host-owner:host-node:{base.agent_id_for(base.token_of(self.root, 'driver'))}", driver
            created = self.cli("agent", "create", "--name", "worker")["agent"]
            worker_uri = created["uri"]
            expected = worker_uri
            provider.expected, provider.driver = worker_uri, driver
            assert created["agentId"] == base.agent_id_for(base.token_of(self.root, "worker")), created
            assert worker_uri == f"agent:host-owner:host-node:{created['agentId']}", created
            self.cli("agent", "grant", "worker", "--capability", "isolation", "--scope", "directory")
            self.cli("agent", "grant", "worker", "--capability", "send-to",
                     "--scope", json.dumps([driver]))
            # An explicit L0 record is an audit fact, not enforced isolation.
            # entity_token is deliberately absent from public CLI responses.
            with sqlite3.connect(self.root / "state/agents.sqlite3") as db:
                token = db.execute("SELECT entity_token FROM agents WHERE actor='worker'").fetchone()[0]
            assert token
            identity = (created["owner"], worker_uri, token, None)

            def check_identity(turn):
                with sqlite3.connect(self.root / "state/agents.sqlite3") as db:
                    row = db.execute("SELECT owner,uri,entity_token,hosted_by FROM agents WHERE actor='worker'").fetchone()
                assert row == identity, (row, identity)
                ps = request(self.root / "state/daemon.sock", "ps", {})
                target = next(x for x in self.cli("message", "targets")["targets"] if x["targetUri"] == expected)
                assert {"hosted", "hostedBy"}.isdisjoint(target) and target["status"] != "offline", target
                actor = next(x for x in ps["agents"] if x["uri"] == expected)
                assert {"hosted", "hostedBy"}.isdisjoint(actor) and actor["status"] != "offline", actor
                base.write_json(self.root / f"identity-{turn}.json", {"row": row, "target": target, "psAgent": actor})
            status = request(self.socket, "agent.model.status", {"name": "worker"})
            self.cli("agent", "model", "configure", "worker", "--harness", "pi", "--model", model,
                     "--binding-revision", str((status.get("binding") or {}).get("bindingRevision", 0)),
                     "--cell-revision", str(status["cell"]["revision"]), "--operation-id", "at03-worker")
            answer = self.cli("agent", "start", "pi", "--name", "worker", "--cwd", str(workspace), "--approve")
            assert answer.get("running") is True, answer
            started = next(row for row in self.cli("agent", "list")["agents"] if row.get("actor") == "worker")
            assert started["uri"] == expected, f"started worker URI differs from created worker URI: {started}"
            for turn in range(2):
                if turn:
                    self.stop()
                    second = self.start()
                    assert second["epoch"] != first["epoch"], (first, second)
                    base.write_json(self.root / "isolated-restart.json", {"before": first, "after": second})
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    agents = request(self.socket, "ps", {})["agents"]
                    if any(row["uri"] == expected and row["status"] != "offline" for row in agents):
                        break
                    time.sleep(0.2)
                check_identity(turn)
                nonce = provider.round_nonce = "AT03_" + uuid.uuid4().hex
                previous_requests = len(requests)
                self.cli(
                    "message", "send", "--from", OPERATOR, "--on-behalf-of", driver, "--to", expected,
                    "--summary", nonce, nonce,
                )
                deadline = time.monotonic() + 45
                messages = []
                while time.monotonic() < deadline:
                    result = request(self.socket, "message.pending.list", {"from": OPERATOR, "onBehalfOf": driver})
                    messages = result.get("messages", [])
                    if provider.problem or any(nonce in json.dumps(m) for m in messages):
                        break
                    time.sleep(0.2)
                base.write_json(self.root / f"received-{turn}.json", messages)
                base.write_json(self.root / "model-requests.json", requests)
                assert provider.problem is None, provider.problem
                assert nonce in json.dumps(requests[previous_requests:]), "round did not reach loopback model"
                assert any(nonce in json.dumps(m) and expected in json.dumps(m) for m in messages), messages
            self.after_rounds()

    def stop_agents(self):
        """After a failure an Agent can still run; it would keep its terminal, and so the hc, busy."""
        if self.process is not None and self.process.poll() is None:
            self.cli("agent", "stop", "--all", ok=None)

    def after_rounds(self):
        self.cli("agent", "stop", "worker")


if __name__ == "__main__":
    raise SystemExit(base.main(HostedPiScenario))
