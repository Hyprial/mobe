"""Unit tests for offline_seed/stage.py layout, hygiene, link materialization and CLI."""

from __future__ import annotations

import copy
import json
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from tests.tooling.release.offline_stage.support import (
    COMMIT,
    MACHO_ARM64,
    MACHO_X86_64,
    PINS_PATH,
    TARGET,
    WHEEL_VERSION,
    load_offline_module,
    make_mobe_wheel,
    make_pbs_tarball,
    make_uv_tarball,
    make_wheel,
    sha256_bytes,
    write_mock_helpers,
    write_synthetic_lock,
)


def _fixture_bundle(tmp_path: Path, *, pbs_extra: list | None = None, uv_bytes: bytes = MACHO_ARM64, python_bytes: bytes = MACHO_ARM64) -> dict[str, Path]:
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    wheels_dir = src / "wheels"
    wheels_dir.mkdir()

    uv_tar = src / "uv.tar.gz"
    uv_data = make_uv_tarball(uv_tar, uv_bytes=uv_bytes)
    pbs_tar = src / "python.tar.gz"
    pbs_data = make_pbs_tarball(pbs_tar, python_bytes=python_bytes, extra=pbs_extra)

    pins = copy.deepcopy(json.loads(PINS_PATH.read_text(encoding="utf-8")))
    pins["uv"]["sha256"] = sha256_bytes(uv_data)
    pins["uv"]["size"] = len(uv_data)
    pins["python"]["sha256"] = sha256_bytes(pbs_data)
    pins["python"]["size"] = len(pbs_data)
    pins_path = src / "inputs.json"
    pins_path.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")

    dep_wheels = [
        make_wheel(wheels_dir, "mcp", "2.0.0", {"mcp/__init__.py": b"V = 2\n", "mcp-2.0.0.dist-info/LICENSE": b"MIT\n"}),
        make_wheel(wheels_dir, "typesafe_sdk", "0.7.0", {"typesafe_sdk/__init__.py": b"V = 1\n"}),
        make_wheel(wheels_dir, "lark_oapi", "1.7.3", {"lark_oapi/__init__.py": b"V = 1\n"}),
    ]
    pkg_blocks = [
        '[[package]]\nname = "mobe"\nsource = { editable = "." }\ndependencies = [{ name = "mcp" }, { name = "typesafe-sdk" }, { name = "lark-oapi" }]\n'
    ]
    for pkg_name, ver, whl in (("mcp", "2.0.0", dep_wheels[0]), ("typesafe-sdk", "0.7.0", dep_wheels[1]), ("lark-oapi", "1.7.3", dep_wheels[2])):
        raw = whl.read_bytes()
        pkg_blocks.append(
            f'[[package]]\nname = "{pkg_name}"\nversion = "{ver}"\n'
            f'source = {{ registry = "https://pypi.org/simple" }}\n'
            f'wheels = [{{ url = "https://files.pythonhosted.org/packages/ab/cd/{whl.name}", hash = "sha256:{sha256_bytes(raw)}", size = {len(raw)} }}]\n'
        )
    lock_path = write_synthetic_lock(src / "uv.lock", "\n".join(pkg_blocks))
    mobe_wheel = make_mobe_wheel(src)
    helpers_dir = write_mock_helpers(src / "helpers")
    return {
        "pins": pins_path,
        "lock": lock_path,
        "uv": uv_tar,
        "python": pbs_tar,
        "wheels_dir": wheels_dir,
        "mobe_wheel": mobe_wheel,
        "helpers_dir": helpers_dir,
    }


def _noop_dry_run(**kwargs: object) -> dict[str, object]:
    return {"ok": True, "resolvedCount": len(kwargs["expected_packages"])}


def test_import_audit_includes_compacted_sdk(tmp_path: Path) -> None:
    candidate = load_offline_module("candidate")
    folder = tmp_path / "wheels/lark_oapi-1.7.3-py3-none-any.whl"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "lark_oapi.zip", "w") as archive:
        archive.writestr("lark_oapi/api.py", "from tkinter import Tk")
    with pytest.raises(ValueError, match="tkinter.*lark_oapi/api.py"):
        candidate.check_imports(tmp_path)


def test_stage_produces_exact_raw_layout_with_materialized_links_and_provenance(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    bundle = _fixture_bundle(tmp_path)
    out = tmp_path / "offline-seed"
    recorded_dry_run: dict[str, object] = {}

    def capture_dry_run(**kwargs: object) -> dict[str, object]:
        with zipfile.ZipFile(kwargs["find_links_dir"] / "lark_oapi-1.7.3-py3-none-any.whl") as rebuilt:
            assert "lark_oapi.zip" in rebuilt.namelist()
            assert "lark_oapi/__init__.py" not in rebuilt.namelist()
        recorded_dry_run.update(kwargs)
        return _noop_dry_run(**kwargs)

    staged = stage_mod.stage(
        wheel=bundle["mobe_wheel"],
        out=out,
        source_commit=COMMIT,
        pins_path=bundle["pins"],
        lock_path=bundle["lock"],
        uv_archive=bundle["uv"],
        python_archive=bundle["python"],
        wheels_dir=bundle["wheels_dir"],
        helpers_dir=bundle["helpers_dir"],
        offline=True,
        dry_run_runner=capture_dry_run,
    )

    assert (out / "uv").is_file() and not (out / "uv").is_symlink()
    assert os.access(out / "uv", os.X_OK)
    assert (out / "python" / "bin" / "python3.12").is_file()
    assert (out / "python" / "lib" / "python3.12" / "LICENSE.txt").is_file()
    assert (out / "python" / "lib" / "libpython-alias.dylib").is_file()
    assert not (out / "python" / "lib" / "libpython-alias.dylib").is_symlink()
    assert (out / "python" / "lib" / "libpython-alias.dylib").read_bytes() == MACHO_ARM64
    assert not (out / "python" / "lib" / "itcl4.3.8").exists()
    assert not (out / "python" / "lib" / "tcl9.0").exists()
    assert not (out / "python" / "lib" / "libtcl9.0.dylib").exists()
    assert not (out / "python" / "lib" / "libtcl9tk9.0.dylib").exists()
    assert not (out / "python" / "lib" / "python3.12" / "tkinter").exists()
    assert not (out / "python" / "lib" / "python3.12" / "lib-dynload" / "_tkinter.cpython-312-darwin.so").exists()
    assert not (out / "python" / "lib" / "python3.12" / "ensurepip").exists()
    assert not (out / "python" / "bin" / "python3").exists()
    assert (out / "python" / "lib" / "libpython3.12.dylib").is_file()
    assert (out / "python" / "lib" / "python3.12" / "lib-dynload" / "_json.cpython-312-darwin.so").is_file()
    assert list((out / "python").rglob("*.a")) == []
    assert list((out / "python").rglob("*.pyc")) == []
    assert list((out / "python").rglob("__pycache__")) == []
    assert (out / "wheels.py").is_file()
    assert (out / "inventory.py").is_file()
    assert not (out / "manifest.json").exists()
    assert not (out / "SHA256SUMS").exists()

    expected_wheel_dirs = {
        bundle["mobe_wheel"].name,
        "mcp-2.0.0-py3-none-any.whl",
        "typesafe_sdk-0.7.0-py3-none-any.whl",
        "lark_oapi-1.7.3-py3-none-any.whl",
    }
    assert {p.name for p in (out / "wheels").iterdir() if p.is_dir()} == expected_wheel_dirs
    lark = out / "wheels/lark_oapi-1.7.3-py3-none-any.whl"
    assert (lark / "lark_oapi.pth").read_bytes() == b"lark_oapi.zip\n"
    with zipfile.ZipFile(lark / "lark_oapi.zip") as archive:
        assert sorted(archive.namelist()) == ["lark_oapi/__init__.py", "lark_oapi/__init__.pyc"]
        assert all(entry.compress_type == zipfile.ZIP_STORED for entry in archive.infolist())
    record = (lark / "lark_oapi-1.7.3.dist-info/RECORD").read_text(encoding="utf-8")
    assert "lark_oapi/__init__.py" not in record
    assert "lark_oapi.zip,sha256=" in record and "lark_oapi.pth,sha256=" in record
    assert (out / "wheels" / "mcp-2.0.0-py3-none-any.whl" / "mcp-2.0.0.dist-info" / "LICENSE").is_file()

    for path in out.rglob("*"):
        info = path.lstat()
        assert not stat.S_ISLNK(info.st_mode), path
        if stat.S_ISREG(info.st_mode):
            assert info.st_nlink == 1, path

    written = json.loads((out / "inputs.json").read_text(encoding="utf-8"))
    assert written == staged
    assert written["sourceCommit"] == COMMIT
    assert written["target"] == TARGET
    assert written["track"] == "stable"
    assert written["pythonVersion"] == "3.12.16"
    assert written["uvVersion"] == "0.11.7"
    assert written["wheel"] == bundle["mobe_wheel"].name
    omitted_by_path = {entry["path"]: entry for entry in written["provenance"]["python"]["omitted"]}
    assert omitted_by_path["python/lib/itcl4.3.8/libitclstub.a"] == {
        "path": "python/lib/itcl4.3.8/libitclstub.a",
        "reason": "static-library",
        "sha256": sha256_bytes(b"!<arch>\nfake-ar"),
        "size": len(b"!<arch>\nfake-ar"),
    }
    assert omitted_by_path["python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz"] == {
        "path": "python/lib/tcl9.0/cookiejar0.2/public_suffix_list.dat.gz",
        "reason": "tcl-tk",
        "sha256": sha256_bytes(b"\x1f\x8b\x08\x00fake-gz"),
        "size": len(b"\x1f\x8b\x08\x00fake-gz"),
    }
    assert omitted_by_path["python/lib/libtcl9.0.dylib"]["reason"] == "tcl-tk"
    assert omitted_by_path["python/lib/libtcl9tk9.0.dylib"]["reason"] == "tcl-tk"
    assert omitted_by_path["python/lib/python3.12/tkinter/__init__.py"]["reason"] == "tcl-tk"
    assert omitted_by_path["python/lib/python3.12/lib-dynload/_tkinter.cpython-312-darwin.so"]["reason"] == "tcl-tk"
    assert str(tmp_path) not in (out / "inputs.json").read_text(encoding="utf-8")
    assert set(recorded_dry_run["expected_packages"]) == {"mobe", "mcp", "typesafe-sdk", "lark-oapi"}


def test_stage_refuses_preexisting_output_and_wrong_target(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    bundle = _fixture_bundle(tmp_path)
    out = tmp_path / "existing"
    out.mkdir()
    (out / "keep.txt").write_text("precious", encoding="utf-8")

    with pytest.raises(stage_mod.StageError, match="already exists"):
        stage_mod.stage(
            wheel=bundle["mobe_wheel"],
            out=out,
            source_commit=COMMIT,
            pins_path=bundle["pins"],
            lock_path=bundle["lock"],
            uv_archive=bundle["uv"],
            python_archive=bundle["python"],
            wheels_dir=bundle["wheels_dir"],
            helpers_dir=bundle["helpers_dir"],
            offline=True,
            dry_run_runner=_noop_dry_run,
        )
    assert (out / "keep.txt").read_text(encoding="utf-8") == "precious"

    with pytest.raises(stage_mod.StageError, match="target"):
        stage_mod.stage(
            wheel=bundle["mobe_wheel"],
            out=tmp_path / "wrong-target",
            source_commit=COMMIT,
            target="x86_64-apple-darwin",
            pins_path=bundle["pins"],
            lock_path=bundle["lock"],
            uv_archive=bundle["uv"],
            python_archive=bundle["python"],
            wheels_dir=bundle["wheels_dir"],
            helpers_dir=bundle["helpers_dir"],
            offline=True,
            dry_run_runner=_noop_dry_run,
        )


@pytest.mark.parametrize(
    ("extra_member", "match"),
    [
        (("python/lib/escape.dylib", b"", tarfile.SYMTYPE, "../../etc/passwd"), "escap"),
        (("python/lib/escape-hard.dylib", b"", tarfile.LNKTYPE, "../etc/passwd"), "unsafe"),
        (("python/../evil.py", b"x", tarfile.REGTYPE, ""), "unsafe"),
        (("python/lib/python3.12/unexpected.gz", b"\x1f\x8b\x08\x00fake", tarfile.REGTYPE, ""), "blocked archive"),
        (("python/lib/bad_x86.dylib", MACHO_X86_64, tarfile.REGTYPE, ""), "arm64"),
    ],
)
def test_stage_refuses_unsafe_python_archive_members(tmp_path: Path, extra_member: tuple, match: str) -> None:
    stage_mod = load_offline_module("stage")
    bundle = _fixture_bundle(tmp_path, pbs_extra=[extra_member])
    out = tmp_path / "out-seed"
    with pytest.raises((stage_mod.StageError, ValueError), match=match):
        stage_mod.stage(
            wheel=bundle["mobe_wheel"],
            out=out,
            source_commit=COMMIT,
            pins_path=bundle["pins"],
            lock_path=bundle["lock"],
            uv_archive=bundle["uv"],
            python_archive=bundle["python"],
            wheels_dir=bundle["wheels_dir"],
            helpers_dir=bundle["helpers_dir"],
            offline=True,
            dry_run_runner=_noop_dry_run,
        )
    assert not out.exists()


def test_stage_refuses_non_arm64_uv_or_failed_dry_run_and_cleans_up(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    bad_uv = _fixture_bundle(tmp_path / "baduv", uv_bytes=MACHO_X86_64)
    out1 = tmp_path / "out1"
    with pytest.raises((stage_mod.StageError, ValueError), match="arm64"):
        stage_mod.stage(
            wheel=bad_uv["mobe_wheel"],
            out=out1,
            source_commit=COMMIT,
            pins_path=bad_uv["pins"],
            lock_path=bad_uv["lock"],
            uv_archive=bad_uv["uv"],
            python_archive=bad_uv["python"],
            wheels_dir=bad_uv["wheels_dir"],
            helpers_dir=bad_uv["helpers_dir"],
            offline=True,
            dry_run_runner=_noop_dry_run,
        )
    assert not out1.exists()

    good = _fixture_bundle(tmp_path / "dryfail")
    out2 = tmp_path / "out2"

    def failing_dry_run(**_kwargs: object) -> dict[str, object]:
        raise stage_mod.StageError("dry offline uv failed")

    with pytest.raises(stage_mod.StageError, match="dry offline uv"):
        stage_mod.stage(
            wheel=good["mobe_wheel"],
            out=out2,
            source_commit=COMMIT,
            pins_path=good["pins"],
            lock_path=good["lock"],
            uv_archive=good["uv"],
            python_archive=good["python"],
            wheels_dir=good["wheels_dir"],
            helpers_dir=good["helpers_dir"],
            offline=True,
            dry_run_runner=failing_dry_run,
        )
    assert not out2.exists()
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".out2.staging-")] == []


def test_stage_refuses_missing_sibling_helpers(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    bundle = _fixture_bundle(tmp_path)
    empty_helpers = tmp_path / "empty-helpers"
    empty_helpers.mkdir()
    with pytest.raises(stage_mod.StageError, match="wheels.py"):
        stage_mod.stage(
            wheel=bundle["mobe_wheel"],
            out=tmp_path / "out",
            source_commit=COMMIT,
            pins_path=bundle["pins"],
            lock_path=bundle["lock"],
            uv_archive=bundle["uv"],
            python_archive=bundle["python"],
            wheels_dir=bundle["wheels_dir"],
            helpers_dir=empty_helpers,
            offline=True,
            dry_run_runner=_noop_dry_run,
        )


def test_stage_materializes_internal_hardlink_and_rejects_link_cycle(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    good = _fixture_bundle(
        tmp_path / "hardlink",
        pbs_extra=[("python/lib/libpython-hard.dylib", b"", tarfile.LNKTYPE, "python/lib/libpython3.12.dylib")],
    )
    out = tmp_path / "out-hardlink"
    stage_mod.stage(
        wheel=good["mobe_wheel"],
        out=out,
        source_commit=COMMIT,
        pins_path=good["pins"],
        lock_path=good["lock"],
        uv_archive=good["uv"],
        python_archive=good["python"],
        wheels_dir=good["wheels_dir"],
        helpers_dir=good["helpers_dir"],
        offline=True,
        dry_run_runner=_noop_dry_run,
    )
    materialized = out / "python" / "lib" / "libpython-hard.dylib"
    assert materialized.is_file() and not materialized.is_symlink()
    assert materialized.lstat().st_nlink == 1
    assert materialized.read_bytes() == MACHO_ARM64

    cycle = _fixture_bundle(
        tmp_path / "cycle",
        pbs_extra=[
            ("python/lib/loop_a.dylib", b"", tarfile.SYMTYPE, "loop_b.dylib"),
            ("python/lib/loop_b.dylib", b"", tarfile.SYMTYPE, "loop_a.dylib"),
        ],
    )
    with pytest.raises(stage_mod.StageError, match="cycle"):
        stage_mod.stage(
            wheel=cycle["mobe_wheel"],
            out=tmp_path / "out-cycle",
            source_commit=COMMIT,
            pins_path=cycle["pins"],
            lock_path=cycle["lock"],
            uv_archive=cycle["uv"],
            python_archive=cycle["python"],
            wheels_dir=cycle["wheels_dir"],
            helpers_dir=cycle["helpers_dir"],
            offline=True,
            dry_run_runner=_noop_dry_run,
        )


def test_stage_omits_all_python_static_libraries_and_rejects_pyc_written_during_dry_run(tmp_path: Path) -> None:
    stage_mod = load_offline_module("stage")
    static_bytes = b"!<arch>\ndev-static-lib"
    bundle = _fixture_bundle(
        tmp_path / "staticlib",
        pbs_extra=[("python/lib/libdevstatic.a", static_bytes, tarfile.REGTYPE, "")],
    )
    out = tmp_path / "out-static"
    staged = stage_mod.stage(
        wheel=bundle["mobe_wheel"],
        out=out,
        source_commit=COMMIT,
        pins_path=bundle["pins"],
        lock_path=bundle["lock"],
        uv_archive=bundle["uv"],
        python_archive=bundle["python"],
        wheels_dir=bundle["wheels_dir"],
        helpers_dir=bundle["helpers_dir"],
        offline=True,
        dry_run_runner=_noop_dry_run,
    )
    assert not (out / "python" / "lib" / "libdevstatic.a").exists()
    omitted_by_path = {entry["path"]: entry for entry in staged["provenance"]["python"]["omitted"]}
    assert omitted_by_path["python/lib/libdevstatic.a"] == {
        "path": "python/lib/libdevstatic.a",
        "reason": "static-library",
        "sha256": sha256_bytes(static_bytes),
        "size": len(static_bytes),
    }

    def pyc_writing_dry_run(**kwargs: object) -> dict[str, object]:
        python_bin = Path(str(kwargs["python_bin"]))
        pycache = python_bin.parents[1] / "lib" / "python3.12" / "__pycache__"
        pycache.mkdir(parents=True, exist_ok=True)
        (pycache / "os.cpython-312.pyc").write_bytes(b"bytecode")
        return _noop_dry_run(**kwargs)

    out_pyc = tmp_path / "out-pyc"
    with pytest.raises(stage_mod.StageError, match="bytecode"):
        stage_mod.stage(
            wheel=bundle["mobe_wheel"],
            out=out_pyc,
            source_commit=COMMIT,
            pins_path=bundle["pins"],
            lock_path=bundle["lock"],
            uv_archive=bundle["uv"],
            python_archive=bundle["python"],
            wheels_dir=bundle["wheels_dir"],
            helpers_dir=bundle["helpers_dir"],
            offline=True,
            dry_run_runner=pyc_writing_dry_run,
        )
    assert not out_pyc.exists()


def test_stage_cli_rejects_preexisting_output_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stage_mod = load_offline_module("stage")
    bundle = _fixture_bundle(tmp_path)
    out = tmp_path / "already-here"
    out.mkdir()
    rc = stage_mod.main([
        "--wheel", str(bundle["mobe_wheel"]),
        "--out", str(out),
        "--source-commit", COMMIT,
        "--pins", str(bundle["pins"]),
        "--lock", str(bundle["lock"]),
        "--uv-archive", str(bundle["uv"]),
        "--python-archive", str(bundle["python"]),
        "--wheels-dir", str(bundle["wheels_dir"]),
        "--helpers-dir", str(bundle["helpers_dir"]),
        "--offline",
    ])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "already exists" in payload["error"]
    assert WHEEL_VERSION == "0.5.6"


@pytest.mark.parametrize("track", ["", "beta", "Internal"])
def test_stage_refuses_an_unknown_track_before_any_work(tmp_path: Path, track: str) -> None:
    stage_mod = load_offline_module("stage")
    out = tmp_path / "offline-seed"
    with pytest.raises(stage_mod.StageError, match="unsupported track"):
        stage_mod.stage(wheel=tmp_path / "missing.whl", out=out, source_commit=COMMIT, track=track)
    assert not out.exists()
