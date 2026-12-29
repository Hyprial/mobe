# Decisions (D4 E2E-033 model branch, 2026-12-08):
# - The Magpie under test is named by MOBE_E2E_MAGPIE and never looked up on
#   PATH, so a run cannot reach the user's own Magpie by accident. Every role
#   runs it with the role's own HOME and XDG_CONFIG_HOME, a pinned loopback
#   MAGPIE_ADDR, and statistics and account discovery off before its first start.
# - The daemon reaches Magpie through a guard named `magpie` that passes only
#   `gateway-key`: an offline gateway makes the adapter ask `magpie daemon …`,
#   which would install or start a service in the real user service manager.
# - The upstream is synthetic: an OpenAI-compatible loopback server whose key is
#   random per run and protected in the evidence. It records whether each call
#   carried that key, never the key itself.
# - The upstream's provider name must be no Magpie preset: adding a preset keeps
#   the vendor's other addresses (only url= is replaced) and asks the vendor at
#   once. The name is looked up in `magpie presets` of the Magpie under test
#   before the add; the list counts as read only with several known names in it.
# - IsolatedMagpie.chat and StreamWatch are the only two ways this fixture sends
#   a prompt. Before each send they read providers.json: every expected id and no
#   other, no id twice, no preset, no redirect field, loopback addresses on the
#   port the scenario said it expects, and no other host noted by the proxy; Bob's
#   send checks Alice's too. An expected provider may be missing only after the
#   scenario said its grant was withdrawn or expired, so never on Alice's side.
#   A managed provider whose management listing differs from the grant in name,
#   address, key or preset ends the sends too. After one refusal that instance
#   never sends again. The other requests (GET /, /v1/models, the management list,
#   the PROXY v2 probe) carry no prompt. The expected ports never come from the
#   file being checked. The file reads the same in 0.1.5692, 0.1.6098 and 0.1.7042.
# - Not covered: the groups and searches sections of providers.json; the website,
#   keysUrl and iconUrl links; an address written without a scheme in a field
#   the check does not name; a change between the check and Magpie's own read;
#   what the daemon or a harness sends by itself.
# - Only the OpenAI address is set, because the stand-in speaks only that. Magpie
#   translates other request forms for a custom provider with no address for them.
# - The refusing loopback proxy is only an extra: it covers the Magpie processes
#   this fixture runs, and only requests that honour proxy variables, so it does
#   not keep everything on this machine. It notes each host; models.dev and
#   usemagpie.ai are Magpie's own background reads.
# - The model-gateway exposure uses --proxy-protocol none: Magpie answers 400 to a
#   connection that starts with a PROXY v2 header (KP-223), and the probe here
#   records that answer instead of assuming it.
"""Isolated Magpie gateways and a synthetic model upstream for E2E-033's model branch."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shlex
import signal
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from typing import Any, Callable, Collection, Mapping
from urllib.parse import urlsplit

MAGPIE_ENV = "MOBE_E2E_MAGPIE"
MODEL = "e2e-model"
UPSTREAM = "mobe-e2e-local"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
BACKGROUND_HOSTS = frozenset({"models.dev", "usemagpie.ai"})
_ADDRESS_FIELDS = ("chat", "responses", "anthropic", "gemini", "decide")
_REDIRECT_FIELDS = ("proxy", "resolve", "addresses", "socket")
_LINK_FIELDS = frozenset({"website", "keysUrl", "iconUrl"})
KNOWN_PRESETS = frozenset({"anthropic", "deepseek", "openai", "openrouter", "synthetic"})
GUARD_EXIT = 97
SLOW_CHUNKS = 40
SLOW_INTERVAL = 0.5
_PROXY_V2_SIGNATURE = b"\r\n\r\n\x00\r\nQUIT\n"


class ModelPrerequisite(RuntimeError):
    """An authored prerequisite message safe to include in evidence."""


class UnsafeProvider(AssertionError):
    """A model provider that might send outside this host; raised before it is used."""


def preset_ids(listed: subprocess.CompletedProcess[str]) -> frozenset[str]:
    """The ids `magpie presets` offers to add; unreadable unless the known ones are among them."""

    ids = frozenset(re.findall(r"magpie provider add ([a-z0-9][a-z0-9._-]*)", listed.stdout))
    if listed.returncode != 0 or not KNOWN_PRESETS <= ids:
        raise UnsafeProvider("the Magpie under test did not list its presets")
    return ids


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return [text for item in items for text in _strings(item)]


def _reaches_only(url: Any, port: int | None, hosts: Collection[str]) -> bool:
    if not isinstance(url, str) or any(char.isspace() or char in "@\\" for char in url):
        return False
    try:
        parts = urlsplit(url)
        named = parts.port
    except ValueError:
        return False
    local = parts.hostname in LOOPBACK_HOSTS and port is not None and named == port
    return parts.scheme in ("http", "https") and (local or parts.hostname in hosts)


def require_local_providers(
    config_home: Path | str, presets: Collection[str], ports: Mapping[str, int | None], *,
    allowed_hosts: Mapping[str, Collection[str]] | None = None, absent: Collection[str] = (),
) -> None:
    """Stop unless every provider Magpie stores is expected and reaches only what is expected.

    ``ports`` maps a provider id to the loopback port it may reach, or None for no
    loopback address; ``allowed_hosts`` adds other hosts per id. Every expected
    id must be stored unless ``absent`` names it.
    """

    try:
        stored = Path(config_home) / "magpie" / "providers.json"
        rows = json.loads(stored.read_text(encoding="utf-8"))["providers"]
        rows = [] if rows is None else rows
        if not isinstance(rows, list):
            raise TypeError
        named = {row["id"]: row for row in rows}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise UnsafeProvider("the stored provider configuration could not be read") from None
    if len(named) != len(rows):
        raise UnsafeProvider("a provider id is stored twice")
    if not set(named) <= set(ports) or not set(ports) - set(named) <= set(absent):
        raise UnsafeProvider("the stored providers are not the expected ones")
    for name, row in named.items():
        hosts = (allowed_hosts or {}).get(name, ())
        if name in presets or row.get("preset"):
            raise UnsafeProvider(f"provider {name} is a Magpie preset")
        if any(row.get(field) for field in _REDIRECT_FIELDS):
            raise UnsafeProvider(f"provider {name} redirects its connections")
        addresses = [row[field] for field in _ADDRESS_FIELDS if row.get(field)]
        links = [
            text for key, value in row.items() if key not in _LINK_FIELDS
            for text in _strings(value) if "://" in text
        ]
        if not addresses or not all(_reaches_only(url, ports[name], hosts) for url in addresses + links):
            raise UnsafeProvider(f"provider {name} has an address that is not expected")


def check_provider_shape(magpie: "IsolatedMagpie", provider: Mapping[str, Any], ident: str, port: int) -> dict[str, bool]:
    """Compare the managed provider Magpie lists with the grant; a mismatch ends this instance's sends."""

    checks = {
        "nameIsId": provider.get("name") == ident,
        "chatIsMapping": provider.get("chat") == f"http://127.0.0.1:{port}/v1",
        "noKey": not provider.get("keyList"),
        "noPreset": provider.get("preset") == "",
    }
    if not all(checks.values()):
        magpie.refuse("the managed provider does not match the grant")
    return checks


def add_local_provider(magpie: "IsolatedMagpie", url: str, key: str) -> None:
    """Add the synthetic upstream, checked before the add and again after it."""

    presets = preset_ids(magpie.cli("presets"))
    if UPSTREAM in presets:
        raise UnsafeProvider(f"provider {UPSTREAM} is a Magpie preset")
    added = magpie.cli("provider", "add", UPSTREAM, f"url={url}", f"key={key}", f"models={MODEL}")
    if added.returncode != 0:
        raise UnsafeProvider("the Magpie under test did not add the synthetic upstream")
    port = urlsplit(url).port
    require_local_providers(magpie.env["XDG_CONFIG_HOME"], presets, {UPSTREAM: port})
    magpie.presets = presets
    magpie.expect(UPSTREAM, port)


def close_all(closers: Mapping[str, Callable[[], object]]) -> list[str]:
    """Run every closer and name those that raised."""

    failed = []
    for name, closer in closers.items():
        try:
            closer()
        except Exception:
            failed.append(name)
    return failed


class RefusingProxy:
    """A loopback proxy that notes every host asked for and refuses it."""

    def __init__(self) -> None:
        self.hosts: set[str] = set()
        hosts = self.hosts

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return None

            def _refuse(self) -> None:
                target = f"//{self.path}" if self.command == "CONNECT" else self.path
                hosts.add(urlsplit(target).hostname or "unreadable")
                self.send_error(403)

            do_CONNECT = do_GET = do_HEAD = do_POST = do_PUT = _refuse

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def magpie_binary() -> str:
    value = os.environ.get(MAGPIE_ENV, "").strip()
    if not value or not Path(value).is_file() or not os.access(value, os.X_OK):
        raise ModelPrerequisite(f"missing executable: {MAGPIE_ENV}")
    return str(Path(value).resolve())


def magpie_version(binary: str, env: dict[str, str]) -> str:
    completed = subprocess.run(
        [binary, "--version"], env=env, capture_output=True, text=True, timeout=20, check=False
    )
    words = completed.stdout.split()
    if completed.returncode != 0 or len(words) != 2 or words[0] != "magpie":
        raise ModelPrerequisite("the Magpie under test did not report its version")
    return words[1]


def provider_id(org: str, grantor: str, grant_id: str) -> str:
    """The documented derivation, computed here independently of the product."""

    return "mobe-grant-" + hashlib.sha256(json.dumps([org, grantor, grant_id]).encode()).hexdigest()[:24]


def guard_role(env: dict[str, str], root: Path, binary: str, port: int) -> None:
    """Pin a role's Magpie and put the guard first on its PATH, before anything runs."""

    config = Path(env["XDG_CONFIG_HOME"]) / "magpie"
    config.mkdir(mode=0o700, parents=True, exist_ok=True)
    (config / "settings.json").write_text('{"noStats": true}\n', encoding="utf-8")
    guard = root / "magpie-guard"
    guard.mkdir(mode=0o700, exist_ok=True)
    script = guard / "magpie"
    script.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = gateway-key ]; then exec {shlex.quote(binary)} "$@"; fi\n'
        'echo "e2e guard: magpie $1 refused" >&2\n'
        f"exit {GUARD_EXIT}\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    env.update(
        PATH=f"{guard}{os.pathsep}{env.get('PATH', '')}",
        MAGPIE_ADDR=f"127.0.0.1:{port}",
        MAGPIE_NO_STATS="1",
        MAGPIE_NO_ACCOUNTS="1",
        MAGPIE_NO_HANDOVER="1",
        NO_COLOR="1",
    )


def _request(
    port: int, method: str, path: str, body: dict[str, Any] | None = None, *,
    token: str | None = None, timeout: float = 30,
) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    payload = None if body is None else json.dumps(body).encode()
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, payload, headers)
        response = connection.getresponse()
        return response.status, response.read(1 << 20)
    finally:
        connection.close()


def _json(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


class SyntheticUpstream:
    """An OpenAI-compatible loopback model whose answers prove which prompt reached it."""

    def __init__(self) -> None:
        self.key = token_urlsafe(32)
        self.calls: list[dict[str, Any]] = []
        self.before_answer: Callable[[str], None] | None = None
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return None

            def _note(self, body: dict[str, Any]) -> None:
                upstream.calls.append({
                    "method": self.command,
                    "path": self.path,
                    "model": body.get("model"),
                    "stream": body.get("stream") is True,
                    "authorized": self.headers.get("Authorization") == f"Bearer {upstream.key}",
                })

            def _send(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._note({})
                if self.path.rstrip("/").endswith("/models"):
                    self._send(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = _json(self.rfile.read(length))
                self._note(body)
                messages = body.get("messages")
                prompt = messages[-1].get("content") if isinstance(messages, list) and messages and isinstance(messages[-1], dict) else None
                observer = upstream.before_answer
                if observer is not None and isinstance(prompt, str):
                    observer(prompt)
                answer = f"e2e-033:{prompt}"
                if body.get("stream") is not True:
                    self._send(200, {
                        "id": "e2e", "object": "chat.completion", "created": 0, "model": body.get("model"),
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    })
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                count = SLOW_CHUNKS if isinstance(prompt, str) and prompt.startswith("slow:") else 2
                try:
                    for index in range(count):
                        chunk = {
                            "id": "e2e", "object": "chat.completion.chunk", "created": 0, "model": body.get("model"),
                            "choices": [{"index": 0, "delta": {"content": f"{answer}#{index};"}, "finish_reason": None}],
                        }
                        self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                        self.wfile.flush()
                        if count == SLOW_CHUNKS:
                            time.sleep(SLOW_INTERVAL)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except OSError:
                    return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)


class StreamWatch:
    """Read one streaming chat in the background and report how it ended."""

    def __init__(self, magpie: "IsolatedMagpie", model: str, prompt: str) -> None:
        magpie.require_safe()
        port = magpie.port
        self.chunks = 0
        self.outcome = "open"
        self.ended_at: float | None = None
        self._thread = threading.Thread(target=self._read, args=(port, model, prompt), daemon=True)
        self._thread.start()

    def _read(self, port: int, model: str, prompt: str) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=SLOW_CHUNKS * SLOW_INTERVAL + 30)
        try:
            body = json.dumps({"model": model, "stream": True, "messages": [{"role": "user", "content": prompt}]})
            connection.request("POST", "/v1/chat/completions", body.encode(), {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                self.outcome = f"status-{response.status}"
                return
            while True:
                line = response.readline()
                if not line:
                    self.outcome = "closed-before-done"
                    return
                if line.startswith(b"data: [DONE]"):
                    self.outcome = "completed"
                    return
                if line.startswith(b"data: "):
                    self.chunks += 1
        except (OSError, http.client.HTTPException):
            self.outcome = "connection-error"
        finally:
            self.ended_at = time.monotonic()
            connection.close()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)


class IsolatedMagpie:
    """One `magpie serve` under a role's own HOME, reached only at its pinned address."""

    def __init__(self, binary: str, env: dict[str, str], log: Path, *, proxy: bool = True) -> None:
        self.binary = binary
        self.env = dict(env)
        self.proxy = RefusingProxy() if proxy else None
        if self.proxy is not None:
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                self.env[name] = self.env[name.lower()] = self.proxy.url
            self.env["NO_PROXY"] = self.env["no_proxy"] = "127.0.0.1,localhost,::1"
        self.port = int(self.env["MAGPIE_ADDR"].rsplit(":", 1)[1])
        self.log = log
        self.process: subprocess.Popen[bytes] | None = None
        self.pid: int | None = None
        self.presets: frozenset[str] | None = None
        self.ports: dict[str, int | None] = {}
        self.absent: set[str] = set()
        self.behind: IsolatedMagpie | None = None
        self.refusal: str | None = None

    def expect(self, name: str, port: int) -> None:
        """Say which loopback port ``name`` may reach, from the scenario's own facts."""

        self.ports[name] = port

    def allow_absent(self, name: str) -> None:
        """Say that ``name`` may now be missing: its grant was withdrawn or has expired."""

        self.absent.add(name)

    def refuse(self, reason: str) -> None:
        """Never send a prompt from this instance again; the first reason is kept."""

        if self.refusal is None:
            self.refusal = reason

    def require_safe(self) -> None:
        """Raise unless a prompt sent now stays local; one refusal is final."""

        if self.refusal is None:
            try:
                if not self.ports:
                    raise UnsafeProvider("no provider is expected yet")
                if self.presets is None:
                    self.presets = preset_ids(self.cli("presets"))
                require_local_providers(self.env["XDG_CONFIG_HOME"], self.presets, self.ports, absent=self.absent)
                asked = self.unexpected_hosts()
                if asked:
                    raise UnsafeProvider("Magpie asked for another host: " + ", ".join(asked))
                if self.behind is not None:
                    self.behind.require_safe()
            except UnsafeProvider as error:
                self.refuse(str(error))
            except Exception:
                self.refuse("the provider check could not run")
        if self.refusal is not None:
            raise UnsafeProvider(self.refusal)

    def unexpected_hosts(self) -> list[str]:
        """Hosts asked of the proxy beyond Magpie's own background reads."""

        return [] if self.proxy is None else sorted(set(self.proxy.hosts) - BACKGROUND_HOSTS)

    def start(self, timeout: float = 30) -> dict[str, Any]:
        with self.log.open("ab") as output:
            self.process = subprocess.Popen(
                [self.binary, "serve"], env=self.env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            )
        receipt = Path(self.env["XDG_CONFIG_HOME"]) / "magpie" / "gateway.json"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise ModelPrerequisite("the isolated Magpie exited during startup")
            try:
                status, data = _request(self.port, "GET", "/", timeout=2)
                written = json.loads(receipt.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.1)
                continue
            served = _json(data)
            if (
                status == 200 and served.get("name") == "magpie" and type(served.get("pid")) is int
                and written.get("addr") == self.env["MAGPIE_ADDR"] and written.get("pid") == served["pid"]
            ):
                self.pid = served["pid"]
                return {"version": served.get("version"), "receiptMatchesPinnedAddress": True}
            time.sleep(0.1)
        raise ModelPrerequisite("the isolated Magpie did not write its receipt at the pinned address")

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, *args], env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=30, check=False,
        )

    def models(self) -> list[str]:
        status, data = _request(self.port, "GET", "/v1/models")
        rows = _json(data).get("data") if status == 200 else None
        return [row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)] if isinstance(rows, list) else []

    def chat(self, model: str, prompt: str, timeout: float = 30) -> tuple[int, str | None]:
        status, text, _ = self.chat_detail(model, prompt, timeout)
        return status, text

    def chat_detail(self, model: str, prompt: str, timeout: float = 30) -> tuple[int, str | None, Any]:
        """Preserve the structured refusal for callers that need to distinguish a missing model from an outage."""
        self.require_safe()
        try:
            status, data = _request(
                self.port, "POST", "/v1/chat/completions",
                {"model": model, "messages": [{"role": "user", "content": prompt}]}, timeout=timeout,
            )
        except (OSError, http.client.HTTPException):
            return 0, None, None
        payload = _json(data)
        if status != 200:
            return status, None, payload.get("error")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return status, None, None
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        return status, content if isinstance(content, str) else None, None

    def providers(self, token: str) -> dict[str, dict[str, Any]]:
        status, data = _request(self.port, "GET", "/v1/magpie/admin/providers", token=token)
        rows = _json(data).get("providers") if status == 200 else None
        if not isinstance(rows, list):
            raise ModelPrerequisite("the isolated Magpie did not list its providers")
        return {row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)}

    def stop(self, timeout: float = 15) -> bool:
        process = self.process
        try:
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=timeout)
                except ProcessLookupError:
                    process.wait(timeout=timeout)
            self.process = None
        finally:
            if self.proxy is not None:
                self.proxy.close()
        return True


def proxy_v2_answer(port: int) -> str:
    """Send one HTTP request behind a PROXY v2 header and report the status line's code."""

    address = struct.pack("!4s4sHH", bytes([127, 0, 0, 1]), bytes([127, 0, 0, 1]), 40000, port)
    header = _PROXY_V2_SIGNATURE + bytes([0x21, 0x11]) + struct.pack("!H", len(address)) + address
    with socket.create_connection(("127.0.0.1", port), timeout=10) as stream:
        stream.sendall(header + b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        data = b""
        try:
            while b"\r\n" not in data:
                chunk = stream.recv(4096)
                if not chunk:
                    break
                data += chunk
        except OSError:
            return "connection-error"
    words = data.split(b"\r\n", 1)[0].split()
    return words[1].decode("ascii", "replace") if len(words) >= 2 and words[0].startswith(b"HTTP/") else "no-http-answer"


def files_containing(root: Path, value: str, *, exclude: tuple[Path, ...] = ()) -> list[str]:
    """Relative paths of regular files under ``root`` that hold ``value``, outside ``exclude``."""

    needle = value.encode()
    found = []
    for path in sorted(root.rglob("*")):
        if any(path == skip or skip in path.parents for skip in exclude):
            continue
        try:
            if path.is_file() and not path.is_symlink() and needle in path.read_bytes():
                found.append(str(path.relative_to(root)))
        except OSError:
            found.append(f"unreadable:{path.relative_to(root)}")
    return found


def gateway_states(daemon: Any, org: str, grantor: str, grant_id: str) -> list[str]:
    """The `service.grant.gateway.state` values one origin logged, in order."""

    path = daemon.root / "state" / "logs" / "daemon.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    states = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(row, dict) and row.get("event") == "service.grant.gateway.state"
            and (row.get("org"), row.get("grantor"), row.get("grantId")) == (org, grantor, grant_id)
            and isinstance(row.get("state"), str)
        ):
            states.append(row["state"])
    return states


def admin_token(daemon_root: Path) -> str:
    """The management key the recipient daemon bootstrapped in its own private state."""

    record = json.loads((daemon_root / "state" / "model-provider" / "admin.json").read_text(encoding="utf-8"))
    secret = record.get("secret") if isinstance(record, dict) else None
    if not isinstance(secret, str) or record.get("phase") != "active":
        raise ModelPrerequisite("the recipient daemon has no active Magpie management key")
    return secret
