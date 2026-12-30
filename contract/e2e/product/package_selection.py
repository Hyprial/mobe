"""F01.01 on the public POSIX installer, using only the selected batch.

Action checks refusal of an incompatible package. Recovery requires a witnessed
download interruption followed by a verified install in the same root. Outcome
checks the script's completion text. Launch opens the installed desktop against
its own daemon. Website selection, signing and native completion need independent
evidence and stay BLOCKED even when every script check succeeds.
"""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

if __package__:
    from . import desktop_upgrade as upgrade
else:
    import desktop_upgrade as upgrade


TAGS = {
    "Darwin/arm64": "macosx_13_0_arm64",
    "Darwin/x86_64": "macosx_13_0_x86_64",
    "Linux/x86_64": "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "Linux/aarch64": "manylinux_2_17_aarch64.manylinux2014_aarch64",
}


def platform_name():
    host = platform.uname()
    return f"{host.system}/{host.machine}"


def wheel(work, name, expected):
    data = (work / "wheels" / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("package digest mismatch")
    return data


def packages(request, host):
    work = Path(os.environ["MOBE_PRODUCT_PACKAGES"])
    identity = json.loads((work / "report/identity.json").read_bytes())
    batch = {key: identity[key] for key in ("sha", "track", "parts", "installed")}
    digest = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).hexdigest()
    info = identity["installed"]
    track = identity["track"]
    version = info["version"]
    if (
        not request["batch"] == identity["batch"] == digest
        or not request["sha"] == identity["sha"] == info["source"]
        or track not in ("internal", "stable", "diagnostic")
        or not re.fullmatch(r"[0-9][A-Za-z0-9.!+_]*", version)
    ):
        raise ValueError("package identity mismatch")
    prefix = f"mobe-{version}-cp312-abi3-"
    name = prefix + TAGS[host] + ".whl"
    if name != info["file"]:
        raise ValueError("installed wheel does not match this host")
    files = identity["parts"].get("wheels", {}).get("files", {})
    if (files or track != "diagnostic") and files.get(name) != info["sha256"]:
        raise ValueError("wheel missing from manifest")
    candidate = wheel(work, name, info["sha256"])
    foreign = prefix + "win_amd64.whl"
    other = wheel(work, foreign, files[foreign]) if foreign in files else None
    return "stable" if track == "stable" else "internal", version, name, candidate, foreign, other


def script(trial, track, name, data):
    with upgrade.mirror(track, name, data, False) as base:
        return upgrade.run(
            ["sh", "install.sh"],
            env=dict(trial.env, MOBE_TRACK=track, MOBE_DL_BASE=base),
            timeout=upgrade.remaining(trial.deadline, 180),
        )


def untouched(trial):
    return not trial.record.exists() and not trial.bin.exists() and not (trial.root / "tools/mobe").exists()


def launch(trial, checks, version, sha):
    builds = list((trial.root / "tools/mobe/lib").glob("python*/site-packages/mobe/_gui/release.json"))
    if len(builds) != 1:
        checks["launch"] = "FAIL"
        return
    release = json.loads(builds[0].read_bytes())
    if (
        release["sourceCommit"] != sha
        or release["packageVersion"] != version
        or trial.cli("version")["packageVersion"] != version
    ):
        checks["launch"] = "FAIL"
        return
    trial.prepare()
    with trial.daemon() as status:
        if status["version"] != version:
            checks["launch"] = "FAIL"
            return
        opened = {"outcome": "BLOCKED"}
        trial.desktop(opened, {}, version)
    checks["launch"] = opened["outcome"]


def exercise(request, checks, trial):
    host = platform_name()
    track, version, name, candidate, foreign, other = packages(request, host)
    if not shutil.which("uv", path=trial.env["PATH"]):
        raise FileNotFoundError("uv required")
    if other is not None:
        refused = script(trial, track, foreign, other)
        reason = f"Expected exactly one wheel for {host} in track {track}; found 0"
        if not untouched(trial) or refused.returncode == 0 or b"Installing verified" in refused.stdout:
            checks["action"] = "FAIL"
            return
        if refused.returncode == 1 and reason.encode() in refused.stderr:
            checks["action"] = "PASS"
    interrupted = trial.install(track, name, candidate, "download")
    if not untouched(trial):
        checks["download"] = "FAIL"
        return
    if interrupted:
        checks["download"] = "PASS"
    result = script(trial, track, name, candidate)
    if result.returncode:
        if result.returncode > 0 and (
            b"Installed version mismatch:" in result.stderr
            or b"Expected exactly one wheel" in result.stderr
            or b"Installing verified " in result.stdout
        ):
            checks["recovery"] = "FAIL"
        return
    expected = {
        "track": track,
        "selected_version": version,
        "installed_version": version,
        "wheel_asset_name": name,
        "wheel_sha256": hashlib.sha256(candidate).hexdigest(),
    }
    if not trial.record.is_file() or not trial.bin.is_file():
        checks["recovery"] = "FAIL"
        return
    receipt = json.loads(trial.record.read_bytes())["install"]
    if not expected.items() <= receipt.items():
        checks["recovery"] = "FAIL"
        return
    if interrupted:
        checks["recovery"] = "PASS"
    lines = result.stdout.splitlines()
    shown = f"Installed mobe {version}".encode() in lines and f"Platform: {host}".encode() in lines
    checks["outcome"] = "PASS" if shown else "FAIL"
    launch(trial, checks, version, request["sha"])


def main():
    request = json.loads(os.environ["MOBE_PRODUCT_REQUEST"])
    checks = dict.fromkeys(request["cases"]["F01.01"], "BLOCKED")
    root = Path(tempfile.mkdtemp(prefix="selection-"))
    try:
        try:
            trial = upgrade.Trial(root)
            trial.env.update(TMPDIR=str(root), MOBE_BIN=str(trial.bin))
            exercise(request, checks, trial)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            print("Package selection incomplete", type(exc).__name__)
        shutil.rmtree(root)
    except (upgrade.CleanupError, OSError):
        print("Package selection cleanup incomplete")
        if checks["launch"] == "PASS":
            checks["launch"] = "BLOCKED"
    result = {key: request[key] for key in ("token", "sha", "batch")}
    result["results"] = {"F01.01": checks}
    with Path(os.environ["MOBE_PRODUCT_RESULTS"]).open("x", encoding="utf-8") as stream:
        json.dump(result, stream)


if __name__ == "__main__":
    main()
