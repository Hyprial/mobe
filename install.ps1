# Public Windows amd64 wheel installer. MOBE_DL_BASE is for isolated tests.
# Before replacing the installed tool, checks uv's actual mobe tool folder
# (from `uv tool dir`, never a hardcoded `tools\mobe` name) for both running
# processes referencing that folder (via ExecutablePath or CommandLine) and
# exclusive-open tests on every .exe, .dll, and .pyd below it (read+write for
# writable files, read only for ReadOnly files so unused read-only files do not
# count as in use). If anything is in use, runs `mobe daemon stop --json` once
# with a timeout and retests (waits below); if still in use or mobe fails
# (including an already-damaged install), exits 1 before touching any installed
# file, distinguishes whether the daemon was stopped, and distinguishes matched
# processes (name and PID only, plus a stop command) from file-only locks such
# as uv hard links held by another program. In-use
# stop notices and the standalone stop command are written via
# [Console]::Error.WriteLine so Windows PowerShell 5.1 Write-Error does not
# hard-wrap long lines or break copy-paste; all other errors keep Write-Error.
# The printed stop command names exactly the reported processes, each as
# "PID:start time ticks" taken from the same Win32_Process row, so a process
# that exited, or a PID reused by another process, is left alone. It holds no
# path, name or pattern. A process started after the listing is not included;
# running the installer again reports it.
# Stop wait: 135 seconds is TEARDOWN_BUDGETED_SECONDS (105) from
# src/mobe/kernel/impl/contracts/daemon/daemon_teardown.py, which is how long
# `mobe daemon stop` itself may wait, plus 30 seconds for CLI start and the
# shutdown request. That command returns when teardown is done, which can be
# before the process exits, so the folder is then retested for up to 20 seconds:
# DAEMON_EXIT_BACKSTOP_SECONDS (15) from the same file plus 5.
# Native wheels pin CPython 3.12 (`--python 3.12`).  A `cpython>=3.12` request
# can resolve to a free-threaded 3.14t build, which rejects abi3 wheels; 3.12
# has no free-threaded variant, so the module always gets a GIL interpreter.
# The schema-1 receipt records the verified uv tool root and requires the
# Windows tool-environment interpreter before the atomic receipt write.
# Post-install version verification queries the installed tool interpreter
# directly via importlib.metadata instead of `uv tool list`, so leftover
# `.mobe-upgrade-*` folders in UV_TOOL_DIR (#2413) do not abort receipt
# creation; the installer does not delete those folders.
# `uv tool install --force` removes the tool in use before it downloads the new
# packages, so a broken download would leave no mobe (#2863). The packages are
# first installed into a private folder, which fills uv's cache, and the tool is
# then replaced from that cache with `--offline`. The folder is inside the cache,
# so uv can link the files, and its name is short because of the path length
# limit. Without a cache, by environment or uv.toml, `uv cache dir` names a new
# folder each time; the tool is then installed directly. When the offline step
# fails, the tool may already be removed, so it is installed once more with the
# network. The private folder is recorded for removal only after this run made it.
# The packages are downloaded before the check for running programs: the daemon is
# not stopped for a download that fails, and nothing can start during it.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$temp = $null
$receiptTemp = $null
$alreadyReported = $false
$oldUnmanagedInstall = $env:UV_UNMANAGED_INSTALL
$oldToolDirs = @($env:UV_TOOL_DIR, $env:UV_TOOL_BIN_DIR)
$fetchStage = $null
try {
    $track = $env:MOBE_TRACK
    if ($null -eq $track) { $track = 'stable' }
    if ($track -cnotmatch '^(stable|nightly|internal)$') {
        throw "Invalid MOBE_TRACK: $track (use stable, nightly or internal)"
    }
    $base = $env:MOBE_DL_BASE
    if ($null -eq $base) { $base = 'https://dl.hyprial.com' }
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
    if ([Environment]::OSVersion.Platform -ne 'Win32NT' -or $arch -ne 'AMD64') {
        throw "Unsupported platform: Windows amd64 required (architecture: $arch)"
    }
    # Windows PowerShell uses .NET defaults that can otherwise select old TLS.
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('mobe-install-' + [Guid]::NewGuid())
    New-Item -ItemType Directory -Path $temp | Out-Null
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        $uvDir = $env:UV_INSTALL_DIR
        if (-not $uvDir) { $uvDir = Join-Path $HOME '.local/bin' }
        Write-Output "Installing uv from https://astral.sh/uv/install.ps1 into $uvDir (no shell profile changes)"
        $uvScript = Join-Path $temp 'uv-install.ps1'
        try {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://astral.sh/uv/install.ps1' -OutFile $uvScript -TimeoutSec 120
            $env:UV_UNMANAGED_INSTALL = $uvDir
            & ([ScriptBlock]::Create([IO.File]::ReadAllText($uvScript)))
            $env:PATH = "$uvDir;$env:PATH"
        } catch {
            throw 'uv bootstrap failed; see https://docs.astral.sh/uv/'
        }
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw 'uv bootstrap finished but uv is unavailable; see https://docs.astral.sh/uv/'
        }
    }
    $config = $env:XDG_CONFIG_HOME
    if (-not $config) { $config = Join-Path $HOME '.config' }
    $receiptDir = Join-Path $config 'mobe'
    $helper = Join-Path $temp 'publish.py'
    $program = @'
"""Publish verified uv tools and recover interrupted online installations offline."""

import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile

WIN = os.name == "nt"
BIN = "Scripts" if WIN else "bin"
EXE = "mobe.exe" if WIN else "mobe"
PY = "python.exe" if WIN else "python"
TRACKS = ("stable", "internal", "nightly")


def require(ok, message="Cannot verify this installation. Keep the recovery directory and retry."):
    if not ok:
        raise OSError(message)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def owned(path, folder=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode))
    if WIN:
        require(not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    else:
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
    return info


def identity(path):
    if not present(path):
        return None
    info = owned(path, True)
    require(info.st_ino != 0)
    return [info.st_dev, info.st_ino]


def durable(folder):
    if not WIN:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def put(path, data, mode=0o600):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mobe-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.chmod(tmp, stat.S_IMODE(mode))
            os.fsync(f.fileno())
        os.replace(tmp, path)
        durable(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def unique(items):
    result = dict(items)
    require(len(result) == len(items))
    return result


def parse(raw):
    require(len(raw) <= 65536)
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(type(record["schema"]) is int and record["schema"] == 1)
    details = record["install"]
    require(details["method"] == "wheel" and details["track"] in TRACKS)
    require(re.fullmatch(r"[0-9a-fA-F]{64}", details["wheel_sha256"]))
    require(re.fullmatch(r"[\w.!+-]{1,1024}", details["installed_version"], re.ASCII))
    encode(record)
    return details


def without_track(raw):
    parse(raw)
    data = json.loads(raw)
    del data["install"]["track"]
    return encode(data)


def entry(tool):
    path = tool / "uv-receipt.toml"
    owned(path)
    item, = tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["entrypoints"]
    public = Path(item["install-path"])
    require(public.is_absolute() and public.name == EXE and ".." not in public.parts)
    return public


def check_tool(tool, expected, lease=subprocess.DEVNULL):
    exe = tool / BIN / EXE
    owned(exe)
    probe = subprocess.run(
        [tool / BIN / PY, "-I", "-B", "-c",
         "import importlib.metadata as m,sys;print(sys.prefix);print(m.version('mobe'))"],
        check=True, stdin=lease, capture_output=True, text=True, timeout=20,
    )
    prefix, version = probe.stdout.splitlines()
    require(Path(prefix).samefile(tool) and version == expected, "Tool metadata version mismatch")
    answer = subprocess.run([exe, "version", "--json"], stdin=lease, capture_output=True,
                            text=True, timeout=30, check=True)
    output = answer.stdout.strip()
    if output.startswith("{"):
        require(json.loads(output)["packageVersion"] == expected, "Installed mobe command version mismatch")
    else:
        require(output == "mobe " + expected, "Installed mobe command version mismatch")


def rebase(staged, live, public):
    path = staged / "uv-receipt.toml"
    old = tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["entrypoints"][0]["install-path"]
    target = json.dumps(public.as_posix(), ensure_ascii=False)
    text = path.read_text(encoding="utf-8")
    for literal in (json.dumps(old, ensure_ascii=False), "'" + old + "'"):
        text = text.replace(literal, target)
    put(path, text.encode())
    require(entry(staged) == public)
    if WIN:
        put(staged / BIN / EXE, (live / BIN / EXE).read_bytes(), 0o755)
    else:
        for script in (staged / BIN).iterdir():
            if script.is_symlink() or not script.is_file():
                continue
            raw = script.read_bytes()
            if b"\0" not in raw and os.fsencode(staged) in raw:
                put(script, raw.replace(os.fsencode(staged), os.fsencode(live)), script.stat().st_mode)


def lock_fd(stream):
    stream.seek(0)
    if WIN:
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextlib.contextmanager
def locked(path, wait=False):
    if present(path):
        require(owned(path).st_nlink == 1)
    with path.open("a+b") as stream:
        deadline = time.monotonic() + (65 if wait else 0)
        while True:
            try:
                lock_fd(stream)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise OSError("Another installation or recovery is active. Close it and retry.") from error
                time.sleep(0.05)
        yield stream


def check_users(config):
    users = config / ".recovery-users"
    if present(users):
        owned(users, True)
        for item in users.iterdir():
            require(re.fullmatch(r"[0-9a-f]{32}\.lock", item.name))
            with locked(item):
                pass
            item.unlink()


def exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rc = libc.renamex_np(os.fsencode(a), os.fsencode(b), 2)
    else:
        rc = libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2)
    if rc:
        raise OSError(ctypes.get_errno(), "Cannot exchange tool directories")
    durable(a.parent)
    durable(b.parent)


def original(public, live):
    if WIN:
        owned(public)
        require(public.read_bytes() == (live / BIN / EXE).read_bytes())
        return public.read_bytes()
    require(public.is_symlink() and public.lstat().st_uid == os.getuid())
    require(public.resolve(strict=True) == (live / BIN / EXE).resolve(strict=True))
    return os.fsencode(os.readlink(public))


def separate_data(live, config, public):
    root = live.resolve(strict=True)
    home = Path(os.environ.get("MOBE_HOME") or Path.home() / ".mobe")
    state = Path(os.environ.get("HARNESS_STATE_DIR") or home)
    for path in (config, home, state, public.parent):
        require(not path.resolve().is_relative_to(root), "Move user data outside the tool directory before installing")
    require(not live.parent.is_symlink() and not live.parent.is_junction())


def track_generation(config):
    path = config / ".track-generation"
    if not present(path):
        return None
    info = owned(path)
    require(info.st_nlink == 1 and info.st_size <= 128)
    with path.open("rb") as stream:
        value = json.loads(stream.read(129))
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value))
    return value


def receipt_snapshot(config):
    path = config / "install.json"
    owned(path)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        raw = stream.read(65537)
    revision = [track_generation(config), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]
    return raw, revision


def existing(live, config):
    owned(live.parent, True)
    owned(live, True)
    owned(config, True)
    raw, revision = receipt_snapshot(config)
    info = parse(raw)
    require(Path(info.get("tool_dir", live.parent)) == live.parent)
    public = entry(live)
    owned(public.parent, True)
    separate_data(live, config, public)
    backup = original(public, live)
    return raw, public, backup, revision


def digest(data):
    return hashlib.sha256(data).hexdigest()


def guard_writers(live):
    if WIN:
        return
    result = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True,
                            timeout=10, check=True, stdin=subprocess.DEVNULL)
    for line in result.stdout.splitlines():
        if str(live / BIN) in line and re.search(r"\b(?:daemon|upgrade|autoupdate|updateTrack)\b", line):
            raise OSError("Close the running mobe daemon and upgrade processes, then retry.")


def prepare(live, config, snapshot=False):
    with locked(config / ".upgrade.lock"):
        require(not present(config / ".recovery-pending"))
        check_users(config)
        raw, public, backup, revision = existing(live, config)
        state = dict(live=str(live), config=str(config), public=str(public),
                     first=identity(live), old=digest(raw), original=digest(backup), revision=revision)
        before = Path(__file__).with_name("before-download")
        if snapshot:
            check_tool(live, parse(raw)["installed_version"])
            put(before, encode(state))
            return
        require(present(before) and before.read_bytes() == encode(state),
                "Installation changed during download. Check your update track and retry.")
        stage = Path(tempfile.mkdtemp(prefix=".mobe-install-", dir=live.parent.parent))
        require(stage.stat().st_dev == live.stat().st_dev)
        put(stage / "original", backup)
        put(stage / "old.json", raw)
        state["stage"] = str(stage)
        put(stage / "state", encode(state))
    print(stage)


def windows_entry(stage, python):
    env = stage / "runner"
    name = "mobe_recovery-1.0"
    wheel = stage / (name + "-py3-none-any.whl")
    info = name + ".dist-info/"
    files = {
        "mobe_recovery.py": "def main():\n    import runpy\n    runpy.run_path(" +
            ascii(str(stage / "recover.py")) + ", run_name='__main__')\n",
        info + "METADATA": "Metadata-Version: 2.1\nName: mobe-recovery\nVersion: 1.0\n",
        info + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        info + "entry_points.txt": "[console_scripts]\nmobe = mobe_recovery:main\n",
    }
    files[info + "RECORD"] = "".join(key + ",,\n" for key in files) + info + "RECORD,,\n"
    with zipfile.ZipFile(wheel, "x") as z:
        for key, data in files.items():
            z.writestr(key, data)
    for cmd in (["venv", "--no-project", "--python", python, env],
                ["pip", "install", "--no-deps", "--no-index", "--no-build",
                 "--python", env / BIN / PY, wheel]):
        subprocess.run(["uv", "--offline", "--no-config", "--no-python-downloads", *cmd],
                       stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=60)
    return (env / BIN / EXE).read_bytes()


def install_recovery(state):
    stage = Path(state["stage"])
    helper = stage / "recover.py"
    put(helper, Path(__file__).read_bytes())
    python = str(Path(sys._base_executable).resolve(strict=True))
    require(not Path(python).is_relative_to(Path(state["live"])))
    if WIN:
        program = windows_entry(stage, python)
    else:
        program = ("#!/bin/sh\nexec " + shlex.join([python, "-I", "-B", "-S", str(helper)]) + ' "$@"\n').encode()
    put(stage / EXE, program, 0o755)
    state.update(protected=digest(program), challenge=secrets.token_hex(24))
    put(stage / "state", encode(state))
    durable(stage.parent)


def prove(public, state):
    result = subprocess.run([public, state["challenge"]], check=True, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=20)
    require(result.stdout.strip() == state["challenge"].encode(), "Recovery entry failed its self-check")


def protect_entry(state):
    stage, public = Path(state["stage"]), Path(state["public"])
    put(public, (stage / EXE).read_bytes(), 0o755)
    prove(public, state)


def restore_entry(state):
    stage, public = Path(state["stage"]), Path(state["public"])
    data = (stage / "original").read_bytes()
    require(digest(data) == state["original"])
    if WIN:
        put(public, data, 0o755)
    else:
        temp = public.with_name(".mobe-" + secrets.token_hex(12))
        temp.symlink_to(os.fsdecode(data))
        os.replace(temp, public)
        durable(public.parent)


def protected(state):
    public = Path(state["public"])
    if public.is_symlink():
        return False
    owned(public)
    return digest(public.read_bytes()) == state["protected"]


def verify_public(state, live):
    public = Path(state["public"])
    require(entry(live) == public)
    if not protected(state):
        require(digest(original(public, live)) == state["original"])

@contextlib.contextmanager
def probe_guard(state, wait=False):
    path = Path(state["stage"]) / ("probe-" + state["challenge"])
    if not WIN:
        with locked(path, wait) as lease:
            yield lease
        return
    import _winapi
    import msvcrt
    open_always = 4
    deadline = time.monotonic() + (65 if wait else 0)
    while True:
        try:
            if present(path):
                require(owned(path).st_nlink == 1)
            handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, open_always,
                                        stat.FILE_ATTRIBUTE_NORMAL, 0)
            break
        except OSError as error:
            if error.winerror != 32 or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as lease:
        yield lease


def recheck(state):
    helper = Path(state["stage"]) / "recover.py"
    subprocess.run(
        [sys._base_executable, "-I", "-B", "-S", helper, state["challenge"], "check"],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=75,
    )


def decide(state):
    with probe_guard(state, wait=True) as lease:
        return recover_layout(state, lease)


def recover_layout(state, lease):
    stage, live = Path(state["stage"]), Path(state["live"])
    record = Path(state["config"]) / "install.json"
    owned(record)
    raw = record.read_bytes()
    current = without_track(raw)
    old, new = (stage / "old.json").read_bytes(), (stage / "new.json").read_bytes()
    require(digest(old) == state["old"] and digest(new) == state["new"])
    first, second = state["first"], state["second"]
    original_receipt = current == without_track(old)
    require(original_receipt != (current == without_track(new)), "Cannot identify the active receipt")
    staged = stage / "tools" / "mobe"
    backup = stage / "previous" if WIN else staged
    owned(staged.parent, True)
    if original_receipt:
        if identity(live) == second:
            require(identity(backup) == first and protected(state))
            if WIN:
                require(not present(staged))
                live.rename(staged)
            else:
                exchange(live, staged)
        if WIN and not present(live):
            require(identity(backup) == first and protected(state))
            backup.rename(live)
        require(identity(live) == first)
    else:
        require(identity(live) == second)
    verify_public(state, live)
    check_tool(live, parse(raw)["installed_version"], lease)
    require(raw == record.read_bytes())
    return raw


def finish(state, launching=False):
    stage = Path(state["stage"])
    config = Path(state["config"])
    pending = config / ".recovery-pending"
    delegate = config / ".recovery-delegate"
    if present(pending):
        require(pending.read_bytes() == encode(state))
        put(delegate, encode(state))
        pending.unlink()
        durable(config)
    if protected(state) and not (launching and WIN):
        restore_entry(state)
    if not protected(state):
        verify_public(state, Path(state["live"]))
        if present(delegate) and delegate.read_bytes() == encode(state):
            delegate.unlink()
            durable(config)
    if not present(delegate):
        live = Path(state["live"])
        old, new = state["first"], state["second"]
        current = identity(live)
        require(current in (old, new))
        retired = old if current == new else new
        for child in (stage / "previous", stage / "tools" / "mobe"):
            if present(child):
                owned(child.parent, True)
                require(identity(child) == retired, "Unexpected backup identity. Keep the recovery directory.")
                separate_data(child, config, Path(state["public"]))
                shutil.rmtree(child)


BOOT = r'''
import importlib.metadata as metadata
import os
from pathlib import Path
import sys

ready, permit, name, root, dev, ino, expected, protect, public = sys.argv[1:10]
ready, permit = int(ready), int(permit)
if os.name == "nt":
    import msvcrt
    ready = msvcrt.open_osfhandle(ready, os.O_WRONLY)
    permit = msvcrt.open_osfhandle(permit, os.O_RDONLY)
    def lock(f):
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    def lock(f):
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
os.set_inheritable(ready, False)
os.set_inheritable(permit, False)
root = Path(root)
sys.argv = [public, *sys.argv[10:]]
with open(name, "r+b") as user:
    lock(user)
    info = root.stat()
    if (info.st_dev, info.st_ino) != (int(dev), int(ino)) or not root.samefile(sys.prefix):
        sys.exit(1)
    package = metadata.distribution("mobe")
    if package.version != expected or not Path(package.locate_file("")).resolve().is_relative_to(root.resolve()):
        sys.exit(1)
    point, = package.entry_points.select(group="console_scripts", name="mobe")
    main = point.load()
    if not Path(sys.modules[point.module].__file__).resolve().is_relative_to(root.resolve()):
        sys.exit(1)
    os.write(ready, b"R")
    os.close(ready)
    go = os.read(permit, 1)
    os.close(permit)
    if go != b"G":
        sys.exit(1)
    if protect == "0":
        user.close()
    elif "upgrade" in sys.argv[1:]:
        print("Installation recovered. Please retry the upgrade separately.", file=sys.stderr)
        sys.exit(1)
    sys.exit(main())
'''


def start(state, raw, protect):
    config, live, stage = Path(state["config"]), Path(state["live"]), Path(state["stage"])
    users = config / ".recovery-users"
    users.mkdir(mode=0o700, exist_ok=True)
    owned(users, True)
    user = users / (secrets.token_hex(16) + ".lock")
    user.touch(mode=0o600, exist_ok=False)
    bound = identity(live)
    child = None
    read, ready = os.pipe()
    permit, send = os.pipe()
    version = parse(raw)["installed_version"]
    try:
        try:
            if WIN:
                import msvcrt
                handles = [msvcrt.get_osfhandle(fd) for fd in (ready, permit)]
                for item in handles:
                    os.set_handle_inheritable(item, True)
                startup = subprocess.STARTUPINFO()
                startup.lpAttributeList = {"handle_list": handles}
                options = {"startupinfo": startup}
            else:
                handles = [ready, permit]
                options = {"pass_fds": handles}
            env = os.environ.copy()
            if protect and version == "0.5.6.2":
                env.update(UV_TOOL_DIR=str(stage / "blocked-tools"), UV_TOOL_BIN_DIR=str(stage / "blocked-bin"))
            child = subprocess.Popen(
                [live / BIN / PY, "-I", "-B", "-c", BOOT, *map(str, handles), user, live,
                 *map(str, bound), version, str(int(protect)), state["public"], *sys.argv[1:]],
                env=env, **options,
            )
        finally:
            os.close(ready)
            os.close(permit)
        result = []
        def receive():
            try:
                result.append(os.read(read, 1))
            finally:
                os.close(read)
        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        reader.join(30)
        require(result == [b"R"], "Recovered command did not become ready. Retry the original command.")
        require(identity(live) == bound and (config / "install.json").read_bytes() == raw)
        if present(config / ".recovery-pending") or (not WIN and present(config / ".recovery-delegate")):
            finish(state, launching=True)
        os.write(send, b"G")
        return child
    except BaseException:
        if child is not None:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        else:
            os.close(read)
        raise
    finally:
        os.close(send)


def state_from(path, config, live):
    owned(path)
    state = json.loads(path.read_bytes(), object_pairs_hook=unique)
    stage = Path(state["stage"])
    require(stage.parent == live.parent.parent and re.fullmatch(r"\.mobe-install-[a-z0-9_]+", stage.name))
    require(Path(state["config"]) == config and Path(state["live"]) == live)
    owned(stage, True)
    require((stage / "state").read_bytes() == encode(state))
    return state


def resume(live, config, launch=False):
    pending, delegate = config / ".recovery-pending", config / ".recovery-delegate"
    waiting = launch and present(pending)
    with locked(config / ".upgrade.lock", wait=launch):
        unresolved = present(pending)
        if not launch and not unresolved and not present(delegate):
            return
        if unresolved or present(delegate):
            state = state_from(pending if unresolved else delegate, config, live)
        else:
            state = state_from(Path(__file__).with_name("state"), config, live)
        if unresolved:
            check_users(config)
            raw = decide(state)
        else:
            raw = (config / "install.json").read_bytes()
            verify_public(state, live)
        if not launch:
            check_users(config)
            finish(state)
            return
        child = start(state, raw, unresolved or waiting)
    sys.exit(child.wait())


def publish(stage, proposed):
    state = json.loads((stage / "state").read_bytes())
    live, public, config = (Path(state[k]) for k in ("live", "public", "config"))
    require(Path(state["stage"]) == stage)
    staged = stage / "tools" / "mobe"
    backup = stage / "previous"
    version = parse(proposed)["installed_version"]
    require(entry(staged) == stage / "bin" / EXE)
    owned(staged.parent, True)
    require(identity(staged) and identity(staged) != state["first"])
    require(parse(proposed)["tool_dir"] == str(live.parent))
    check_tool(staged, version)
    require(without_track(proposed) != without_track((stage / "old.json").read_bytes()))
    put(stage / "new.json", proposed)
    state.update(second=identity(staged), new=digest(proposed))
    install_recovery(state)
    prove(stage / EXE, state)
    with locked(config / ".upgrade.lock"):
        pending = config / ".recovery-pending"
        require(not present(pending) and not present(config / ".recovery-delegate"))
        check_users(config)
        raw, original_public, previous, revision = existing(live, config)
        require(revision == state["revision"], "Installation changed during download. Check your update track and retry.")
        require(state["first"] == identity(live) and state["second"] == identity(staged))
        require(original_public == public and digest(previous) == state["original"] and digest(raw) == state["old"])
        guard_writers(live)
        rebase(staged, live, public)
        put(pending, encode(state))
        try:
            protect_entry(state)
            require(identity(live) == state["first"] and receipt_snapshot(config) == (raw, revision))
            if WIN:
                live.rename(backup)
                staged.rename(live)
            else:
                exchange(live, staged)
            recheck(state)
            require(identity(live) == state["second"] and protected(state))
            require(receipt_snapshot(config) == (raw, revision))
            publish_receipt(state)
        except BaseException:
            decide(state)
            finish(state)
            raise
        require((config / "install.json").read_bytes() == proposed)
        verify_public(state, live)
        finish(state)


def publish_receipt(state):
    data = (Path(state["stage"]) / "new.json").read_bytes()
    require(digest(data) == state["new"])
    put(Path(state["config"]) / "install.json", data)


def main():
    if Path(__file__).name == "recover.py":
        state = json.loads(Path(__file__).with_name("state").read_bytes())
        config, live = Path(state["config"]), Path(state["live"])
        if sys.argv[1:] == [state["challenge"], "check"]:
            with probe_guard(state) as lease:
                require((config / ".recovery-pending").read_bytes() == encode(state))
                require(identity(live) == state["second"] and protected(state))
                proposed = Path(__file__).with_name("new.json").read_bytes()
                require(digest(proposed) == state["new"])
                check_tool(live, parse(proposed)["installed_version"], lease)
            return
        if sys.argv[1:] == [state["challenge"]]:
            require(identity(live) == state["first"] and digest((config / "install.json").read_bytes()) == state["old"])
            print(state["challenge"])
            return
        resume(live, config, True)
    elif sys.argv[1] == "publish":
        publish(Path(sys.argv[2]), Path(sys.argv[3]).read_bytes())
    else:
        live, config = Path(sys.argv[2]) / "mobe", Path(sys.argv[3])
        require(live.is_absolute() and config.is_absolute() and ".." not in live.parts + config.parts)
        if sys.argv[1] == "resume":
            resume(live, config)
        else:
            prepare(live, config, snapshot=sys.argv[1] == "snapshot")


try:
    main()
except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, AttributeError, RecursionError) as error:
    print("mobe installation or recovery stopped:", error, file=sys.stderr)
    print("Keep the private .mobe-install- directory beside the uv tool root. Close mobe and retry.", file=sys.stderr)
    sys.exit(1)
'@
    [IO.File]::WriteAllText($helper, $program, (New-Object Text.UTF8Encoding($false)))
    $getToolDir = {
        $dirOutput = @(& uv tool dir)
        if ($LASTEXITCODE -ne 0) { throw 'Cannot read uv tool dir' }
        if ($dirOutput.Count -ne 1) { throw 'uv tool dir must return exactly one absolute path' }
        $dirValue = [string]$dirOutput[0]
        if ([string]::IsNullOrEmpty($dirValue) -or $dirValue -match '(?:^|[\\/])\.\.(?:$|[\\/])' -or $dirValue -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)') {
            throw 'uv tool dir must return exactly one absolute path'
        }
        return $dirValue
    }
    if ((Test-Path -LiteralPath (Join-Path $receiptDir '.recovery-pending')) -or
        (Test-Path -LiteralPath (Join-Path $receiptDir '.recovery-delegate'))) {
        $oldRoot = & $getToolDir
        $runtime = & uv python find --offline --no-project --no-python-downloads
        if ($LASTEXITCODE) { throw 'Cannot locate recovery Python' }
        & $runtime -I -B -S $helper resume $oldRoot $receiptDir
        if ($LASTEXITCODE) { throw 'Cannot recover mobe' }
    }
    if (Test-Path -LiteralPath (Join-Path $receiptDir 'install.json')) {
        $oldRoot = & $getToolDir
        $oldTool = Join-Path $oldRoot 'mobe'
        $oldPython = Join-Path $oldTool 'Scripts/python.exe'
        if (-not (Test-Path -LiteralPath $oldPython) -or
            ((Get-Item -LiteralPath $oldTool).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Installation incomplete. Run the original mobe command to recover, then retry.'
        }
        & $oldPython -I -B -S $helper snapshot $oldRoot $receiptDir
        if ($LASTEXITCODE) { throw 'Cannot verify the existing mobe installation' }
    }
    $url = $base.TrimEnd('/') + '/wheel/' + $track
    $sumsPath = Join-Path $temp 'SHA256SUMS'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$url/SHA256SUMS" -OutFile $sumsPath -TimeoutSec 120
    } catch {
        $response = $_.Exception.PSObject.Properties['Response']
        if ($response -and $response.Value -and [int]$response.Value.StatusCode -eq 404) {
            throw "SHA256SUMS missing for track $track (HTTP 404); ask infra-ops to mirror this track."
        }
        throw "SHA256SUMS download failed for track $track"
    }
    $candidates = @(
        foreach ($line in (Get-Content -LiteralPath $sumsPath)) {
            if ($line -cmatch '^([0-9a-fA-F]{64})\s+\*?(mobe-[0-9][A-Za-z0-9.!+_]*-(?:py3-none|cp312-abi3)-win_amd64\.whl)\s*$') {
                [PSCustomObject]@{ Hash = $Matches[1]; Name = $Matches[2] }
            }
        }
    )
    if ($candidates.Count -ne 1) {
        throw "Expected exactly one wheel for Windows amd64 in track $track; found $($candidates.Count)"
    }
    $wheel = $candidates[0].Name
    $wheelPath = Join-Path $temp $wheel
    $encodedWheel = [Uri]::EscapeDataString($wheel)
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$url/$encodedWheel" -OutFile $wheelPath -TimeoutSec 300
    } catch {
        throw "Wheel download failed: $wheel"
    }
    $actual = (Get-FileHash -LiteralPath $wheelPath -Algorithm SHA256).Hash
    if ($actual -ne $candidates[0].Hash) {
        throw "SHA-256 mismatch: $wheel (nothing installed)"
    }
    $formatDirRegex = {
        param([string]$dir)
        $fullDir = ([IO.Path]::GetFullPath($dir)).TrimEnd('\', '/')
        return (($fullDir -split '[\\/]') | ForEach-Object { [Regex]::Escape($_) }) -join '[\\/]'
    }
    $inspectMobeInUse = {
        param([string]$dir)
        if (-not (Test-Path -LiteralPath $dir -PathType Container)) {
            return [PSCustomObject]@{ InUse = $false; Processes = @(); FileLocked = $false }
        }
        $fullDir = ([IO.Path]::GetFullPath($dir)).TrimEnd('\', '/')
        $dirPrefix = $fullDir + '\'
        $dirRegex = & $formatDirRegex $dir
        $cmdPattern = "$dirRegex(?:[\\/]|$)"
        $processes = @()
        try {
            $processes = @(
                Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
                    if ($_.ProcessId -eq $PID) { return $false }
                    $exe = $_.ExecutablePath
                    if ($exe -and ($exe -replace '/', '\').StartsWith($dirPrefix, [StringComparison]::OrdinalIgnoreCase)) {
                        return $true
                    }
                    $cmdLine = $_.CommandLine
                    if ($_.Name -in 'python.exe', 'pythonw.exe', 'mobe.exe' -and $cmdLine -and $cmdLine -imatch $cmdPattern) {
                        return $true
                    }
                    return $false
                } | ForEach-Object {
                    $created = $_.CreationDate
                    $ticks = if ($null -ne $created) { $created.Ticks } else { $null }
                    [PSCustomObject]@{
                        Name = [string]$_.Name
                        ProcessId = [int]$_.ProcessId
                        Identity = '{0}:{1}' -f $_.ProcessId, $ticks
                    }
                }
            )
        } catch {
            $processes = @()
        }
        if ($processes.Count -gt 0) {
            return [PSCustomObject]@{ InUse = $true; Processes = @($processes); FileLocked = $false }
        }
        try {
            $files = @(
                Get-ChildItem -LiteralPath $dir -Recurse -File -Force |
                    Where-Object { $_.Extension -in '.exe', '.dll', '.pyd' }
            )
        } catch [System.UnauthorizedAccessException], [System.IO.IOException] {
            return [PSCustomObject]@{ InUse = $true; Processes = @(); FileLocked = $true }
        }
        foreach ($file in $files) {
            $stream = $null
            try {
                $access = if ($file.Attributes -band [IO.FileAttributes]::ReadOnly) {
                    [IO.FileAccess]::Read
                } else {
                    [IO.FileAccess]::ReadWrite
                }
                $stream = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, $access, [IO.FileShare]::None)
            } catch [System.IO.FileNotFoundException], [System.IO.DirectoryNotFoundException] {
                continue
            } catch [System.IO.IOException], [System.UnauthorizedAccessException] {
                return [PSCustomObject]@{ InUse = $true; Processes = @(); FileLocked = $true }
            } finally {
                if ($null -ne $stream) {
                    $stream.Dispose()
                }
            }
        }
        return [PSCustomObject]@{ InUse = $false; Processes = @(); FileLocked = $false }
    }
    $formatStopCommand = {
        param($processes)
        $targets = (@($processes) | ForEach-Object { "'$($_.Identity)'" }) -join ','
        return 'Get-CimInstance Win32_Process | Where-Object { @(' + $targets + ') -contains (''{0}:{1}'' -f $_.ProcessId, $_.CreationDate.Ticks) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }'
    }
    $daemonStopWaitSeconds = 135
    $daemonExitWaitSeconds = 20
    $stopMobeDaemon = {
        param([string]$dir)
        $mobeCmd = Join-Path $dir 'Scripts\mobe.exe'
        if (-not (Test-Path -LiteralPath $mobeCmd -PathType Leaf)) {
            $found = Get-Command mobe -ErrorAction SilentlyContinue
            if (-not $found) {
                return $false
            }
            $mobeCmd = $found.Source
        }
        $proc = $null
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            if ($mobeCmd -match '\.(?:cmd|bat)$') {
                $psi.FileName = 'cmd.exe'
                $psi.Arguments = '/c ""' + $mobeCmd + '" daemon stop --json"'
            } else {
                $psi.FileName = $mobeCmd
                $psi.Arguments = 'daemon stop --json'
            }
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $proc = [System.Diagnostics.Process]::Start($psi)
            if ($null -eq $proc) {
                return $false
            }
            $outTask = $proc.StandardOutput.ReadToEndAsync()
            $errTask = $proc.StandardError.ReadToEndAsync()
            if (-not $proc.WaitForExit($daemonStopWaitSeconds * 1000)) {
                try { $proc.Kill() } catch {}
                return $false
            }
            try { $null = $outTask.Wait(2000); $null = $errTask.Wait(2000) } catch {}
            return ($proc.ExitCode -eq 0)
        } catch {
            return $false
        } finally {
            if ($null -ne $proc) {
                $proc.Dispose()
            }
        }
    }
    $pythonArgs = @()
    if ($wheel -cmatch '-cp312-abi3-') { $pythonArgs = @('--python', '3.12') }
    $replacement = $null
    $originalRoot = & $getToolDir
    $originalTool = Join-Path $originalRoot 'mobe'
    if ((Test-Path -LiteralPath (Join-Path $originalTool 'uv-receipt.toml')) -or
        (Test-Path -LiteralPath (Join-Path $originalTool 'Scripts/mobe.exe'))) {
        if ((Get-Item -LiteralPath $originalTool).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Cannot replace a linked mobe installation'
        }
        $runtime = & (Join-Path $originalTool 'Scripts/python.exe') -I -B -c 'import sys; print(sys._base_executable)'
        if ($LASTEXITCODE) { throw 'Cannot find the old tool interpreter' }
        $replacement = & $runtime -I -B -S $helper prepare $originalRoot $receiptDir
        if ($LASTEXITCODE -or -not $replacement) { throw 'Cannot protect the existing mobe installation' }
    }
    if (-not $replacement -and ((Test-Path -LiteralPath (Join-Path $temp 'before-download')) -or
        (Test-Path -LiteralPath (Join-Path $receiptDir 'install.json')) -or
        (Test-Path -LiteralPath (Join-Path $receiptDir '.recovery-pending')) -or
        (Test-Path -LiteralPath (Join-Path $receiptDir '.recovery-delegate')))) {
        throw 'Installation incomplete. Run the original mobe command to recover, then retry.'
    }
    $uvCache = [string](& uv cache dir)
    $uvCacheAgain = [string](& uv cache dir)
    if ($LASTEXITCODE -eq 0 -and $uvCache -and $uvCache -ceq $uvCacheAgain) {
        Write-Output 'Downloading the packages first; an installed mobe is not touched until they are complete'
        New-Item -ItemType Directory -Force -Path $uvCache | Out-Null
        $newStage = Join-Path $uvCache ('mi-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
        New-Item -ItemType Directory -Path $newStage | Out-Null
        $fetchStage = $newStage
        $oldPath = $env:PATH
        try {
            $env:UV_TOOL_DIR = Join-Path $fetchStage 'tools'
            $env:UV_TOOL_BIN_DIR = Join-Path $fetchStage 'bin'
            $env:PATH = "$env:UV_TOOL_BIN_DIR;$env:PATH"
            & uv tool install --force @pythonArgs $wheelPath
            $fetched = $LASTEXITCODE -eq 0
        } finally {
            $env:PATH = $oldPath
            $env:UV_TOOL_DIR = $oldToolDirs[0]
            $env:UV_TOOL_BIN_DIR = $oldToolDirs[1]
        }
        if (-not $fetched) {
            throw 'uv tool install failed while downloading the packages; the installed mobe was not changed. Run the installer again when the network works.'
        }
    }
    $daemonStopped = $false
    $stopSucceeded = $false
    $existingToolDir = & $getToolDir
    if ($existingToolDir -cne $originalRoot) { throw 'Tool root changed while downloading' }
    $existingMobeDir = Join-Path $existingToolDir 'mobe'
    $inUseState = & $inspectMobeInUse $existingMobeDir
    if ($inUseState.InUse) {
        Write-Output "mobe is in use; trying to stop the mobe daemon. This can take up to $daemonStopWaitSeconds seconds."
        if (& $stopMobeDaemon $existingMobeDir) {
            $stopSucceeded = $true
            $retestUntil = [DateTime]::UtcNow.AddSeconds($daemonExitWaitSeconds)
            do {
                $inUseState = & $inspectMobeInUse $existingMobeDir
                if (-not $inUseState.InUse) {
                    $daemonStopped = $true
                    break
                }
                Start-Sleep -Milliseconds 250
            } while ([DateTime]::UtcNow -lt $retestUntil)
        }
        if (-not $daemonStopped) {
            $inUseState = & $inspectMobeInUse $existingMobeDir
        }
        if (-not $daemonStopped -and $inUseState.InUse) {
            $lead = if ($stopSucceeded) {
                'Installed files were not changed, but the mobe daemon was stopped.'
            } elseif ($inUseState.Processes.Count -gt 0) {
                'mobe is still running; nothing was changed.'
            } else {
                'A file in the mobe tool folder is in use; nothing was changed.'
            }
            $resume = if ($stopSucceeded) {
                ' or run "mobe daemon start" to resume.'
            } else {
                '.'
            }
            [Console]::Error.WriteLine("mobe install: $lead")
            if ($inUseState.Processes.Count -gt 0) {
                $procList = (@($inUseState.Processes) | ForEach-Object { "$($_.Name) (PID $($_.ProcessId))" }) -join ', '
                $stopCmd = & $formatStopCommand $inUseState.Processes
                [Console]::Error.WriteLine("Still running: $procList. Close agents and the mobe window, run:")
                [Console]::Error.WriteLine($stopCmd)
                [Console]::Error.WriteLine("Then run the installer again$resume")
            } else {
                [Console]::Error.WriteLine("Another program may be using the same file. Restart the computer, do not start mobe first, and run the installer again$resume")
            }
            $alreadyReported = $true
            throw 'mobe is still in use'
        }
    }
    Write-Output "Installing verified $wheel from track $track with uv tool install --force"
    if (-not $replacement -and ((Test-Path -LiteralPath (Join-Path $receiptDir '.recovery-pending')) -or
        (Test-Path -LiteralPath (Join-Path $receiptDir 'install.json')) -or
        (Test-Path -LiteralPath (Join-Path $originalTool 'uv-receipt.toml')))) {
        throw 'Installation changed. Retry the installer.'
    }
    $installed = $false
    $oldPath = $env:PATH
    try {
    if ($replacement) {
        $env:UV_TOOL_DIR = Join-Path $replacement 'tools'
        $env:UV_TOOL_BIN_DIR = Join-Path $replacement 'bin'
        $env:PATH = "$env:UV_TOOL_BIN_DIR;$oldPath"
    }
    if ($fetchStage) {
        & uv tool install --force @pythonArgs --offline $wheelPath
        $installed = $LASTEXITCODE -eq 0
        if (-not $installed) { Write-Output 'Installing from the downloaded packages failed; trying again with the network' }
    }
    if (-not $installed) {
        & uv tool install --force @pythonArgs $wheelPath
        $installed = $LASTEXITCODE -eq 0
    }
    } finally {
        $env:UV_TOOL_DIR = $oldToolDirs[0]
        $env:UV_TOOL_BIN_DIR = $oldToolDirs[1]
        $env:PATH = $oldPath
    }
    if (-not $installed) { throw 'uv tool install failed; the installed mobe was not changed. Run the installer again when the network works.' }
    $version = $wheel -replace '^mobe-', '' -replace '-(?:py3-none|cp312-abi3)-.*$', ''
    $toolDir = $originalRoot
    $toolPython = Join-Path $toolDir 'mobe/Scripts/python.exe'
    if ($replacement) { $toolPython = Join-Path $replacement 'tools/mobe/Scripts/python.exe' }
    if (-not (Test-Path -LiteralPath $toolPython -PathType Leaf)) {
        throw "Missing tool interpreter: $toolPython"
    }
    $installedLines = @(& $toolPython -I -B -c 'import importlib.metadata; print(importlib.metadata.version(''mobe''))')
    if ($LASTEXITCODE -ne 0 -or $installedLines.Count -ne 1) {
        throw "Cannot read installed version from tool interpreter: $toolPython"
    }
    $installed = ([string]$installedLines[0]).Trim()
    if ([string]::IsNullOrEmpty($installed)) {
        throw "Cannot read installed version from tool interpreter: $toolPython"
    }
    if ($installed -cne $version) {
        throw "Installed version mismatch: selected $version, installed $installed"
    }
    New-Item -ItemType Directory -Force -Path $receiptDir | Out-Null
    $receipt = @{ schema = 1; install = @{
        track = $track; method = 'wheel'; installed_at = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        selected_version = $version; installed_version = $installed; wheel_version = $installed
        wheel_asset_name = $wheel; wheel_sha256 = $actual.ToLowerInvariant()
        wheel_sha256_index = $candidates[0].Hash.ToLowerInvariant(); wheel_sha256_match = 'true'
        digest_verification = 'pass'; degraded = 'false'; tool_dir = $toolDir
    } } | ConvertTo-Json -Depth 3 -Compress
    $receiptPath = Join-Path $receiptDir 'install.json'
    $receiptTemp = Join-Path $receiptDir ('.install-' + [Guid]::NewGuid())
    [IO.File]::WriteAllText($receiptTemp, $receipt, (New-Object Text.UTF8Encoding($false)))
    if ($replacement) {
        & $runtime -I -B -S $helper publish $replacement $receiptTemp
        if ($LASTEXITCODE) { throw 'Cannot publish mobe' }
    } else {
        Move-Item -LiteralPath $receiptTemp -Destination $receiptPath -Force
    }
    Write-Output "Installed mobe $installed"
    Write-Output "Receipt: $receiptPath"
    Write-Output "Platform: Windows/$arch"
    if ($daemonStopped) {
        Write-Output 'The running mobe daemon was stopped before updating. Start it again with: mobe daemon start'
    }
    Write-Output 'If mobe is not on PATH, use uv tool update-shell, then open a new terminal.'
    $mobeHome = $env:MOBE_HOME
    if (-not $mobeHome) { $mobeHome = Join-Path $HOME '.mobe' }
    if (-not (Test-Path -LiteralPath $mobeHome -PathType Container)) {
        Write-Output 'Next: run "mobe init", then "mobe login".'
    }
} catch {
    if (-not $alreadyReported) {
        Write-Error "mobe install: $($_.Exception.Message)" -ErrorAction Continue
    }
    exit 1
} finally {
    $env:UV_UNMANAGED_INSTALL = $oldUnmanagedInstall
    if ($fetchStage -and (Test-Path -LiteralPath $fetchStage)) {
        Remove-Item -LiteralPath $fetchStage -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($receiptTemp -and (Test-Path -LiteralPath $receiptTemp)) {
        Remove-Item -LiteralPath $receiptTemp -Force
    }
    if ($temp -and (Test-Path -LiteralPath $temp)) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
