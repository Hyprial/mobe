"""Unit tests for offline_seed/inputs.json and offline_seed/inputs.py."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from tests.tooling.release.offline_stage.support import (
    COMMIT,
    MACHO_ARM64,
    MACHO_FAT_X86_ONLY,
    MACHO_UNIVERSAL2,
    MACHO_X86_64,
    PINS_PATH,
    TARGET,
    WHEEL_VERSION,
    load_offline_module,
    make_mobe_wheel,
    make_wheel,
    sha256_bytes,
    write_synthetic_lock,
)


def _pins() -> dict:
    return json.loads(PINS_PATH.read_text(encoding="utf-8"))


def test_committed_inputs_json_pins_macos_arm64_python_and_uv() -> None:
    inputs_mod = load_offline_module("inputs")
    pins = inputs_mod.load_pins(PINS_PATH)
    assert pins["version"] == 1
    assert pins["target"] == TARGET
    assert re.fullmatch(r"3\.12\.\d+", pins["python"]["version"])
    assert re.fullmatch(r"\d{8}", pins["python"]["pbsTag"])
    assert re.fullmatch(r"[0-9a-f]{64}", pins["python"]["sha256"])
    assert pins["python"]["size"] > 0
    assert pins["python"]["wheelPlatform"] == "macosx_13_0_arm64"
    assert pins["python"]["pythonPlatform"] == TARGET
    assert re.fullmatch(r"\d+\.\d+\.\d+", pins["uv"]["version"])
    assert re.fullmatch(r"[0-9a-f]{64}", pins["uv"]["sha256"])
    assert pins["uv"]["size"] > 0
    assert pins["uv"]["archiveMember"] == "uv-aarch64-apple-darwin/uv"


@pytest.mark.parametrize(
    ("section", "field", "value", "match"),
    [
        (None, "target", "x86_64-apple-darwin", "target"),
        (None, "extraKey", 1, "unknown"),
        ("python", "version", "3.13.1", "3.12"),
        ("python", "sha256", "ABCD", "sha256"),
        ("python", "size", 0, "size"),
        ("python", "size", True, "size"),
        ("python", "url", "https://example.invalid/python.tar.gz", "url"),
        ("uv", "sha256", "deadbeef", "sha256"),
        ("uv", "size", -5, "size"),
        ("uv", "url", "https://example.invalid/uv.tar.gz", "url"),
        ("uv", "archiveMember", "../uv", "archiveMember"),
    ],
)
def test_validate_pins_refuses_malformed_fields(section: str | None, field: str, value: object, match: str) -> None:
    inputs_mod = load_offline_module("inputs")
    pins = copy.deepcopy(_pins())
    target_obj = pins if section is None else pins[section]
    target_obj[field] = value
    with pytest.raises(inputs_mod.SeedInputError, match=match):
        inputs_mod.validate_pins(pins)


def test_marker_evaluator_handles_target_environment_and_rejects_unknowns() -> None:
    inputs_mod = load_offline_module("inputs")
    env = inputs_mod.target_marker_env("3.12.16")
    assert inputs_mod.evaluate_marker("sys_platform == 'darwin'", env) is True
    assert inputs_mod.evaluate_marker("sys_platform == 'win32'", env) is False
    assert inputs_mod.evaluate_marker("sys_platform != 'emscripten'", env) is True
    assert inputs_mod.evaluate_marker("python_full_version < '3.13'", env) is True
    assert inputs_mod.evaluate_marker("python_full_version >= '3.13'", env) is False
    assert inputs_mod.evaluate_marker("platform_python_implementation != 'PyPy' and implementation_name != 'PyPy'", env) is True
    assert inputs_mod.evaluate_marker("extra == 'adapter-matrix'", env) is False
    with pytest.raises(inputs_mod.SeedInputError):
        inputs_mod.evaluate_marker("unknown_var == 'x'", env)


def _wheel_toml(filename: str, data: bytes) -> str:
    return (
        f'{{ url = "https://files.pythonhosted.org/packages/ab/cd/{filename}", '
        f'hash = "sha256:{sha256_bytes(data)}", size = {len(data)} }}'
    )


def test_resolve_lock_closure_excludes_extras_and_non_darwin_markers_and_follows_transitive_extra(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    lock_path = write_synthetic_lock(
        tmp_path / "uv.lock",
        f'''
[[package]]
name = "mobe"
source = {{ editable = "." }}
dependencies = [
    {{ name = "mcp" }},
    {{ name = "typesafe-sdk" }},
    {{ name = "lark-oapi" }},
    {{ name = "pywin32", marker = "sys_platform == 'win32'" }},
]
[package.optional-dependencies]
adapter-matrix = [{{ name = "matrix-nio" }}]
test = [{{ name = "pytest" }}]

[[package]]
name = "mcp"
version = "2.0.0"
source = {{ registry = "https://pypi.org/simple" }}
dependencies = [{{ name = "pyjwt", extra = ["crypto"] }}]
wheels = [{_wheel_toml("mcp-2.0.0-py3-none-any.whl", b"mcp")}]

[[package]]
name = "pyjwt"
version = "2.15.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("pyjwt-2.15.0-py3-none-any.whl", b"pyjwt")}]
[package.optional-dependencies]
crypto = [{{ name = "cryptography" }}]

[[package]]
name = "cryptography"
version = "50.0.1"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [
    {_wheel_toml("cryptography-50.0.1-cp39-abi3-macosx_11_0_arm64.whl", b"c39")},
    {_wheel_toml("cryptography-50.0.1-cp311-abi3-macosx_11_0_arm64.whl", b"c311")},
]

[[package]]
name = "typesafe-sdk"
version = "0.7.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("typesafe_sdk-0.7.0-py3-none-any.whl", b"ts")}]

[[package]]
name = "lark-oapi"
version = "1.7.3"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("lark_oapi-1.7.3-py3-none-any.whl", b"lark")}]

[[package]]
name = "pywin32"
version = "312"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("pywin32-312-cp312-cp312-win_amd64.whl", b"win")}]

[[package]]
name = "matrix-nio"
version = "0.26.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("matrix_nio-0.26.0-py3-none-any.whl", b"mx")}]

[[package]]
name = "pytest"
version = "8.4.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("pytest-8.4.0-py3-none-any.whl", b"pt")}]
''',
    )
    resolved = inputs_mod.resolve_lock_closure(lock_path, python_version="3.12.16")
    by_pkg = {item.package: item for item in resolved}
    assert set(by_pkg) == {"cryptography", "lark-oapi", "mcp", "pyjwt", "typesafe-sdk"}
    assert by_pkg["cryptography"].filename == "cryptography-50.0.1-cp311-abi3-macosx_11_0_arm64.whl"


def test_resolve_lock_closure_refuses_sdist_only_package(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    lock_path = write_synthetic_lock(
        tmp_path / "uv.lock",
        '''
[[package]]
name = "mobe"
source = { editable = "." }
dependencies = [{ name = "sdistonly" }]

[[package]]
name = "sdistonly"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
sdist = { url = "https://files.pythonhosted.org/packages/sdistonly-1.0.0.tar.gz", hash = "sha256:0000000000000000000000000000000000000000000000000000000000000000", size = 10 }
wheels = []
''',
    )
    with pytest.raises(inputs_mod.SeedInputError, match="compatible wheel"):
        inputs_mod.resolve_lock_closure(lock_path, python_version="3.12.16", require_core_packages=False)


def test_resolve_lock_closure_refuses_harness_sdk_and_remote_source(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    sdk_lock = write_synthetic_lock(
        tmp_path / "sdk.lock",
        f'''
[[package]]
name = "mobe"
source = {{ editable = "." }}
dependencies = [{{ name = "anthropic" }}]

[[package]]
name = "anthropic"
version = "1.0.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{_wheel_toml("anthropic-1.0.0-py3-none-any.whl", b"sdk")}]
''',
    )
    with pytest.raises(inputs_mod.SeedInputError, match="harness SDK"):
        inputs_mod.resolve_lock_closure(sdk_lock, python_version="3.12.16", require_core_packages=False)

    remote_lock = write_synthetic_lock(
        tmp_path / "remote.lock",
        f'''
[[package]]
name = "mobe"
source = {{ editable = "." }}
dependencies = [{{ name = "customdep" }}]

[[package]]
name = "customdep"
version = "1.0.0"
source = {{ git = "https://example.invalid/customdep.git" }}
wheels = [{_wheel_toml("customdep-1.0.0-py3-none-any.whl", b"dep")}]
''',
    )
    with pytest.raises(inputs_mod.SeedInputError, match="source"):
        inputs_mod.resolve_lock_closure(remote_lock, python_version="3.12.16", require_core_packages=False)


def test_validate_mobe_wheel_checks_commit_version_tags_and_gui_files(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    pins = inputs_mod.load_pins(PINS_PATH)
    good = make_mobe_wheel(tmp_path / "good")
    info = inputs_mod.validate_mobe_wheel(good, source_commit=COMMIT, pins=pins)
    assert info.filename == good.name
    assert info.version == WHEEL_VERSION
    assert info.source_commit == COMMIT

    with pytest.raises(inputs_mod.SeedInputError, match="sourceCommit"):
        inputs_mod.validate_mobe_wheel(good, source_commit="b" * 40, pins=pins)

    wrong_ver = make_mobe_wheel(tmp_path / "ver", release_overrides={"packageVersion": "9.9.9"})
    with pytest.raises(inputs_mod.SeedInputError, match="packageVersion"):
        inputs_mod.validate_mobe_wheel(wrong_ver, source_commit=COMMIT, pins=pins)

    wrong_meta_ver = make_mobe_wheel(tmp_path / "metaver", metadata_version="9.9.9")
    with pytest.raises(inputs_mod.SeedInputError, match="Version"):
        inputs_mod.validate_mobe_wheel(wrong_meta_ver, source_commit=COMMIT, pins=pins)

    wrong_plat = make_mobe_wheel(tmp_path / "plat", tag="cp312-abi3-macosx_13_0_x86_64")
    with pytest.raises(inputs_mod.SeedInputError, match="arm64"):
        inputs_mod.validate_mobe_wheel(wrong_plat, source_commit=COMMIT, pins=pins)

    tag_mismatch = make_mobe_wheel(tmp_path / "tagmismatch", wheel_tags=["py3-none-any"])
    with pytest.raises(inputs_mod.SeedInputError, match="Tag"):
        inputs_mod.validate_mobe_wheel(tag_mismatch, source_commit=COMMIT, pins=pins)

    tampered_gui = make_mobe_wheel(tmp_path / "gui", extra_files={"mobe/_gui/extra.js": b"console.log(1)\n"})
    with pytest.raises(inputs_mod.SeedInputError, match="unlisted"):
        inputs_mod.validate_mobe_wheel(tampered_gui, source_commit=COMMIT, pins=pins)

    remote_req = make_mobe_wheel(tmp_path / "remotereq", requires_dist=["evil @ https://example.invalid/evil-1.0.whl"])
    with pytest.raises(inputs_mod.SeedInputError, match="remote"):
        inputs_mod.validate_mobe_wheel(remote_req, source_commit=COMMIT, pins=pins)


def test_inspect_wheel_checks_macho_cpu_record_symlinks_and_archives(tmp_path: Path) -> None:
    inputs_mod = load_offline_module("inputs")
    env = inputs_mod.target_marker_env("3.12.16")
    compat = set(inputs_mod.compatible_tags_arm64("3.12.16"))

    uni = make_wheel(tmp_path, "uni", "1.0.0", {"uni/ext.so": MACHO_UNIVERSAL2}, tag="cp312-cp312-macosx_10_13_universal2")
    inputs_mod.inspect_wheel_archive(uni, expected_name="uni", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    bad_thin = make_wheel(tmp_path, "badthin", "1.0.0", {"badthin/ext.so": MACHO_X86_64}, tag="cp312-cp312-macosx_11_0_arm64")
    with pytest.raises(inputs_mod.SeedInputError, match="arm64"):
        inputs_mod.inspect_wheel_archive(bad_thin, expected_name="badthin", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    bad_fat = make_wheel(tmp_path, "badfat", "1.0.0", {"badfat/ext.so": MACHO_FAT_X86_ONLY}, tag="cp312-cp312-macosx_10_13_universal2")
    with pytest.raises(inputs_mod.SeedInputError, match="arm64"):
        inputs_mod.inspect_wheel_archive(bad_fat, expected_name="badfat", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    static_lib = make_wheel(tmp_path, "statlib", "1.0.0", {"statlib/libfoo.a": b"!<arch>\nfake"}, tag="py3-none-any")
    with pytest.raises(inputs_mod.SeedInputError, match="blocked archive"):
        inputs_mod.inspect_wheel_archive(static_lib, expected_name="statlib", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    sym_whl = make_wheel(tmp_path, "sympkg", "1.0.0", {"sympkg/__init__.py": b""}, symlink_entries={"sympkg/link": "__init__.py"})
    with pytest.raises(inputs_mod.SeedInputError, match="symlink"):
        inputs_mod.inspect_wheel_archive(sym_whl, expected_name="sympkg", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    bad_rec = make_wheel(tmp_path, "badrec", "1.0.0", {"badrec/__init__.py": b"x = 1\n"}, corrupt_record=True)
    with pytest.raises(inputs_mod.SeedInputError, match="RECORD"):
        inputs_mod.inspect_wheel_archive(bad_rec, expected_name="badrec", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    dup_whl = make_wheel(tmp_path, "duppkg", "1.0.0", {"duppkg/__init__.py": b"x = 1\n"}, duplicate_entry=("duppkg/__init__.py", b"x = 2\n"))
    with pytest.raises(inputs_mod.SeedInputError, match="duplicate"):
        inputs_mod.inspect_wheel_archive(dup_whl, expected_name="duppkg", expected_version="1.0.0", compatible_tags=compat, target_env=env)

    good_arm = make_wheel(tmp_path, "goodarm", "1.0.0", {"goodarm/ext.so": MACHO_ARM64}, tag="cp312-cp312-macosx_11_0_arm64")
    inputs_mod.inspect_wheel_archive(good_arm, expected_name="goodarm", expected_version="1.0.0", compatible_tags=compat, target_env=env)


def test_validate_mobe_wheel_accepts_local_commit_version_and_nested_zip_with_macho_fails(tmp_path: Path) -> None:
    import io
    import zipfile

    inputs_mod = load_offline_module("inputs")
    pins = inputs_mod.load_pins(PINS_PATH)
    local_ver = f"{WHEEL_VERSION}+g{COMMIT[:7]}"
    good_local = make_mobe_wheel(tmp_path / "localver", version=local_ver)
    info = inputs_mod.validate_mobe_wheel(good_local, source_commit=COMMIT, pins=pins)
    assert info.version == local_ver

    nested_buf = io.BytesIO()
    with zipfile.ZipFile(nested_buf, "w") as nested:
        nested.writestr("inner.so", MACHO_ARM64)
    bad_zip_wheel = make_wheel(tmp_path / "nestedzip", "zipped", "1.0.0", {"zipped/payload.zip": nested_buf.getvalue()})
    with pytest.raises(inputs_mod.SeedInputError, match="blocked archive"):
        inputs_mod.inspect_wheel_archive(
            bad_zip_wheel,
            expected_name="zipped",
            expected_version="1.0.0",
            compatible_tags=set(inputs_mod.compatible_tags_arm64("3.12.16")),
            target_env=inputs_mod.target_marker_env("3.12.16"),
        )


def test_fetch_pinned_asset_verifies_cache_and_refuses_tampering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    inputs_mod = load_offline_module("inputs")
    payload = b"verified-archive-bytes"
    digest = sha256_bytes(payload)
    cache_dir = tmp_path / "cache"

    with pytest.raises(inputs_mod.SeedInputError, match="non-HTTPS"):
        inputs_mod.fetch_pinned_asset(
            "http://example.invalid/a.tar.gz",
            expected_sha256=digest,
            expected_size=len(payload),
            cache_dir=cache_dir,
            filename="a.tar.gz",
        )

    calls = [0]

    def fake_urlopen(_url: str, timeout: int = 300) -> io.BytesIO:
        calls[0] += 1
        return io.BytesIO(payload)

    monkeypatch.setattr(inputs_mod.urllib.request, "urlopen", fake_urlopen)
    fetched = inputs_mod.fetch_pinned_asset(
        "https://example.invalid/a.tar.gz",
        expected_sha256=digest,
        expected_size=len(payload),
        cache_dir=cache_dir,
        filename="a.tar.gz",
    )
    assert fetched.read_bytes() == payload
    assert calls[0] == 1

    reused = inputs_mod.fetch_pinned_asset(
        "https://example.invalid/a.tar.gz",
        expected_sha256=digest,
        expected_size=len(payload),
        cache_dir=cache_dir,
        filename="a.tar.gz",
        offline=True,
    )
    assert reused == fetched
    assert calls[0] == 1

    fetched.write_bytes(b"corrupted")
    with pytest.raises(inputs_mod.SeedInputError, match="size"):
        inputs_mod.fetch_pinned_asset(
            "https://example.invalid/a.tar.gz",
            expected_sha256=digest,
            expected_size=len(payload),
            cache_dir=cache_dir,
            filename="a.tar.gz",
            offline=True,
        )

    def bad_urlopen(_url: str, timeout: int = 300) -> io.BytesIO:
        return io.BytesIO(b"x" * len(payload))

    monkeypatch.setattr(inputs_mod.urllib.request, "urlopen", bad_urlopen)
    with pytest.raises(inputs_mod.SeedInputError, match="sha256"):
        inputs_mod.fetch_pinned_asset(
            "https://example.invalid/b.tar.gz",
            expected_sha256=digest,
            expected_size=len(payload),
            cache_dir=cache_dir,
            filename="b.tar.gz",
        )
    assert [p for p in cache_dir.iterdir() if p.name.endswith(".part")] == []
