"""Bounded evidence from the test app only. No raw startup payloads or launch grants."""

import json
import os
import re
import subprocess
import time


def scrub(text):
    value = re.sub(r"(?i)\b(?:https?|wss?)://\S+|/Users/\S+|/private/\S+|/var/\S+|/tmp/\S+", "<location>", str(text))
    value = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|[\w.-]+@[\w.-]+|[\w.-]+\.local\b", "<address>", value)
    return re.sub(r"[\w=/+.~-]{35,}", "<id>", value)[:600]


def log_evidence(path):
    if not path.is_file() or path.is_symlink():
        return {"present": False}
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 65536))
        lines = stream.read(65536).decode(errors="replace").splitlines()
    output = []
    for line in lines:
        if re.search(r"(?i)grant|credential|token|password|bearer|cookie|secret|authorization|private.key", line):
            continue
        if path.name == "daemon.jsonl":
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                output.append({k: scrub(entry[k]) for k in ("ts", "event", "phase", "code", "reason", "pid", "level")
                               if isinstance(entry.get(k), (str, int))})
        elif re.search(r"(?i)stage=|error|failed|warning|launchctl|network|unable|timeout|socket|denied|service|daemon[.]", line):
            output.append(scrub(line))
    return {"present": True, "bytes": path.stat().st_size, "events": output[-45:]}


def snapshot(case, cmd, ctl):
    job = ctl("print", case.job)
    evidence = {"daemonSocketBytes": len(os.fsencode(case.state / "daemon.sock")),
                "socketExists": (case.state / "daemon.sock").is_socket(),
                "launchdExit": job.returncode, "servicePlist": case.plist.is_file(),
                "launchdFields": re.findall(r"^\s*(state|pid|runs|last exit code) = ([0-9A-Za-z -]+)$",
                                            job.stdout, re.M),
                "session": ctl("managername").stdout.strip()[:20]}
    paths = [case.log, case.log.parent / "launcher.log", case.state / "logs/daemon.jsonl",
             *(case.state / name for name in ("daemon-launch.log", "daemon-service.stdout.log", "daemon-service.stderr.log"))]
    evidence["logs"] = {p.name: log_evidence(p) for p in paths}
    if not case.python.is_file():
        return evidence
    for name, args in [("daemon", ["daemon", "status"]), ("service", ["daemon", "service", "status"])]:
        evidence[name] = cli(case, cmd, args)
    return evidence


def cli(case, cmd, args):
    start = time.monotonic()
    try:
        result = cmd([*case.prefix, case.python, "-I", "-m", "mobe.cli", *args, "--json"],
                     env=case.env, timeout=100, check=False)
        data = json.loads(result.stdout)
    except (ValueError, subprocess.TimeoutExpired) as error:
        return {"problem": type(error).__name__}
    record = {"exitCode": result.returncode, "seconds": round(time.monotonic() - start, 2)}
    for field in ("ok", "code", "running", "loaded", "supervision", "pid", "installed", "reason", "error"):
        if isinstance(data.get(field), (str, bool, int)):
            record[field] = scrub(data[field]) if isinstance(data[field], str) else data[field]
    for field in ("service", "daemon"):
        item = data.get(field)
        if isinstance(item, dict):
            record[field] = {k: scrub(item[k]) if isinstance(item[k], str) else item[k]
                             for k in ("ok", "pid", "supervision", "running", "loaded", "reason", "detail", "installed")
                             if isinstance(item.get(k), (str, bool, int))}
    return record
