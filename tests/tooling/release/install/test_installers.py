"""Public installer checks: loopback HTTP, fake wheels, never a real install."""
from __future__ import annotations

from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import subprocess
import sys
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[4]
NEXT_STEP_HINT = 'Next: run "mobe init", then "mobe login".'
PLATFORMS = [
    ("Darwin", "arm64", "macosx_13_0_arm64"),
    ("Darwin", "x86_64", "macosx_13_0_x86_64"),
    ("Linux", "x86_64", "manylinux_2_17_x86_64.manylinux2014_x86_64"),
    ("Linux", "aarch64", "manylinux_2_17_aarch64.manylinux2014_aarch64"),
]


@pytest.fixture
def sandbox(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    handler = partial(SimpleHTTPRequestHandler, directory=str(web))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home), "TMPDIR": str(tmp_path),
        "UV_TOOL_DIR": str(home / "tools"), "UV_CACHE_DIR": str(home / "cache"),
        "UV_TOOL_BIN_DIR": str(home / "bin"),
        "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
        "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
        "RECORD": str(tmp_path / "argv"),
        "TEST_OS": "Linux", "TEST_ARCH": "x86_64",
    }
    for name, body in {
        "curl": 'exec "$SYSTEM_CURL" "$@"',
        "uname": 'case "$1" in -s) echo "$TEST_OS";; -m) echo "$TEST_ARCH";; esac',
        "uv": ('printf "%s\\n" "$@" >> "$RECORD"; '
               'if [ "$1 $2" = "tool list" ]; then exit 2; fi; '
               'if [ "$1 $2" = "tool dir" ]; then '
               'printf "%s\\n" "${TEST_TOOL_DIR:-$UV_TOOL_DIR}"; fi; '
               'if [ "$1 $2" = "cache dir" ]; then printf "%s\\n" "$UV_CACHE_DIR"; fi; '
               'exit "${UV_EXIT:-0}"'),
    }.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n", newline="\n")
        path.chmod(0o755)
    tool_python = home / "tools/mobe/bin/python"
    tool_python.parent.mkdir(parents=True)
    tool_python.write_text(
        '#!/bin/sh\nprintf "%s\\n" "${TEST_INSTALLED_VERSION:-0.0.1+gabcdef0}"\n',
        newline="\n",
    )
    tool_python.chmod(0o755)
    yield web, env
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def wheel(web, tag=PLATFORMS[2][2], version="0.0.1+gabcdef0", track="stable", abi="py3-none"):
    directory = web / "wheel" / track
    directory.mkdir(parents=True, exist_ok=True)
    name = f"mobe-{version}-{abi}-{tag}.whl"
    body = b"fake wheel, must only reach stub uv"
    (directory / name).write_bytes(body)
    return name, f"{sha256(body).hexdigest()}  {name}\n"


def shell_root(directory):
    if os.name != "nt":
        return PurePosixPath(directory)
    output = subprocess.check_output(["sh", "-c", "pwd -P"], cwd=directory, text=True)
    return PurePosixPath(output.strip())


def run(env):
    directory = Path(env["TMPDIR"])
    root = shell_root(directory)
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    assert curl, "installer fixture: curl executable missing from the host PATH"
    child_env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    child_env.update(env)
    child_env["SYSTEM_CURL"] = Path(curl).resolve(strict=True).as_posix()
    for key in ("HOME", "TMPDIR", "RECORD", "CURL_RECORD", "UV_TOOL_DIR", "UV_CACHE_DIR",
                "UV_TOOL_BIN_DIR", "BOOTSTRAP_SCRIPT", "BOOTSTRAP_UV"):
        if key in env:
            child_env[key] = str(root / Path(env[key]).relative_to(directory).as_posix())
    command = (
        'PATH="$PWD/bin:/usr/bin:/bin"; export PATH; '
        '"$SYSTEM_CURL" --version >/dev/null || { '
        'printf "installer fixture: cannot execute host curl at %s\\n" "$SYSTEM_CURL" >&2; exit 127; }; '
        'exec sh "$1"'
    )
    return subprocess.run(["sh", "-c", command, "sh", (ROOT / "install.sh").as_posix()],
                          cwd=directory, env=child_env, capture_output=True, text=True, timeout=15)


def sums(web, text, track="stable"):
    (web / "wheel" / track / "SHA256SUMS").write_bytes(text.encode())


@pytest.mark.parametrize("system,arch,tag", PLATFORMS)
@pytest.mark.parametrize(("track", "version"), [("stable", "0.5.5.5"), ("nightly", "0.5.5.5+g1234567")])
def test_native_installer_selects_wheel_and_records_version(sandbox, system, arch, tag, track, version):
    web, env = sandbox
    env.update(TEST_OS=system, TEST_ARCH=arch)
    env.update(MOBE_TRACK=track, TEST_INSTALLED_VERSION=version)
    _, incompatible = wheel(web, "win_amd64", track=track, version=version, abi="cp312-abi3")
    sums(web, incompatible, track)
    refused = run(env)
    assert refused.returncode != 0 and "found 0" in refused.stderr
    assert not Path(env["RECORD"]).exists()
    assert not (Path(env["HOME"]) / ".config/mobe/install.json").exists()

    name, line = wheel(web, tag, track=track, version=version, abi="cp312-abi3")
    sums(web, line, track)
    result = run(env)
    assert result.returncode == 0, result.stderr
    assert f"Installed mobe {version}" in result.stdout.splitlines()
    assert f"Platform: {system}/{arch}" in result.stdout.splitlines()
    receipt = json.loads((Path(env["HOME"]) / ".config/mobe/install.json").read_text())
    assert receipt["install"]["selected_version"] == version
    assert receipt["install"]["wheel_asset_name"] == name
    args = Path(env["RECORD"]).read_text().splitlines()
    assert "--python" in args and "3.12" in args
    assert "cpython>=3.12" not in args


@pytest.mark.parametrize(("problem", "message"), [
    ("ambiguous", "found 2"), ("unsupported-abi", "found 0"),
    ("unsafe-name", "found 0"), ("hash", "SHA-256 mismatch"),
], ids=["ambiguous", "unsupported-abi", "unsafe-name", "hash"])
def test_native_installer_refuses_unsafe_selection(sandbox, problem, message):
    web, env = sandbox
    _, line = wheel(web, abi="cp312-abi3")
    if problem == "ambiguous":
        _, old = wheel(web)
        line += old
    elif problem == "unsupported-abi":
        line = line.replace("cp312-abi3", "cp313-abi3")
    elif problem == "unsafe-name":
        line = line.replace("  mobe-", "  ../mobe-")
    else:
        line = "0" * 64 + line[64:]
    sums(web, line)
    result = run(env)
    assert result.returncode != 0
    assert message in result.stderr
    assert not Path(env["RECORD"]).exists()


@pytest.mark.parametrize("system,arch,tag", PLATFORMS)
@pytest.mark.parametrize("track", ["stable", "nightly", "internal"])
def test_verified_install_and_rerun(sandbox, system, arch, tag, track):
    web, env = sandbox
    env.update(TEST_OS=system, TEST_ARCH=arch)
    if track != "stable":
        env["MOBE_TRACK"] = track
    name, line = wheel(web, tag, track=track)
    # A neighbouring platform must not match. CRLF is accepted.
    _, other = wheel(web, "win_amd64", track=track)
    sums(web, (line + other).replace("\n", "\r\n"), track)
    for _ in range(2):
        result = run(env)
        assert result.returncode == 0, result.stderr
        assert "0.0.1+gabcdef0" in result.stdout
        assert result.stdout.rstrip("\n").endswith(NEXT_STEP_HINT)
    args = Path(env["RECORD"]).read_text().splitlines()
    once = ["tool", "dir", "cache", "dir", "cache", "dir", "tool", "install", "--force", name,
            "tool", "install", "--force", "--offline", name]
    assert [Path(arg).name for arg in args] == once + ["tool", "dir"] + once
    directory = Path(env["TMPDIR"])
    temporary_wheel = PurePosixPath(args[9]).relative_to(shell_root(directory))
    assert not (directory / temporary_wheel).exists(), "temporary wheel must be removed"
    receipt = json.loads((Path(env["HOME"]) / ".config/mobe/install.json").read_text())
    assert receipt["schema"] == 1
    assert receipt["install"]["track"] == track
    assert receipt["install"]["installed_version"] == "0.0.1+gabcdef0"
    assert receipt["install"]["digest_verification"] == "pass"
    assert receipt["install"]["method"] == "wheel"
    assert receipt["install"]["wheel_asset_name"] == name


def test_verified_install_records_absolute_uv_tool_root(sandbox):
    web, env = sandbox
    name, line = wheel(web)
    sums(web, line)
    result = run(env)
    assert result.returncode == 0, result.stderr
    install = json.loads((Path(env["HOME"]) / ".config/mobe/install.json").read_text())["install"]
    tool = Path(env["UV_TOOL_DIR"]).resolve()
    assert install["tool_dir"] == str(shell_root(tool))
    assert (tool / "mobe/bin/python").is_file()
    assert install["selected_version"] == install["installed_version"] == "0.0.1+gabcdef0"
    assert install["wheel_asset_name"] == name
    assert install["wheel_sha256"] == line.split()[0]
    assert install["digest_verification"] == "pass"


@pytest.mark.parametrize("tool_dir", ["relative/tools", "/first/tools\n/second/tools", "/first/../tools"])
@pytest.mark.parametrize("existing", [False, True])
def test_installer_rejects_malformed_uv_tool_dir(sandbox, tool_dir, existing):
    web, env = sandbox
    path = Path(env["HOME"]) / ".config/mobe/install.json"
    if existing:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"original")
    _, line = wheel(web)
    sums(web, line)
    env["TEST_TOOL_DIR"] = tool_dir
    result = run(env)
    assert result.returncode != 0
    assert "uv tool dir" in result.stderr
    assert "absolute" in result.stderr
    if existing:
        assert path.read_bytes() == b"original"
    else:
        assert not path.exists()


def test_installer_requires_the_tool_environment_interpreter(sandbox):
    web, env = sandbox
    _, line = wheel(web)
    sums(web, line)
    Path(env["UV_TOOL_DIR"], "mobe/bin/python").unlink()
    result = run(env)
    assert result.returncode != 0
    assert "tool interpreter" in result.stderr
    assert "mobe/bin/python" in result.stderr
    assert not (Path(env["HOME"]) / ".config/mobe/install.json").exists()


def test_download_encodes_local_version_plus(sandbox):
    web, env = sandbox
    name, line = wheel(web)
    sums(web, line)
    record = Path(env["TMPDIR"]) / "curl-argv"
    env["CURL_RECORD"] = str(record)
    stub = Path(env["TMPDIR"]) / "bin" / "curl"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$CURL_RECORD"\nexec "$SYSTEM_CURL" "$@"\n',
                    newline="\n")
    stub.chmod(0o755)
    result = run(env)
    assert result.returncode == 0, result.stderr
    argv = record.read_text().splitlines()
    urls = [arg for arg in argv if arg.startswith("http:")]
    assert "%2B" in urls[-1] and "+" not in urls[-1]
    outputs = [PurePosixPath(argv[i + 1]) for i, arg in enumerate(argv) if arg == "--output"]
    assert [path.name for path in outputs] == ["SHA256SUMS", name]
    assert outputs[0].parent == outputs[1].parent
    assert outputs[0].parent.parent == shell_root(Path(env["TMPDIR"]))
    receipt = json.loads((Path(env["HOME"]) / ".config/mobe/install.json").read_text())["install"]
    assert receipt["wheel_sha256"] == sha256((web / "wheel/stable" / name).read_bytes()).hexdigest()
    assert "[Uri]::EscapeDataString($wheel)" in (ROOT / "install.ps1").read_text()


@pytest.mark.parametrize("scenario,message", [
    ("missing", "SHA256SUMS missing for track stable (HTTP 404)"),
    ("hash", "SHA-256 mismatch"),
    ("two", "Expected exactly one wheel"),
    ("none", "Expected exactly one wheel"),
    ("unknown", "Unsupported platform: Linux/riscv64"),
    ("bad-track", "Invalid MOBE_TRACK"),
    ("missing-wheel", "Wheel download failed"),
    ("install-fails", "uv tool install failed"),
])
def test_fail_closed(sandbox, scenario, message):
    web, env = sandbox
    name, line = wheel(web)
    if scenario == "hash":
        line = "0" * 64 + line[64:]
    if scenario == "two":
        _, extra = wheel(web, version="0.0.2+gabcdef0")
        line += extra
    if scenario == "none":
        _, line = wheel(web, "win_amd64")
    if scenario == "unknown":
        env["TEST_ARCH"] = "riscv64"
    if scenario == "bad-track":
        env["MOBE_TRACK"] = "stabel"
    if scenario == "missing-wheel":
        (web / "wheel/stable" / name).unlink()
    if scenario == "install-fails":
        env["UV_EXIT"] = "7"
    if scenario != "missing":
        sums(web, line)
    result = run(env)
    assert result.returncode != 0
    assert message in result.stderr
    if scenario != "install-fails":
        assert not Path(env["RECORD"]).exists()


@pytest.mark.parametrize("bootstrap_fails", [False, True])
def test_missing_uv_bootstraps_official_installer_with_notice(sandbox, bootstrap_fails):
    web, env = sandbox
    _, line = wheel(web)
    sums(web, line)
    bin_dir = Path(env["TMPDIR"]) / "bin"
    uv_stub = bin_dir / "uv-stub"
    (bin_dir / "uv").rename(uv_stub)
    installer = bin_dir / "fake-installer.sh"
    installer.write_text('#!/bin/sh\nexit 9\n' if bootstrap_fails else
                         '#!/bin/sh\nmkdir -p "$UV_UNMANAGED_INSTALL"\n'
                         'cp "$BOOTSTRAP_UV" "$UV_UNMANAGED_INSTALL/uv"\n', newline="\n")
    curl = bin_dir / "curl"
    curl.write_text('#!/bin/sh\noutput=""; prev=""; url=""\n'
                    'for arg do [ "$prev" != --output ] || output=$arg; prev=$arg; url=$arg; done\n'
                    'if [ "$url" = https://astral.sh/uv/install.sh ]; then\n'
                    '  cp "$BOOTSTRAP_SCRIPT" "$output"\n'
                    'else exec "$SYSTEM_CURL" "$@"; fi\n', newline="\n")
    curl.chmod(0o755)
    env.update(BOOTSTRAP_SCRIPT=str(installer), BOOTSTRAP_UV=str(uv_stub))
    result = run(env)
    assert "Installing uv from https://astral.sh/uv/install.sh" in result.stdout
    assert str(shell_root(Path(env["HOME"])) / ".local/bin") in result.stdout
    if bootstrap_fails:
        assert result.returncode != 0
        assert "uv bootstrap failed" in result.stderr
        assert not Path(env["RECORD"]).exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (Path(env["HOME"]) / ".local/bin/uv").exists()


def test_installed_version_must_match_verified_selection(sandbox):
    web, env = sandbox
    _, line = wheel(web)
    sums(web, line)
    env["TEST_INSTALLED_VERSION"] = "0.0.9"
    result = run(env)
    assert result.returncode != 0
    assert "Installed version mismatch" in result.stderr
    assert "Installed mobe" not in result.stdout


def test_installers_print_next_step_hint_without_running_it():
    for name in ("install.sh", "install.ps1"):
        text = (ROOT / name).read_text()
        assert NEXT_STEP_HINT in text
        for line in text.splitlines():
            if NEXT_STEP_HINT in line:
                continue
            assert not re.search(r"mobe(\.exe)?['\"]?\s+init\b", line), (name, line)


def test_posix_syntax():
    subprocess.run(["sh", "-n", str(ROOT / "install.sh")], check=True)


def test_powershell_static_contract():
    text = (ROOT / "install.ps1").read_text()
    for token in ["MOBE_TRACK", "MOBE_DL_BASE", "SHA256SUMS", "win_amd64",
                  "Get-FileHash", "SHA256", "tool install --force", "finally",
                  "SHA-256 mismatch", "Expected exactly one wheel", "$LASTEXITCODE",
                  "importlib.metadata", "ConvertTo-Json", "install.json", "installed_version",
                  "https://astral.sh/uv/install.ps1", "UV_UNMANAGED_INSTALL"]:
        assert token in text
    ps_code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    sh_text = (ROOT / "install.sh").read_text()
    sh_code = "\n".join(line for line in sh_text.splitlines() if not line.lstrip().startswith("#"))
    assert "tool list" not in ps_code
    assert "tool list" not in sh_code
    assert "importlib.metadata" in sh_code
    assert "Invoke-Expression" not in text
    assert "https://dl.hyprial.com" in text


def test_powershell_parse_when_available():
    # Availability is reported separately in evidence; not a skipped runtime claim.
    executable = shutil.which("pwsh")
    if executable is None:
        assert (ROOT / "install.ps1").exists()
        return
    subprocess.run([executable, "-NoProfile", "-NonInteractive", "-Command",
                    "$tokens=$null; $errors=$null; "
                    "[System.Management.Automation.Language.Parser]::ParseFile("
                    f"'{ROOT / 'install.ps1'}',[ref]$tokens,[ref]$errors) > $null; "
                    "if ($errors.Count) { $errors; exit 1 }"],
                   env={**os.environ, "HOME": "/tmp/hr-install-pwsh-parse"}, check=True)

@pytest.mark.parametrize("version", ["0.5.5.5", "0.5.5.5+g1234567"])
def test_powershell_installer_matches_track_wheel_names(version):
    text = (ROOT / "install.ps1").read_text()
    pattern = re.search(r"if \(\$line -cmatch '([^']+)'\)", text).group(1)
    name = f"mobe-{version}-cp312-abi3-win_amd64.whl"
    match = re.fullmatch(pattern, "1" * 64 + "  " + name)
    assert match and match.group(2) == name


def _populate_fake_mobe_venv(mobe_dir: Path, version: str) -> None:
    import stat

    if mobe_dir.exists():
        for item in mobe_dir.rglob("*"):
            if item.is_file():
                os.chmod(item, stat.S_IWRITE | stat.S_IREAD)
        shutil.rmtree(mobe_dir)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(mobe_dir)], check=True, timeout=60)
    dist = mobe_dir / "Lib" / "site-packages" / f"mobe-{version}.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: mobe\nVersion: {version}\n", encoding="utf-8")


def _write_fake_install_helper(path: Path, mobe_dir: Path, version: str) -> None:
    path.write_text(
        "import os, pathlib, shutil, stat, subprocess, sys\n"
        f"d = pathlib.Path({str(mobe_dir)!r})\n"
        "if d.exists():\n"
        "    for p in d.rglob('*'):\n"
        "        if p.is_file(): os.chmod(p, stat.S_IWRITE | stat.S_IREAD)\n"
        "    shutil.rmtree(d)\n"
        "subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(d)], check=True)\n"
        f"m = d / 'Lib' / 'site-packages' / 'mobe-{version}.dist-info'\n"
        "m.mkdir(parents=True, exist_ok=True)\n"
        f"(m / 'METADATA').write_text('Metadata-Version: 2.1\\nName: mobe\\nVersion: {version}\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )


@pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 requires Windows amd64")
@pytest.mark.parametrize(("track", "version"), [("stable", "0.5.5.5"), ("nightly", "0.5.5.5+g1234567")])
def test_powershell_verified_install_and_receipt(sandbox, tmp_path, track, version):
    web, isolated = sandbox
    name, line = wheel(web, "win_amd64", track=track, version=version, abi="cp312-abi3")
    sums(web, line, track)
    tool_dir = tmp_path / "tools"
    _populate_fake_mobe_venv(tool_dir / "mobe", version)
    stub = tmp_path / "bin" / "uv.cmd"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        f'@echo off\r\nif "%2"=="list" exit /b 2\r\n'
        f'if "%2"=="dir" echo {tool_dir}\r\nexit /b 0\r\n'
    )
    env = {
        **os.environ, **isolated, "USERPROFILE": isolated["HOME"],
        "XDG_CONFIG_HOME": str(tmp_path / "config"), "TEMP": str(tmp_path),
        "TMP": str(tmp_path), "TEST_VERSION": version, "MOBE_TRACK": track,
        "PATH": str(stub.parent) + os.pathsep + os.environ["PATH"],
    }
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                             "Bypass", "-File", str(ROOT / "install.ps1")],
                            capture_output=True, text=True, env=env, timeout=45)
    assert result.returncode == 0, result.stderr
    assert f"Installed mobe {version}" in result.stdout.splitlines()
    assert "Platform: Windows/AMD64" in result.stdout.splitlines()
    receipt = json.loads((tmp_path / "config/mobe/install.json").read_text())["install"]
    assert receipt["track"] == track
    assert receipt["installed_version"] == version
    assert receipt["wheel_asset_name"] == name
    assert receipt["wheel_sha256"] == line.split()[0]


def test_powershell_in_use_guard_static_contract():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    verify_idx = text.index("SHA-256 mismatch")
    install_idx = text.index("& uv tool install --force @pythonArgs --offline $wheelPath")
    guard_idx = text.index("[IO.FileShare]::None")
    assert verify_idx < guard_idx < install_idx
    for token in (
        "Get-CimInstance Win32_Process",
        "ExecutablePath",
        "CommandLine",
        "'.exe', '.dll', '.pyd'",
        "[IO.FileAttributes]::ReadOnly",
        "[IO.FileAccess]::Read",
        "[IO.FileAccess]::ReadWrite",
        "[IO.File]::Open",
        "daemon stop --json",
        "WaitForExit",
        "mobe is still running; nothing was changed.",
        "Installed files were not changed, but the mobe daemon was stopped.",
        "Another program may be using the same file.",
        "Restart the computer, do not start mobe first",
        "Close agents and the mobe window",
        "PID $($_.ProcessId)",
        "[Console]::Error.WriteLine($stopCmd)",
        'Write-Error "mobe install: $($_.Exception.Message)" -ErrorAction Continue',
        "mobe daemon start",
    ):
        assert token in text, token
    assert "[\\/]tools[\\/]mobe[\\/]" not in text
    assert text.count("Stop-Process") == 1
    assert "&&" not in text
    assert "||" not in text
    assert "??" not in text
    assert "-Include" not in text
    for line in text.splitlines():
        if "mobe daemon start" in line:
            assert "Write-Output" in line or "to resume" in line
    assert "Get-CimInstance" not in (ROOT / "install.sh").read_text(encoding="utf-8")


def test_powershell_stop_command_holds_only_process_identities():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    command = next(line for line in text.splitlines() if "return 'Get-CimInstance Win32_Process" in line)
    assert "$_.CreationDate.Ticks" in command and "' + $targets + '" in command
    for token in ("$_.Name", "ExecutablePath", "CommandLine", "-match"):
        assert token not in command, token
    assert "mobe\\.cli" not in text


def test_powershell_daemon_stop_waits_follow_the_teardown_budget():
    budget = runpy.run_path(str(ROOT / "src/mobe/kernel/impl/contracts/daemon/daemon_teardown.py"))
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    stop_wait = int(re.search(r"(?m)^\s*\$daemonStopWaitSeconds = (\d+)$", text).group(1))
    exit_wait = int(re.search(r"(?m)^\s*\$daemonExitWaitSeconds = (\d+)$", text).group(1))
    assert stop_wait == budget["TEARDOWN_BUDGETED_SECONDS"] + 30
    assert exit_wait == budget["DAEMON_EXIT_BACKSTOP_SECONDS"] + 5
    assert "WaitForExit($daemonStopWaitSeconds * 1000)" in text
    assert "This can take up to $daemonStopWaitSeconds seconds." in text


def test_powershell_stop_command_ends_only_the_listed_processes(tmp_path):
    shells = [s for s in (shutil.which("pwsh"), shutil.which("powershell")) if s]
    if not shells:
        return
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    blocks = "".join(
        re.search(rf"(?ms)^    \${name} = \{{\n.*?^    \}}\n", text).group(0)
        for name in ("formatDirRegex", "inspectMobeInUse", "formatStopCommand")
    )
    mobe_dir = tmp_path / "o'brien \u5de5\u5177 dir" / "mobe"
    mobe_dir.mkdir(parents=True)
    quoted = str(mobe_dir).replace("'", "''")
    script = tmp_path / "stop-command.ps1"
    script.write_text(f"""Set-StrictMode -Version Latest
$dir = '{quoted}'
function New-Row($id, $name, $exe, $line, $created) {{
    [PSCustomObject]@{{ ProcessId = $id; Name = $name; ExecutablePath = $exe; CommandLine = $line; CreationDate = $created }}
}}
function Get-CimInstance {{ $script:rows }}
function Stop-Process {{ param($Id) Write-Output "ended:$Id" }}
{blocks}
$then = [DateTime]'2026-01-02T03:04:05.123456'
$ours = New-Row 900101 'python.exe' $null "python $dir/x.py" $then
$undated = New-Row 900102 'pythonw.exe' $null "pythonw $dir/y.py" $null
$versioned = New-Row 900103 'python3.12.exe' "$dir\\Scripts\\python3.12.exe" 'python3.12' $then
$reused = New-Row 900104 'mobe.exe' $null "mobe $dir/z" $then
$gone = New-Row 900105 'python.exe' $null "python $dir/w.py" $then
$other = New-Row 900201 'python.exe' 'C:\\other\\python.exe' 'python -m mobe.cli daemon run' $then
$rows = @($ours, $undated, $versioned, $reused, $gone, $other)
$state = & $inspectMobeInUse $dir
Write-Output ('listed:' + ((@($state.Processes) | ForEach-Object {{ $_.ProcessId }}) -join ','))
$command = & $formatStopCommand $state.Processes
$later = New-Row 900104 'python.exe' $null "python $dir/z" $then.AddSeconds(1)
$rows = @($ours, $undated, $versioned, $later, $other)
Set-StrictMode -Off
& ([ScriptBlock]::Create($command))
""", encoding="utf-8-sig")
    expected = [900101, 900102, *([900103] if sys.platform == "win32" else []), 900104, 900105]
    for shell in shells:
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(script)], capture_output=True, text=True, timeout=60,
                                env={**os.environ, "HOME": str(tmp_path)})
        assert result.returncode == 0, result.stderr
        lines = result.stdout.splitlines()
        assert lines[0] == "listed:" + ",".join(map(str, expected))
        assert lines[1:] == [f"ended:{pid}" for pid in expected if pid not in (900104, 900105)]


def _snapshot_tree(root: Path) -> dict[str, tuple[bytes, int]]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mode)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 requires Windows amd64")
@pytest.mark.parametrize("case", [
    "no-install",
    "free-folder",
    "readonly-unused",
    "held-by-process",
    "damaged-install-held",
    "freed-by-stop",
    "slow-stop",
    "slow-exit",
    "not-freed-by-stop",
    "broken-mobe",
    "file-locked-other-program",
    "file-locked-other-program-after-stop",
])
def test_powershell_in_use_guard_runtime(tmp_path, case):
    import stat
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    web = tmp_path / "web"
    version = "0.5.6.3"
    whl_name, whl_line = wheel(web, "win_amd64", track="stable", version=version, abi="cp312-abi3")
    whl_body = (web / "wheel/stable" / whl_name).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/wheel/stable/SHA256SUMS":
                body = whl_line.encode()
            elif self.path == f"/wheel/stable/{whl_name}":
                body = whl_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    holder = None
    try:
        shells = [s for s in dict.fromkeys((shutil.which("powershell"), shutil.which("pwsh"))) if s]
        assert shells
        for idx, shell in enumerate(shells):
            run_dir = (tmp_path / f"run-{idx}").resolve()
            tool_dir = run_dir / "custom-uv-dir"
            mobe_dir = tool_dir / "mobe"
            bin_dir = run_dir / "bin"
            bin_dir.mkdir(parents=True)
            uv_log = run_dir / "uv.log"
            mobe_log = run_dir / "mobe.log"
            stop_flag = run_dir / "stop.flag"
            ready_flag = run_dir / "ready.flag"
            held_file = mobe_dir / "Scripts" / "python.exe" if case == "damaged-install-held" else mobe_dir / "Lib" / "native.pyd"

            if case == "damaged-install-held":
                (mobe_dir / "Scripts").mkdir(parents=True)
                held_file.write_bytes(b"damaged-leftover-python")
            elif case != "no-install":
                (mobe_dir / "Scripts").mkdir(parents=True)
                (mobe_dir / "Lib").mkdir(parents=True)
                (mobe_dir / "Scripts" / "python.exe").write_bytes(b"old-python")
                (mobe_dir / "Lib" / "helper.dll").write_bytes(b"old-dll")
                held_file.write_bytes(b"old-pyd")
                if case == "readonly-unused":
                    for target in (mobe_dir / "Scripts" / "python.exe", mobe_dir / "Lib" / "helper.dll", held_file):
                        os.chmod(target, stat.S_IREAD)

            fake_install = run_dir / "fake_install.py"
            _write_fake_install_helper(fake_install, mobe_dir, version)
            (bin_dir / "uv.cmd").write_text(
                f'@echo off\r\necho %*>>"{uv_log}"\r\n'
                f'if "%1"=="cache" (echo {run_dir}\\cache& exit /b 0)\r\n'
                f'if "%2"=="dir" (echo {tool_dir}& exit /b 0)\r\n'
                f'echo "%UV_TOOL_DIR%"| findstr /L /C:"\\cache\\mi-" >nul && exit /b 0\r\n'
                f'if "%2"=="list" exit /b 2\r\n'
                f'if "%2"=="install" goto do_install\r\n'
                f'exit /b 0\r\n'
                f':do_install\r\n'
                f'"{sys.executable}" "{fake_install}"\r\n'
                f'exit /b %ERRORLEVEL%\r\n'
            )

            if case in ("freed-by-stop", "slow-stop", "slow-exit"):
                delay = f'"{sys.executable}" -c "import time; time.sleep(20)"\r\n' if case == "slow-stop" else ""
                (bin_dir / "mobe.cmd").write_text(
                    f'@echo off\r\necho %*>>"{mobe_log}"\r\n{delay}'
                    f'echo stop>"{stop_flag}"\r\necho {{"ok":true}}\r\nexit /b 0\r\n'
                )
            elif case in ("not-freed-by-stop", "file-locked-other-program-after-stop"):
                (bin_dir / "mobe.cmd").write_text(
                    f'@echo off\r\necho %*>>"{mobe_log}"\r\necho {{"ok":true}}\r\nexit /b 0\r\n'
                )
            elif case == "broken-mobe":
                (bin_dir / "mobe.cmd").write_text(
                    f'@echo off\r\necho %*>>"{mobe_log}"\r\necho broken 1>&2\r\nexit /b 1\r\n'
                )

            holder_pid = None
            file_only_cases = ("file-locked-other-program", "file-locked-other-program-after-stop")
            process_cases = ("held-by-process", "damaged-install-held", "not-freed-by-stop", "broken-mobe")
            if case in (*process_cases, "freed-by-stop", "slow-stop", "slow-exit", *file_only_cases):
                if case in file_only_cases:
                    holder_env = {
                        **os.environ,
                        "LOCK_TARGET": str(held_file),
                        "LOCK_READY": str(ready_flag),
                        "LOCK_STOP": str(stop_flag),
                    }
                    holder = subprocess.Popen(
                        [
                            sys.executable, "-c",
                            "import os, pathlib, time; "
                            "f = open(os.environ['LOCK_TARGET'], 'rb'); "
                            "pathlib.Path(os.environ['LOCK_READY']).write_text('ok'); "
                            "stop = pathlib.Path(os.environ['LOCK_STOP']); "
                            "deadline = time.monotonic() + 90; "
                            "\nwhile not stop.exists() and time.monotonic() < deadline: time.sleep(0.05)\n"
                            "f.close()",
                        ],
                        env=holder_env,
                    )
                else:
                    holder = subprocess.Popen([
                        sys.executable, "-c",
                        "import pathlib, time; "
                        f"f = open(r'{held_file}', 'rb'); "
                        f"pathlib.Path(r'{ready_flag}').write_text('ok'); "
                        f"stop = pathlib.Path(r'{stop_flag}'); "
                        "deadline = time.monotonic() + 90; "
                        "\nwhile not stop.exists() and time.monotonic() < deadline: time.sleep(0.05)\n"
                        f"time.sleep({17 if case == 'slow-exit' else 0}); f.close()",
                    ])
                holder_pid = holder.pid
                deadline = time.monotonic() + 10
                while not ready_flag.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                assert ready_flag.exists()

            before = _snapshot_tree(mobe_dir)
            home = run_dir / "home"
            home.mkdir()
            clean_path = os.pathsep.join(
                p for p in os.environ["PATH"].split(os.pathsep)
                if p and not (Path(p) / "mobe.exe").exists() and not (Path(p) / "mobe.cmd").exists()
            )
            env = {
                **os.environ,
                "HOME": str(home), "USERPROFILE": str(home),
                "XDG_CONFIG_HOME": str(run_dir / "config"), "TEMP": str(run_dir), "TMP": str(run_dir),
                "MOBE_TRACK": "stable", "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
                "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
                "PATH": str(bin_dir) + os.pathsep + clean_path,
            }
            try:
                result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                         "Bypass", "-File", str(ROOT / "install.ps1")],
                                        capture_output=True, text=True, env=env, timeout=120)
            finally:
                if holder is not None:
                    stop_flag.write_text("cleanup")
                    holder.wait(timeout=30)
                    holder = None
                if case == "readonly-unused":
                    for target in (mobe_dir / "Scripts" / "python.exe", mobe_dir / "Lib" / "helper.dll", held_file):
                        if target.exists():
                            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)

            if case in (*process_cases, *file_only_cases):
                assert result.returncode != 0
                assert _snapshot_tree(mobe_dir) == before
                assert "--offline" not in uv_log.read_text()
                assert not (run_dir / "config/mobe/install.json").exists()
                if case in ("not-freed-by-stop", "file-locked-other-program-after-stop"):
                    assert "Installed files were not changed, but the mobe daemon was stopped." in result.stderr
                    assert "nothing was changed" not in result.stderr
                    assert "mobe daemon start" in result.stderr
                    assert mobe_log.read_text().splitlines() == ["daemon stop --json"]
                else:
                    assert "nothing was changed" in result.stderr
                    assert "mobe daemon was stopped" not in result.stderr
                    if case == "broken-mobe":
                        assert mobe_log.read_text().splitlines() == ["daemon stop --json"]
                    else:
                        assert not mobe_log.exists()
                if case in file_only_cases:
                    assert "Another program may be using the same file." in result.stderr
                    assert "Restart the computer, do not start mobe first" in result.stderr
                    assert "Get-CimInstance Win32_Process" not in result.stderr
                else:
                    assert f"(PID {holder_pid})" in result.stderr
                    assert "ready.flag" not in result.stderr
                    cmd_lines = [
                        line for line in result.stderr.splitlines()
                        if line.startswith("Get-CimInstance Win32_Process")
                    ]
                    assert len(cmd_lines) == 1
                    assert cmd_lines[0].endswith("-ErrorAction SilentlyContinue }")
                    assert f"'{holder_pid}:" in cmd_lines[0]
                    assert "custom-uv-dir" not in cmd_lines[0]
            else:
                assert result.returncode == 0, result.stderr
                assert "tool install" in uv_log.read_text()
                assert (run_dir / "config/mobe/install.json").exists()
                if case in ("freed-by-stop", "slow-stop", "slow-exit"):
                    assert "This can take up to 135 seconds." in result.stdout
                    assert mobe_log.read_text().splitlines() == ["daemon stop --json"]
                    assert "mobe daemon start" in result.stdout
                else:
                    assert not mobe_log.exists()
                    assert "mobe daemon start" not in result.stdout
    finally:
        if holder is not None:
            holder.kill()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 requires Windows amd64")
@pytest.mark.parametrize("shell_name", ["powershell", "pwsh"])
def test_powershell_printed_stop_command_frees_install_and_rerun_succeeds(tmp_path, shell_name):
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    web = tmp_path / "web"
    version = "0.5.6.3"
    whl_name, whl_line = wheel(web, "win_amd64", track="stable", version=version, abi="cp312-abi3")
    whl_body = (web / "wheel/stable" / whl_name).read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/wheel/stable/SHA256SUMS":
                body = whl_line.encode()
            elif self.path == f"/wheel/stable/{whl_name}":
                body = whl_body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    holder = None
    unrelated = None
    versioned = None
    try:
        shell = shutil.which(shell_name)
        if not shell:
            return
        run_dir = (tmp_path / "ps51-recover").resolve()
        tool_dir = run_dir / "custom-uv-dir"
        mobe_dir = tool_dir / "mobe"
        bin_dir = run_dir / "bin"
        bin_dir.mkdir(parents=True)
        (mobe_dir / "Scripts").mkdir(parents=True)
        (mobe_dir / "Lib").mkdir(parents=True)
        (mobe_dir / "Scripts" / "python.exe").write_bytes(b"old-python")
        held_file = mobe_dir / "Lib" / "native.pyd"
        held_file.write_bytes(b"old-pyd")
        uv_log = run_dir / "uv.log"
        ready_flag = run_dir / "ready.flag"
        fake_install = run_dir / "fake_install.py"
        _write_fake_install_helper(fake_install, mobe_dir, version)
        (bin_dir / "uv.cmd").write_text(
            f'@echo off\r\necho %*>>"{uv_log}"\r\n'
            f'if "%1"=="cache" (echo {run_dir}\\cache& exit /b 0)\r\n'
            f'if "%2"=="dir" (echo {tool_dir}& exit /b 0)\r\n'
            f'echo "%UV_TOOL_DIR%"| findstr /L /C:"\\cache\\mi-" >nul && exit /b 0\r\n'
            f'if "%2"=="list" exit /b 2\r\n'
            f'if "%2"=="install" goto do_install\r\n'
            f'exit /b 0\r\n'
            f':do_install\r\n'
            f'"{sys.executable}" "{fake_install}"\r\n'
            f'exit /b %ERRORLEVEL%\r\n'
        )
        holder = subprocess.Popen([
            sys.executable, "-c",
            "import pathlib, time; "
            f"f = open(r'{held_file}', 'rb'); "
            f"pathlib.Path(r'{ready_flag}').write_text('ok'); "
            "time.sleep(60); f.close()",
        ])
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "mobe.cli"])
        odd_exe = mobe_dir / "Scripts" / "python3.12.exe"
        shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", odd_exe)
        versioned = subprocess.Popen([str(odd_exe), "-n", "120", "localhost"], stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while not ready_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready_flag.exists()

        before = _snapshot_tree(mobe_dir)
        home = run_dir / "home"
        home.mkdir()
        clean_path = os.pathsep.join(
            p for p in os.environ["PATH"].split(os.pathsep)
            if p and not (Path(p) / "mobe.exe").exists() and not (Path(p) / "mobe.cmd").exists()
        )
        env = {
            **os.environ,
            "HOME": str(home), "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(run_dir / "config"), "TEMP": str(run_dir), "TMP": str(run_dir),
            "MOBE_TRACK": "stable", "MOBE_DL_BASE": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
            "PATH": str(bin_dir) + os.pathsep + clean_path,
        }
        first = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                "Bypass", "-File", str(ROOT / "install.ps1")],
                               capture_output=True, text=True, env=env, timeout=45)
        assert first.returncode == 1
        assert _snapshot_tree(mobe_dir) == before
        cmd_lines = [line for line in first.stderr.splitlines() if line.startswith("Get-CimInstance Win32_Process")]
        assert len(cmd_lines) == 1, first.stderr
        stop_command = cmd_lines[0]
        assert stop_command.endswith("-ErrorAction SilentlyContinue }")
        assert versioned.poll() is None
        assert f"python3.12.exe (PID {versioned.pid})" in first.stderr
        assert set(re.findall(r"'(\d+):\d*'", stop_command)) == set(re.findall(r"\(PID (\d+)\)", first.stderr))

        subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", stop_command],
                       check=True, capture_output=True, text=True, timeout=30)
        holder.wait(timeout=10)
        versioned.wait(timeout=10)
        assert unrelated.poll() is None

        second = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                                 "Bypass", "-File", str(ROOT / "install.ps1")],
                                capture_output=True, text=True, env=env, timeout=45)
        assert second.returncode == 0, second.stderr
        assert "tool install" in uv_log.read_text()
        receipt = json.loads((run_dir / "config/mobe/install.json").read_text())["install"]
        assert receipt["installed_version"] == version
    finally:
        for proc in (holder, unrelated, versioned):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
