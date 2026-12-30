"""Private scenario implementation; the entry owns configuration and patch seams.

The explicit live entry mapping avoids a second cache or copied runtime state.
These helpers do not start any scenario during import.
"""
from __future__ import annotations
from typing import Any
def run_cli(_entry: dict[str, Any], /, daemon, *args, timeout):
    try:
        completed = _entry['subprocess'].run(
            [str(daemon.executable), *args],
            env=daemon.env,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except _entry['subprocess'].TimeoutExpired as error:
        return 124, None, f"command timed out after {error.timeout}s"
    value: dict[str, Any] | None = None
    try:
        decoded = _entry['json'].loads(completed.stdout)
    except _entry['json'].JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict):
        value = decoded
    diagnostic = completed.stderr or completed.stdout or "no diagnostic output"
    return completed.returncode, value, diagnostic[-4000:]


def start_failure_status(_entry: dict[str, Any], /, diagnostic):
    """Separate missing live prerequisites from Python/CLI contract failures."""

    lowered = diagnostic.lower()
    blocked_markers = (
        "not logged in",
        "authentication",
        "api key",
        "credential",
        "operation not permitted",
        "permission denied",
        "network is unreachable",
        "connection refused",
        "timed out",
    )
    return "BLOCKED" if any(item in lowered for item in blocked_markers) else "FAIL"


def daemon_ipc_response(_entry: dict[str, Any], /, root, method, params):
    """One request over the isolated daemon's own socket (never production's).

    This exposes both success and typed-error frames.  The success wrapper is
    used for ``message.pending.list``; E2E-013 also inspects one intentional
    ``message.reply`` failure to pin the text-only harness_reply boundary.
    """

    frame = {
        "version": 1,
        "id": str(_entry['uuid4']()),
        "method": method,
        "params": params,
    }
    client = _entry['socket'].socket(_entry['socket'].AF_UNIX, _entry['socket'].SOCK_STREAM)
    client.settimeout(15)
    try:
        client.connect(str(root / "state" / "daemon.sock"))
        client.sendall(_entry['json'].dumps(frame, separators=(",", ":")).encode() + b"\n")
        buffer = bytearray()
        while b"\n" not in buffer:
            chunk = client.recv(64 * 1024)
            if not chunk:
                raise AssertionError("daemon disconnected during IPC read")
            buffer.extend(chunk)
    finally:
        client.close()
    response = _entry['json'].loads(buffer.partition(b"\n")[0])
    if not isinstance(response, dict):
        raise AssertionError("daemon IPC returned a non-object")
    return response


def daemon_ipc(_entry: dict[str, Any], /, root, method, params):
    response = _entry['daemon_ipc_response'](root, method, params)
    failure = response.get("error")
    if isinstance(failure, dict):
        raise AssertionError(
            f"daemon IPC {method} failed: {failure.get('message')}"
        )
    result = response.get("result")
    if not isinstance(result, dict):
        raise AssertionError(f"daemon IPC {method} returned no result")
    return result


def pending_for(_entry: dict[str, Any], /, root, actor):
    value = _entry['daemon_ipc'](root, "message.pending.list", {"actor": actor})
    messages = value.get("messages")
    return [item for item in messages if isinstance(item, dict)] if isinstance(
        messages, list
    ) else []


def wait_running(_entry: dict[str, Any], /, daemon, harness, name, timeout):
    """Wait until the daemon reports the Agent's program as running, and return that row."""

    return daemon.wait(
        lambda: _entry['connector_row'](daemon, harness, name),
        lambda row: row.get("running") is True and isinstance(row.get("pid"), int),
        timeout=timeout,
    )


def process_command(_entry: dict[str, Any], /, pid):
    """The live command line of ``pid``, or None when the pid is dead."""

    completed = _entry['subprocess'].run(
        ["ps", "-o", "command=", "-p", str(pid)],
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if completed.returncode != 0:
        return None
    command = completed.stdout.strip()
    return command or None


def program_cwd(_entry: dict[str, Any], /, daemon, harness, name):
    """The program's process and its folder, guarded against a process number that changed owner (run 971).

    The number comes from the daemon moments before lsof runs. A program can exit
    in between and the system can give its number to an unrelated process. The
    daemon is asked again afterwards: only the same running number makes the answer
    count. Anything else means that the PROBE lost its subject (BLOCKED through
    ProbeObservationError), never that the program ran in the wrong folder (FAIL).
    """

    pid = _entry['connector_row'](daemon, harness, name).get("pid")
    if not isinstance(pid, int) or _entry['process_command'](pid) is None:
        raise _entry['ProbeObservationError'](f"program pid={pid} exited before the cwd probe ran")
    try:
        cwd = _entry['process_cwd'](pid)
    except AssertionError as error:
        raise _entry['ProbeObservationError'](f"lsof could not read the cwd of pid={pid}: {error}") from error
    after = _entry['connector_row'](daemon, harness, name)
    if after.get("running") is not True or after.get("pid") != pid:
        raise _entry['ProbeObservationError'](f"the program changed while its cwd was read: {pid} -> {after.get('pid')}")
    return pid, cwd


def process_cwd(_entry: dict[str, Any], /, pid):
    """The OS-level working directory of ``pid`` via lsof (macOS has no /proc)."""

    completed = _entry['subprocess'].run(
        ["lsof", "-w", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    for line in completed.stdout.splitlines():
        if line.startswith("n"):
            return _entry['Path'](line[1:])
    raise AssertionError(
        f"lsof exposed no cwd for pid {pid} "
        f"(exit={completed.returncode}): {completed.stderr.strip()[-300:]}"
    )


def agent_record(_entry: dict[str, Any], /, daemon, name):
    value = daemon.command("agent", "list", "--json")
    agents = value.get("agents")
    if not isinstance(agents, list):
        raise AssertionError(f"agent list returned no agents array: {value}")
    matches = [
        item
        for item in agents
        if isinstance(item, dict) and item.get("actor") == name
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"expected exactly one agent record named {name!r}, found {len(matches)}"
        )
    return matches[0]


def target_status(_entry: dict[str, Any], /, daemon, uri):
    row = _entry['target_row'](daemon, uri)
    return row.get("status") if isinstance(row, dict) else None


def target_row(_entry: dict[str, Any], /, daemon, uri):
    value = daemon.command("message", "targets", "--json")
    targets = value.get("targets", [])
    if not isinstance(targets, list):
        return None
    row = next(
        (
            item
            for item in targets
            if isinstance(item, dict) and item.get("targetUri") == uri
        ),
        None,
    )
    return row if isinstance(row, dict) else None


def desired_entry(_entry: dict[str, Any], /, root, harness, name):
    document = _entry['desired_state_document'](root)
    providers = document.get("providers", [])
    matches = [
        item
        for item in providers
        if isinstance(item, dict)
        and item.get("provider") == harness
        and item.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"expected one desired {harness}:{name} entry, found {len(matches)}"
        )
    return matches[0]


def desired_absent(_entry: dict[str, Any], /, root, harness, name):
    """True when schema-v1 desired state carries no entry for this worker."""


    document = _entry['desired_state_document'](root)
    providers = document.get("providers", [])
    return not any(
        isinstance(item, dict)
        and item.get("provider") == harness
        and item.get("name") == name
        for item in providers
    )


def assert_desired_exact(_entry: dict[str, Any], /, root, *, harness, name, nickname, cwd, args, model):
    persisted = _entry['desired_entry'](root, harness, name)
    expected = {
        "provider": harness,
        "name": name,
        "nickname": nickname,
        "cwd": str(cwd.resolve()),
        "headless": False,
        "ownership": "managed",
        "args": list(args),
        "modelProvider": None,
        "model": model,
        "status": None,
    }
    mismatches = {
        key: {"expected": value, "actual": persisted.get(key)}
        for key, value in expected.items()
        if persisted.get(key) != value
    }
    if mismatches or not isinstance(persisted.get("modelBinding"), dict):
        raise AssertionError(f"desired-state mismatch: {mismatches}, binding={persisted.get('modelBinding')!r}")


def roundtrip(_entry: dict[str, Any], /, daemon, root, *, to, prompt, conversation, timeout):
    """Send one probe, await the correlated reply, ack it, return its text."""

    sent = daemon.command(
        "message",
        "send",
        "--from",
        _entry['DRIVER'],
        "--to",
        to,
        "--conversation",
        conversation,
        "--summary",
        prompt,
        prompt,
        "--json",
    )
    if sent.get("ok") is not True or not isinstance(sent.get("messageId"), str):
        raise AssertionError(f"send was not accepted: {sent}")
    request_id = sent["messageId"]

    def probe() -> dict[str, Any] | None:
        return next(
            (
                item
                for item in _entry['pending_for'](root, _entry['DRIVER'])
                if item.get("conversationId") == conversation
                and item.get("messageId") != request_id
            ),
            None,
        )

    reply = daemon.wait(probe, lambda found: found is not None, timeout=timeout)
    assert reply is not None
    ack = daemon.command(
        "message", "ack", "--from", _entry['DRIVER'], str(reply["messageId"]), "--json"
    )
    if ack.get("acknowledged") is not True:
        raise AssertionError(f"reply acknowledgement failed: {ack}")
    text = reply.get("summary")
    return text if isinstance(text, str) else ""
