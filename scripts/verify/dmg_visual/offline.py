"""Short-lived, runner-wide egress denial for a fresh hosted Mac only."""

import concurrent.futures
from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time

HOSTS = ("example.com", "pypi.org", "files.pythonhosted.org", "astral.sh", "github.com",
         "release-assets.githubusercontent.com", "www.python.org")
RULES = """pass quick on lo0 all
block return out quick on ! lo0 inet all
block return out quick on ! lo0 inet6 all
"""


def ensure(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def anchor():
    run = os.environ.get("GITHUB_RUN_ID", "")
    ensure(run.isdecimal() and os.environ.get("PROBE_ENVIRONMENT") == "github-hosted"
           and os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_EVENT_NAME") == "push"
           and os.environ.get("GITHUB_REF", "").startswith("refs/heads/probe/offline-dmg-visual-")
           and sys.platform == "darwin" and platform.machine() == "arm64", "Disposable runner required")
    return f"com.apple/zz-mobe-{run}"


def pf(*args, rules=None, check=True):
    result = subprocess.run(["/usr/bin/sudo", "-n", "/sbin/pfctl", *args], input=rules or "",
                            text=True, capture_output=True, timeout=10)
    if check and result.returncode:
        raise RuntimeError("pfctl " + args[0] + " failed: " + result.stderr[-240:])
    return result.stdout


def enabled():
    status = pf("-s", "info")
    ensure("Status: Enabled" in status or "Status: Disabled" in status, "Unknown PF status")
    return "Status: Enabled" in status


def rollback(state):
    name = anchor()
    if state.is_file():
        before = json.loads(state.read_text())["enabled"]
        pf("-a", name, "-F", "rules")
        if not before and enabled():
            pf("-d")
        ensure(enabled() == before and not pf("-a", name, "-s", "rules").strip(), "PF restore failed")
        state.unlink()


def curl(item):
    host, family, addr = item
    args = ["/usr/bin/curl", "-q", "--noproxy", "*", "--head", "--silent", "--connect-timeout", "3",
            "--max-time", "6", "--output", "/dev/null", "--write-out", "%{http_code}"]
    if family:
        args += [f"-{family}", "--resolve", f"{host}:443:{addr}"]
    res = subprocess.run([*args, "https://" + host + "/"], capture_output=True, text=True, timeout=9)
    return {"host": host, "family": family or "dns", "curl": res.returncode, "http": res.stdout.strip()}


def endpoints():
    tests = []
    for host in HOSTS:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for family in (4, 6):
            addr = next((ip for info in addresses if (ip := ipaddress.ip_address(info[4][0])).version == family
                         and ip.is_global), None)
            if addr:
                tests.append((host, family, str(addr) if family == 4 else f"[{addr}]"))
    return tests


def measure(tests):
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(curl, tests))


def loopback():
    for family, address in [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")]:
        with socket.socket(family, socket.SOCK_STREAM) as server:
            server.settimeout(3)
            server.bind((address, 0))
            server.listen()
            with socket.create_connection((address, server.getsockname()[1]), 3) as client:
                with server.accept()[0] as peer:
                    peer.sendall(b"ok")
                    ensure(client.recv(2) == b"ok", "Loopback failed")
    return True


def prove(tests, evidence, key):
    observations = measure(tests + [(host, None, None) for host in HOSTS])
    evidence[key] = {"external": observations, "loopback": loopback()}
    ensure(all(r["curl"] in (6, 7, 28, 35, 52, 55, 56) and r["http"] == "000"
               for r in observations), "Unexpected external response")
    ensure(enabled(), "PF disabled during verification")


@contextmanager
def offline(report):
    name = anchor()
    root = Path(os.environ["RUNNER_TEMP"])
    state = root / "pf-state.json"
    before = enabled()
    tests = endpoints()
    base = measure(tests)
    report.update(mode="runner-pf", initiallyEnabled=before, before=base, loopbackBefore=loopback())
    ensure(all(any(row["host"] == host and row["curl"] == 0 and row["http"] != "000" for row in base)
               for host in HOSTS), "Missing successful external control")
    ensure(not pf("-a", name, "-s", "rules").strip(), "Probe anchor already exists")
    if 'anchor "com.apple/*"' not in pf("-s", "rules"):
        ensure(not before and not pf("-s", "rules").strip(), "Missing standard PF anchor")
        pf("-f", "/etc/pf.conf")
    ensure('anchor "com.apple/*"' in pf("-s", "rules"), "Standard PF anchor unavailable")
    pf("-a", name, "-nf", "-", rules=RULES)
    state.write_text(json.dumps({"enabled": before}))
    rescue = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "watchdog"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        pf("-a", name, "-f", "-", rules=RULES)
        if not before:
            pf("-e")
        rules = pf("-a", name, "-s", "rules")
        report["rules"] = rules.splitlines()
        ensure("inet6" in rules and "inet " in rules and "lo0" in rules, "Incomplete PF anchor")
        prove(tests, report, "beforeApp")
        try:
            yield
        finally:
            prove(tests, report, "afterApp")
    finally:
        rollback(state)
        rescue.terminate()
        rescue.wait(timeout=5)
        report["restored"] = True
        report["after"] = measure([test for test in tests if test[1] == 4])
        ensure(any(item["curl"] == 0 for item in report["after"]), "No external connectivity after cleanup")


if __name__ == "__main__":
    if sys.argv[1:] == ["watchdog"]:
        time.sleep(210)
    elif sys.argv[1:] != ["restore"]:
        raise SystemExit(2)
    anchor()
    rollback(Path(os.environ["RUNNER_TEMP"]) / "pf-state.json")
