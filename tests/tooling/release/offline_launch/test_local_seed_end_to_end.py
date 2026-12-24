"""End-to-end macOS arm64 offline seed installation tests with stock uv and CPython 3.12.

Decisions:
- Uses a real ad-hoc signed .app bundle containing stock uv and a relocatable
  CPython 3.12 tree copied with materialized regular files (no symlinks).
- Verifies real offline installation under macOS sandbox-exec network denial,
  read-only app bundle handling, sanitized environment, persisted Python and
  uv outside the app, survival after deleting the app bundle, upgrade-guard
  compatibility and controlled post-removal upgrade.
- Also exercises wrong-architecture seeds, missing dependency wheels and
  throwaway homes containing spaces.
"""

from __future__ import annotations

from hashlib import sha256
import importlib.util
import hashlib
import json
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import types

import pytest

from .seed_fixture import (
    ROOT,
    SeedBundle,
    build_test_wheel,
    codesign_app,
    create_real_seed_bundle,
    make_tree_writable,
    run_local_seed_installer,
    seal_seed,
)


def _load_updates_guard_modules() -> tuple[types.ModuleType, types.ModuleType]:
    pkg_name = "_offline_launch_updates_guard"
    updates_dir = ROOT / "src/mobe/core/app/updates"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(updates_dir)]
    sys.modules[pkg_name] = pkg
    loaded: list[types.ModuleType] = []
    for mod_name in ("receipt", "installation"):
        full_name = f"{pkg_name}.{mod_name}"
        spec = importlib.util.spec_from_file_location(full_name, updates_dir / f"{mod_name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = module
        spec.loader.exec_module(module)
        loaded.append(module)
    return loaded[0], loaded[1]


_RECEIPT_MOD, _INSTALL_MOD = _load_updates_guard_modules()
INSTALL_KIND_SCRIPT = _INSTALL_MOD.INSTALL_KIND_SCRIPT
Installation = _INSTALL_MOD.Installation
installation_kind = _INSTALL_MOD.installation_kind
locate_uv = _INSTALL_MOD.locate_uv
uv_tool_dir_guard = _INSTALL_MOD.uv_tool_dir_guard
read_install_receipt = _RECEIPT_MOD.read_install_receipt

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() != "arm64",
    reason="macOS arm64 offline seed E2E tests require macOS arm64",
)


@pytest.fixture(scope="module")
def real_readonly_bundle(tmp_path_factory: pytest.TempPathFactory) -> SeedBundle:
    root = tmp_path_factory.mktemp("real-offline-seed")
    bundle = create_real_seed_bundle(root, read_only=True)
    yield bundle
    make_tree_writable(bundle.app_bundle)


def test_real_offline_install_under_network_denial_persists_runtime_and_upgrades_after_app_removal(
    tmp_path: Path,
) -> None:
    bundle_root = tmp_path / "dmg-mount"
    bundle = create_real_seed_bundle(bundle_root, read_only=True)
    home = tmp_path / "isolated home"
    local_bin = home / "local-bin"
    local_bin.mkdir(parents=True)
    unrelated_tool = local_bin / "unrelated-tool"
    unrelated_tool.write_text("#!/bin/sh\necho keep\n", encoding="utf-8")
    unrelated_tool.chmod(0o755)

    poison = {
        "UV_INDEX_URL": "http://127.0.0.1:1/forbidden",
        "UV_DEFAULT_INDEX": "http://127.0.0.1:1/forbidden",
        "UV_EXTRA_INDEX_URL": "http://127.0.0.1:1/forbidden",
        "UV_CONFIG_FILE": str(tmp_path / "nonexistent/uv.toml"),
        "UV_PYTHON_INSTALL_MIRROR": "http://127.0.0.1:1/forbidden",
        "PYTHONPATH": str(tmp_path / "poison-py"),
        "PYTHONHOME": str(tmp_path / "poison-home"),
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
    }
    result = run_local_seed_installer(
        bundle.seed_dir,
        home=home,
        extra_env=poison,
        deny_network=True,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")

    receipt_file = home / "xdg-config/mobe/install.json"
    assert receipt_file.is_file()
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    assert receipt["schema"] == 1
    install = receipt["install"]
    assert install["track"] == "stable"
    assert install["method"] == "wheel"
    assert install["selected_version"] == "0.5.6"
    assert install["installed_version"] == "0.5.6"
    assert install["wheel_asset_name"] == bundle.wheel_name
    assert install["digest_verification"] == "pass"
    tool_dir = Path(install["tool_dir"])
    assert tool_dir == (home / "uv-tools").resolve()

    tool_python = tool_dir / "mobe/bin/python"
    assert tool_python.is_file()
    resolved_py = tool_python.resolve()
    assert bundle.app_bundle.resolve() not in resolved_py.parents
    seed_digest = sha256((bundle.seed_dir / "SHA256SUMS").read_bytes()).hexdigest()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    expected_runtime_dir = (home / "uv-python/mobe-runtime" / f"{py_ver}-{seed_digest}").resolve()
    assert expected_runtime_dir in resolved_py.parents
    assert not list((home / "uv-python").glob("cpython-*"))

    persisted_uv = local_bin / "uv"
    assert persisted_uv.is_file()
    assert unrelated_tool.read_text(encoding="utf-8") == "#!/bin/sh\necho keep\n"

    make_tree_writable(bundle.app_bundle)
    shutil.rmtree(bundle.app_bundle)
    assert not bundle.app_bundle.exists()

    run_installed = subprocess.run(
        [str(tool_python), "-I", "-m", "mobe.cli"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert run_installed.stdout.strip() == "0.5.6:offline-dep-ok"

    direct_url_files = list(tool_dir.glob("mobe/lib/python3.12/site-packages/mobe-*.dist-info/direct_url.json"))
    assert len(direct_url_files) == 1
    direct_url = json.loads(direct_url_files[0].read_text(encoding="utf-8"))
    parsed_receipt = read_install_receipt({"XDG_CONFIG_HOME": str(home / "xdg-config")})
    assert parsed_receipt is not None
    kind = installation_kind(
        Installation(
            version="0.5.6",
            url=direct_url["url"],
            archive=isinstance(direct_url.get("archive_info"), dict),
        ),
        parsed_receipt,
    )
    assert kind == INSTALL_KIND_SCRIPT

    upgrade_env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "UV_INSTALL_DIR": str(local_bin),
        "UV_TOOL_DIR": str(tool_dir),
        "UV_TOOL_BIN_DIR": str(home / "uv-bin"),
        "UV_PYTHON_INSTALL_DIR": str(home / "uv-python"),
        "UV_CACHE_DIR": str(tmp_path / "upgrade-cache"),
        "UV_NO_CONFIG": "1",
    }
    found_uv = locate_uv(upgrade_env)
    assert Path(found_uv).resolve() == persisted_uv.resolve()

    guard_check = subprocess.run(
        [
            str(tool_python),
            "-I",
            "-c",
            (
                "import pathlib, sys; "
                "print(pathlib.Path(sys.prefix).resolve())"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert tool_dir in Path(guard_check.stdout.strip()).parents
    assert uv_tool_dir_guard(upgrade_env, uv=found_uv)["toolDir"] == str(tool_dir)

    next_wheels = tmp_path / "next-wheels"
    next_dep = build_test_wheel(
        next_wheels,
        package="mobe_offline_dep",
        version="1.2.3",
        extra_files={"mobe_offline_dep/__init__.py": b'VALUE = "offline-dep-ok"\n'},
    )
    next_mobe = build_test_wheel(
        next_wheels,
        package="mobe",
        version="0.5.7",
        abi="cp312-abi3",
        platform_tag="macosx_13_0_arm64",
        requires=("mobe-offline-dep==1.2.3",),
        extra_files={
            "mobe/__init__.py": b'__version__ = "0.5.7"\n',
            "mobe/cli.py": (
                "import mobe_offline_dep\n"
                "def main():\n"
                "    print('0.5.7:' + mobe_offline_dep.VALUE)\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            ).encode("utf-8"),
            "mobe/__main__.py": b"from mobe.cli import main\nmain()\n",
            "mobe-0.5.7.dist-info/entry_points.txt": b"[console_scripts]\nmobe = mobe.cli:main\n",
        },
    )
    assert next_dep.is_file()
    upgraded = subprocess.run(
        [
            found_uv,
            "tool",
            "install",
            "--force",
            "--offline",
            "--no-index",
            "--no-config",
            "--no-build",
            "--no-python-downloads",
            "--find-links",
            str(next_wheels),
            "--python",
            str(tool_python),
            str(next_mobe),
        ],
        env=upgrade_env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert upgraded.returncode == 0
    post_upgrade = subprocess.run(
        [str(tool_python), "-I", "-m", "mobe.cli"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert post_upgrade.stdout.strip() == "0.5.7:offline-dep-ok"


def test_real_offline_install_preserves_preexisting_uv_binary(
    real_readonly_bundle: SeedBundle, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    local_bin = home / "local-bin"
    local_bin.mkdir(parents=True)
    sentinel_uv = local_bin / "uv"
    sentinel_body = b"#!/bin/sh\n# preexisting-user-uv\nexit 0\n"
    sentinel_uv.write_bytes(sentinel_body)
    sentinel_uv.chmod(0o755)
    expected_digest = sha256(sentinel_body).hexdigest()

    result = run_local_seed_installer(
        real_readonly_bundle.seed_dir,
        home=home,
        deny_network=True,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert sha256(sentinel_uv.read_bytes()).hexdigest() == expected_digest


def _signature_flags(executable: Path) -> str:
    shown = subprocess.run(
        ["/usr/bin/codesign", "-dv", str(executable)], capture_output=True, text=True, check=True
    ).stderr
    return shown.split(" flags=", 1)[1].split(" ", 1)[0]


def test_installed_python_is_signed_again_without_the_hardened_runtime(tmp_path: Path) -> None:
    """The hardened runtime refuses the SDK and updated dependencies (#2502).

    A test has no Team ID, and without one the hardened runtime refuses even the
    packaged libraries, so the packaged Python gets an entitlement here.
    """

    bundle = create_real_seed_bundle(tmp_path)
    packaged = bundle.seed_dir / "python/bin/python3.12"
    packaged.chmod(0o755)
    entitlements = tmp_path / "entitlements.plist"
    entitlements.write_bytes(
        plistlib.dumps({"com.apple.security.cs.disable-library-validation": True})
    )
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--options", "runtime", "--entitlements",
         str(entitlements), "--sign", "-", str(packaged)],
        check=True, capture_output=True,
    )
    seal_seed(bundle.seed_dir)
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--sign", "-", str(bundle.app_bundle)],
        check=True, capture_output=True,
    )
    assert "runtime" in _signature_flags(packaged)
    before = sha256(packaged.read_bytes()).hexdigest()

    home = tmp_path / "home"
    home.mkdir()
    result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    installed = (home / "uv-tools/mobe/bin/python").resolve()
    assert _signature_flags(installed) == "0x2(adhoc)"

    signed = installed.read_bytes()
    subprocess.run(
        ["/usr/bin/codesign", "--force", "--identifier", "other", "--sign", "-", str(installed)],
        check=True, capture_output=True,
    )
    assert installed.read_bytes() != signed
    result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert installed.read_bytes() == signed
    assert installed.stat().st_mode & 0o777 == 0o755
    assert [path.name for path in installed.parents[2].iterdir()] == [installed.parents[1].name]

    (installed.parents[1] / "lib/python3.12/abc.py").write_text("changed = True\n", encoding="utf-8")
    result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
    assert result.returncode != 0
    assert b"failed integrity verification" in result.stderr

    assert sha256(packaged.read_bytes()).hexdigest() == before
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle.app_bundle)], check=True
    )


def test_persisted_runtime_reinstalls_after_stdlib_pycache_and_rejects_tampering(
    real_readonly_bundle: SeedBundle, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    first = run_local_seed_installer(
        real_readonly_bundle.seed_dir,
        home=home,
        deny_network=True,
    )
    assert first.returncode == 0, first.stderr.decode("utf-8", errors="replace")

    tool_python = home / "uv-tools/mobe/bin/python"
    subprocess.run(
        [
            str(tool_python),
            "-I",
            "-c",
            (
                "import csv, decimal, email.message, fractions, http.client, "
                "json, logging, pathlib, plistlib, sqlite3, statistics, "
                "tomllib, urllib.parse, uuid, xml.etree.ElementTree, zipfile; "
                "print('stdlib-ok')"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    seed_digest = sha256((real_readonly_bundle.seed_dir / "SHA256SUMS").read_bytes()).hexdigest()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    runtime_dir = home / "uv-python/mobe-runtime" / f"{py_ver}-{seed_digest}"
    assert runtime_dir.is_dir()

    assert list(runtime_dir.rglob("*.pyc"))

    rogue_pycache = runtime_dir / "lib/python3.12/__pycache__"
    rogue_pycache.mkdir(parents=True, exist_ok=True)
    rogue_pyc = rogue_pycache / "rogue_unverified.cpython-312.pyc"
    rogue_pyc.write_bytes(b"unverified-pyc-bytes")

    (home / "xdg-config/mobe/install.json").unlink()
    reinstall = run_local_seed_installer(
        real_readonly_bundle.seed_dir,
        home=home,
        deny_network=True,
    )
    assert reinstall.returncode == 0, reinstall.stderr.decode("utf-8", errors="replace")
    assert not rogue_pyc.exists()
    assert not list(runtime_dir.rglob("*.pyc"))
    assert (home / "xdg-config/mobe/install.json").is_file()

    (runtime_dir / "tampered.txt").write_text("bad\n", encoding="utf-8")
    (home / "xdg-config/mobe/install.json").unlink()

    third = run_local_seed_installer(
        real_readonly_bundle.seed_dir,
        home=home,
        deny_network=True,
    )
    assert third.returncode != 0
    assert "integrity" in third.stderr.decode("utf-8", errors="replace").lower()
    assert not (home / "xdg-config/mobe/install.json").exists()


def test_wrong_architecture_seed_fails_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    bundle = create_real_seed_bundle(tmp_path / "wrong-arch", sign=False)
    inputs = bundle.seed_dir / "inputs.json"
    old = hashlib.sha256(inputs.read_bytes()).hexdigest()
    inputs.write_bytes(inputs.read_bytes().replace(b"aarch64-apple-darwin", b"x86_64-apple-darwin"))
    sums = bundle.seed_dir / "SHA256SUMS"
    sums.write_text(sums.read_text().replace(old, hashlib.sha256(inputs.read_bytes()).hexdigest()))
    codesign_app(bundle.app_bundle)
    result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
    assert result.returncode != 0
    assert not (home / "xdg-config/mobe/install.json").exists()


def test_missing_transitive_dependency_wheel_fails_offline_without_receipt(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    bundle = create_real_seed_bundle(
        tmp_path / "missing-dep",
        include_dep=False,
        require_dep=True,
    )
    result = run_local_seed_installer(bundle.seed_dir, home=home, deny_network=True)
    assert result.returncode != 0
    assert not (home / "xdg-config/mobe/install.json").exists()


def test_an_internal_seed_writes_an_internal_receipt_whatever_mobe_track_says(tmp_path: Path) -> None:
    bundle = create_real_seed_bundle(tmp_path / "dmg-mount", read_only=True, track="internal")
    home = tmp_path / "isolated home"
    result = run_local_seed_installer(
        bundle.seed_dir, home=home, extra_env={"MOBE_TRACK": "stable"}, deny_network=True,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    receipt = json.loads((home / "xdg-config/mobe/install.json").read_text(encoding="utf-8"))
    assert receipt["install"]["track"] == "internal"
    make_tree_writable(bundle.app_bundle)
