# Decisions:
# - Real macOS integration test compiles two genuine arm64 Mach-O binaries
#   (one executable helper and one dynamic library) with /usr/bin/clang,
#   packages them in a wheel alongside a pure-Python dependency wheel, expands
#   both via expand_wheel, ad-hoc signs every Mach-O in the expanded tree with
#   /usr/bin/codesign --force --sign -, rebuilds both wheels from read-only
#   expanded trees via rebuild_wheel, installs via genuine stock `uv tool
#   install --offline --no-index --no-config --no-python-downloads`, verifies
#   `codesign --verify --strict` on EVERY installed Mach-O, and executes the
#   installed console script to prove both binaries run and exec modes survive.
# - Uses strictly throwaway HOME, XDG_*, UV_CACHE_DIR, UV_TOOL_DIR, and
#   UV_TOOL_BIN_DIR inside pytest's tmp_path without touching production homes
#   or credentials.
"""macOS post-sign rebuild and genuine stock uv offline install integration tests."""

from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ._helpers import (
    build_wheel_zip,
    set_tree_readonly,
    sha256_hex,
    snapshot_tree,
)

THIN_MACHO_MAGIC = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
}
FAT_MACHO_MAGIC = {b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}


def _is_macho(path: Path) -> bool:
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return False
    with path.open("rb") as stream:
        head = stream.read(8)
    if head[:4] in THIN_MACHO_MAGIC:
        return True
    if head[:4] in FAT_MACHO_MAGIC and len(head) >= 8:
        return 0 < int.from_bytes(head[4:8], "big") < 30
    return False


def _find_macho_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for current, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            candidate = Path(current) / name
            if _is_macho(candidate):
                found.append(candidate)
    return sorted(found)


def _compile_native_binaries(build_dir: Path) -> tuple[bytes, bytes]:
    build_dir.mkdir(parents=True, exist_ok=True)
    helper_src = build_dir / "helper.c"
    helper_src.write_text(
        "#include <stdio.h>\n"
        "int main(void) {\n"
        '    puts("native-helper-ok");\n'
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    helper_bin = build_dir / "demo-helper"
    subprocess.run(
        ["/usr/bin/clang", "-O2", "-o", str(helper_bin), str(helper_src)],
        check=True,
        capture_output=True,
        text=True,
    )

    lib_src = build_dir / "libdemo.c"
    lib_src.write_text(
        "int demo_add(int a, int b) {\n"
        "    return a + b;\n"
        "}\n",
        encoding="utf-8",
    )
    lib_bin = build_dir / "libdemo.dylib"
    subprocess.run(
        ["/usr/bin/clang", "-O2", "-dynamiclib", "-o", str(lib_bin), str(lib_src)],
        check=True,
        capture_output=True,
        text=True,
    )
    for binary in (helper_bin, lib_bin):
        subprocess.run(
            ["/usr/bin/codesign", "--remove-signature", str(binary)],
            check=True,
            capture_output=True,
            text=True,
        )
    return helper_bin.read_bytes(), lib_bin.read_bytes()


def _wheel_platform_tag() -> str:
    machine = platform.machine()
    if machine == "arm64":
        return "macosx_13_0_arm64"
    return f"macosx_13_0_{machine}"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS codesign and Mach-O verification")
def test_stock_uv_offline_install_of_post_sign_rebuilt_wheel_verifies_every_macho(
    wheels_mod, tmp_path: Path
) -> None:
    uv_bin = shutil.which("uv")
    assert uv_bin is not None, "stock uv binary must be available on PATH"
    assert Path("/usr/bin/clang").is_file(), "/usr/bin/clang is required"
    assert Path("/usr/bin/codesign").is_file(), "/usr/bin/codesign is required"

    helper_bytes, dylib_bytes = _compile_native_binaries(tmp_path / "src")
    plat_tag = _wheel_platform_tag()

    dep_name = "demo_dep-0.2.0-py3-none-any.whl"
    dep_wheel = build_wheel_zip(
        tmp_path / "orig" / dep_name,
        dist="demo_dep",
        version="0.2.0",
        tags=["py3-none-any"],
        files={"demo_dep/__init__.py": b'DEP_TAG = "offline-dep-0.2.0"\n'},
    )

    app_name = f"demo_app-1.0.0-cp312-abi3-{plat_tag}.whl"
    app_dist_info = "demo_app-1.0.0.dist-info"
    app_init = (
        "import ctypes, json, subprocess\n"
        "from pathlib import Path\n"
        "import demo_dep\n"
        "def main() -> None:\n"
        "    pkg = Path(__file__).resolve().parent\n"
        "    out = subprocess.check_output([str(pkg / '_bin' / 'demo-helper')], text=True).strip()\n"
        "    lib = ctypes.CDLL(str(pkg / '_libdemo.dylib'))\n"
        "    lib.demo_add.argtypes = [ctypes.c_int, ctypes.c_int]\n"
        "    lib.demo_add.restype = ctypes.c_int\n"
        "    print(json.dumps({'helper': out, 'sum': lib.demo_add(20, 22), 'dep': demo_dep.DEP_TAG}))\n"
    ).encode("utf-8")
    entry_points = b"[console_scripts]\ndemo-app = demo_app:main\n"
    app_wheel = build_wheel_zip(
        tmp_path / "orig" / app_name,
        dist="demo_app",
        version="1.0.0",
        tags=[f"cp312-abi3-{plat_tag}"],
        purelib=False,
        requires_dist=["demo-dep==0.2.0"],
        files={
            "demo_app/__init__.py": app_init,
            "demo_app/_bin/demo-helper": helper_bytes,
            "demo_app/_libdemo.dylib": dylib_bytes,
            f"{app_dist_info}/entry_points.txt": entry_points,
        },
        exec_files={"demo_app/_bin/demo-helper", "demo_app/_libdemo.dylib"},
    )

    expanded_root = tmp_path / "seed" / "wheels"
    dep_expanded = expanded_root / dep_name
    app_expanded = expanded_root / app_name
    wheels_mod.expand_wheel(dep_wheel, dep_expanded)
    wheels_mod.expand_wheel(app_wheel, app_expanded)

    pre_sign_record = (app_expanded / app_dist_info / "RECORD").read_bytes()
    expanded_machos = _find_macho_files(app_expanded)
    assert [p.relative_to(app_expanded).as_posix() for p in expanded_machos] == [
        "demo_app/_bin/demo-helper",
        "demo_app/_libdemo.dylib",
    ]
    for macho in expanded_machos:
        pre_bytes = macho.read_bytes()
        subprocess.run(
            ["/usr/bin/codesign", "--force", "--sign", "-", str(macho)],
            check=True,
            capture_output=True,
            text=True,
        )
        post_bytes = macho.read_bytes()
        assert len(post_bytes) != len(pre_bytes)
        assert post_bytes != pre_bytes
        subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", "--verbose=2", str(macho)],
            check=True,
            capture_output=True,
            text=True,
        )

    rebuilt_dir = tmp_path / "rebuilt"
    rebuilt_dep = rebuilt_dir / dep_name
    rebuilt_app = rebuilt_dir / app_name
    set_tree_readonly(expanded_root, True)
    try:
        snap_before = snapshot_tree(app_expanded)
        dep_digest = wheels_mod.rebuild_wheel(dep_expanded, rebuilt_dep)
        app_digest = wheels_mod.rebuild_wheel(app_expanded, rebuilt_app)
        app_digest_repeat = wheels_mod.rebuild_wheel(app_expanded, tmp_path / "rebuilt_repeat" / app_name)
        snap_after = snapshot_tree(app_expanded)
    finally:
        set_tree_readonly(expanded_root, False)

    assert snap_before == snap_after
    assert (app_expanded / app_dist_info / "RECORD").read_bytes() == pre_sign_record
    assert dep_digest == sha256_hex(rebuilt_dep)
    assert app_digest == sha256_hex(rebuilt_app)
    assert app_digest == app_digest_repeat

    test_home = tmp_path / "home"
    tool_dir = tmp_path / "uv-tools"
    tool_bin_dir = tmp_path / "uv-bin"
    cache_dir = tmp_path / "uv-cache"
    test_home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/opt/homebrew/bin:/usr/bin:/bin"),
        "HOME": str(test_home),
        "XDG_CONFIG_HOME": str(test_home / ".config"),
        "XDG_DATA_HOME": str(test_home / ".local" / "share"),
        "XDG_CACHE_HOME": str(test_home / ".cache"),
        "UV_NO_CONFIG": "1",
        "UV_CACHE_DIR": str(cache_dir),
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(tool_bin_dir),
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "TMPDIR": str(tmp_path),
    }

    install_result = subprocess.run(
        [
            uv_bin,
            "tool",
            "install",
            "--force",
            "--offline",
            "--no-index",
            "--no-config",
            "--no-python-downloads",
            "--find-links",
            str(rebuilt_dir),
            "--python",
            sys.executable,
            str(rebuilt_app),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_result.returncode == 0, (
        f"uv offline install failed:\nstdout:\n{install_result.stdout}\nstderr:\n{install_result.stderr}"
    )

    site_packages_matches = list((tool_dir / "demo-app").glob("lib/python*/site-packages"))
    assert len(site_packages_matches) == 1
    site_packages = site_packages_matches[0]
    installed_machos = _find_macho_files(site_packages)
    installed_rel = [p.relative_to(site_packages).as_posix() for p in installed_machos]
    assert installed_rel == [
        "demo_app/_bin/demo-helper",
        "demo_app/_libdemo.dylib",
    ]
    for macho in installed_machos:
        verify = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", "--verbose=2", str(macho)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert verify.returncode == 0, f"codesign verify failed for {macho}:\n{verify.stderr}"

    installed_helper = site_packages / "demo_app" / "_bin" / "demo-helper"
    assert stat.S_IMODE(os.lstat(installed_helper).st_mode) & 0o111

    cli_run = subprocess.run(
        [str(tool_bin_dir / "demo-app")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_run.returncode == 0, cli_run.stderr
    assert json.loads(cli_run.stdout) == {
        "helper": "native-helper-ok",
        "sum": 42,
        "dep": "offline-dep-0.2.0",
    }

    tampered_copy = tmp_path / "tampered-helper"
    tampered_copy.write_bytes(installed_helper.read_bytes() + b"\x00")
    tampered_verify = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--strict", str(tampered_copy)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tampered_verify.returncode != 0
