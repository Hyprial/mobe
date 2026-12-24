#!/usr/bin/python3 -I
"""A gate in front of every real program, and the proof that hc's terminals stay inside the closed sandbox.

hc can start terminals through a system service, outside the sandbox that started hc.  So the check runs in the
terminal itself.  Placed on PATH as claude, codex, node: it compares its network namespace with the script's, tries
one real outside address, writes both to the log, and only then becomes the real program.  Outside the sandbox
/p does not exist, so nothing starts at all.

/p/gate.json holds the script's namespace and the real programs; /p/gate.log gets one line per start.
"""
import errno
import json
import os
import socket
import subprocess
import sys
import time

FILE, LOG = "/p/gate.json", "/p/gate.log"
OUTSIDE = ((socket.AF_INET, "1.1.1.1"), (socket.AF_INET6, "2606:4700:4700::1111"))


def namespace(pid="self"):
    return os.readlink(f"/proc/{pid}/ns/net")


def outside():
    found = []
    for family, address in OUTSIDE:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(3)
            found.append(errno.errorcode.get(probe.connect_ex((address, 443)), "CONNECTED"))
    return found


def check(name):
    """Write the evidence of this process and refuse to go on unless both proofs hold."""
    wanted, seen, tried = json.load(open(FILE))["net"], namespace(), outside()
    good = seen == wanted and set(tried) <= {"ENETUNREACH", "EADDRNOTAVAIL"}
    with open(LOG, "a") as log:
        log.write(json.dumps({"time": round(time.time(), 1), "program": name, "pid": os.getpid(), "net": seen,
                              "sameAsScript": seen == wanted, "outside": tried, "allowed": good,
                              "terminal": os.environ.get("HC_TERMINAL_ID", "")}) + "\n")
    if not good:
        sys.exit(f"REFUSED: {name} would run outside the closed sandbox")


def own_socket(path, folder):
    """hc may be stopped only when its socket lies in this test's folder and is not the shared one."""
    real, folder = os.path.realpath(str(path)), os.path.realpath(str(folder))
    if not folder.startswith("/p/") or not real.startswith(folder + "/") or "/herdr-core/default" in real:
        raise SystemExit(f"REFUSED: {real} is not this test's own hc")


def prepare(real):
    """Called by the script before anything starts."""
    if namespace() == "" or not set(outside()) <= {"ENETUNREACH", "EADDRNOTAVAIL"}:
        raise SystemExit("REFUSED: the script itself is not in the closed sandbox")
    with open(FILE, "w") as out:
        json.dump({"net": namespace(), "real": real}, out)


def call(path, method, **params):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(20)
        conn.connect(path)
        conn.sendall(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode() + b"\n")
        data = b""
        while b"\n" not in data:
            part = conn.recv(65536)
            if not part:
                raise ConnectionError(method)
            data += part
    answer = json.loads(data.split(b"\n")[0])
    if "error" in answer:
        raise RuntimeError(str(answer["error"])[:200])
    return answer["result"]


def prove(hc, folder):
    """A private hc starts a harmless terminal; it must be in this namespace, closed, and visible from here."""
    os.makedirs(folder, mode=0o700)
    for name in ("rt", "state", "config/herdr-core", "data", "home"):
        os.makedirs(f"{folder}/{name}", mode=0o700)
    with open(f"{folder}/config/herdr-core/config.toml", "w") as out:
        out.write("notes = false\n[notifications]\nenabled = false\n")
    path = f"{folder}/rt/hc.sock"
    env = {"PATH": "/usr/bin:/bin", "HOME": f"{folder}/home", "LANG": "C.UTF-8", "TERM": "xterm-256color", "SHELL": "/bin/bash",
           "HC_SESSION": "isolationproof", "HC_SOCKET": path, "XDG_RUNTIME_DIR": f"{folder}/rt", "XDG_STATE_HOME": f"{folder}/state",
           "XDG_CONFIG_HOME": f"{folder}/config", "XDG_DATA_HOME": f"{folder}/data"}
    own_socket(path, folder)
    subprocess.run([hc, "server", "start"], env=env, cwd=folder, check=True, timeout=30, capture_output=True)
    try:
        code = f"import sys,time; sys.path.insert(0,{os.path.dirname(os.path.abspath(__file__))!r}); import gate; gate.check('proof'); time.sleep(20)"
        shown = call(path, "terminal.run", argv=["/usr/bin/python3", "-B", "-c", code], name="proof", cwd=folder, env={},
                     no_parent=True, no_notify=True, keep=False, rm=False, wait=False)
        lines, end = [], time.monotonic() + 15
        while time.monotonic() < end and not lines:
            time.sleep(0.3)
            lines = [row for row in map(json.loads, open(LOG)) if row["program"] == "proof"] if os.path.exists(LOG) else []
        pid = call(path, "terminal.get", terminal=shown["address"]).get("pid")
        if not lines or not lines[-1]["allowed"] or not pid or namespace(pid) != namespace():
            raise SystemExit(f"REFUSED: hc's terminal is not proven to be inside: {lines[-1:]} pid={pid}")
        print("ISOLATION PROVEN", json.dumps(lines[-1]), flush=True)
    finally:
        own_socket(path, folder)
        subprocess.run([hc, "server", "stop"], env=env, cwd=folder, timeout=30, capture_output=True)


if __name__ == "__main__":
    program = os.path.basename(sys.argv[0])
    target = json.load(open(FILE))["real"][program]
    check(program)
    os.execv(target, [target, *sys.argv[1:]])
