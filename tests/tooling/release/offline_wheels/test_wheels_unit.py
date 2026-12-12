# Decisions:
# - Cross-platform unit tests exercise expand_wheel and rebuild_wheel without
#   requiring macOS codesign, covering valid deterministic ZIP_STORED builds,
#   post-sign RECORD regeneration without mutating expanded trees, isolated
#   `python -I -B -S` execution, and thorough rejection of malicious paths,
#   duplicates/casefold collisions, RECORD errors, links, special files, and
#   non-wheel inputs.
# - Casefold collisions inside expanded directories are also tested with a
#   simulated directory listing so macOS case-insensitive APFS still exercises
#   the collision detector in rebuild_wheel.
"""Cross-platform unit tests for packaging/clients/offline_seed/wheels.py."""

from __future__ import annotations

import csv
import io
import os
import stat
import struct
import subprocess
import sys
import warnings
import zipfile
from pathlib import Path

import pytest

from ._helpers import (
    OFFLINE_SEED_DIR,
    build_wheel_zip,
    default_metadata,
    default_wheel_metadata,
    make_record,
    set_tree_readonly,
    sha256_b64,
    sha256_hex,
    snapshot_tree,
)


def _read_record_rows(wheel_path: Path, dist_info: str) -> list[list[str]]:
    with zipfile.ZipFile(wheel_path, "r") as archive:
        text = archive.read(f"{dist_info}/RECORD").decode("utf-8")
    return list(csv.reader(io.StringIO(text, newline="")))


def test_expand_and_deterministic_zip_stored_rebuild_preserves_exec_modes(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "sample_pkg-1.2.3+gabcdef1-cp312-abi3-macosx_13_0_arm64.whl"
    wheel_path = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        dist="sample_pkg",
        version="1.2.3+gabcdef1",
        tags=["cp312-abi3-macosx_13_0_arm64"],
        purelib=False,
        files={
            "sample_pkg/__init__.py": b"VERSION = '1.2.3'\n",
            "sample_pkg/_bin/helper": b"#!/bin/sh\necho hi\n",
            "sample_pkg/data,quoted.txt": b"comma-file\n",
            "sample_pkg/utf8_caf\u00e9.txt": "café\n".encode("utf-8"),
        },
        exec_files={"sample_pkg/_bin/helper"},
    )
    expanded = tmp_path / "wheels" / wheel_name

    wheels_mod.expand_wheel(wheel_path, expanded)

    assert expanded.is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(os.lstat(expanded / "sample_pkg/_bin/helper").st_mode) == 0o755
        assert stat.S_IMODE(os.lstat(expanded / "sample_pkg/__init__.py").st_mode) == 0o644

    out1 = tmp_path / "out1" / wheel_name
    out2 = tmp_path / "out2" / wheel_name
    digest1 = wheels_mod.rebuild_wheel(expanded, out1)

    for rel in ("sample_pkg/__init__.py", "sample_pkg/_bin/helper"):
        os.utime(expanded / rel, (1_700_000_000, 1_700_000_000))
    digest2 = wheels_mod.rebuild_wheel(expanded, out2)

    assert digest1 == digest2
    assert digest1 == sha256_hex(out1)
    assert len(digest1) == 64
    assert digest1 == digest1.lower()
    assert out1.read_bytes() == out2.read_bytes()

    with zipfile.ZipFile(out1, "r") as archive:
        assert archive.comment == b""
        infos = archive.infolist()
        assert all(not info.is_dir() for info in infos)
        assert all(info.compress_type == zipfile.ZIP_STORED for info in infos)
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in infos)
        assert all(info.create_system == 3 for info in infos)
        assert all(info.extra == b"" and info.comment == b"" for info in infos)
        by_name = {info.filename: info for info in infos}
        if os.name == "posix":
            assert by_name["sample_pkg/_bin/helper"].external_attr == ((stat.S_IFREG | 0o755) << 16)
        assert by_name["sample_pkg/__init__.py"].external_attr == ((stat.S_IFREG | 0o644) << 16)
        assert infos[-1].filename == "sample_pkg-1.2.3+gabcdef1.dist-info/RECORD"


def test_post_sign_rebuild_regenerates_record_without_mutating_readonly_expanded(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "native_pkg-1!0.4.0-1-cp312-cp312-macosx_13_0_arm64.whl"
    dist_info = "native_pkg-1!0.4.0.dist-info"
    orig_bin = b"\xcf\xfa\xed\xfepre-sign-payload"
    signed_bin = b"\xcf\xfa\xed\xfepost-sign-payload-with-extra-signature-bytes"
    wheel_path = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        dist="native_pkg",
        version="1!0.4.0",
        build="1",
        tags=["cp312-cp312-macosx_13_0_arm64"],
        purelib=False,
        files={
            "native_pkg/__init__.py": b"X = 42\n",
            "native_pkg/_bin/tool": orig_bin,
        },
        exec_files={"native_pkg/_bin/tool"},
    )
    expanded = tmp_path / "wheels" / wheel_name
    wheels_mod.expand_wheel(wheel_path, expanded)

    record_before = (expanded / dist_info / "RECORD").read_bytes()
    (expanded / "native_pkg/_bin/tool").write_bytes(signed_bin)
    if os.name == "posix":
        os.chmod(expanded / "native_pkg/_bin/tool", 0o755)

    set_tree_readonly(expanded, True)
    try:
        before = snapshot_tree(expanded)
        rebuilt = tmp_path / "rebuilt" / wheel_name
        digest = wheels_mod.rebuild_wheel(expanded, rebuilt)
        after = snapshot_tree(expanded)
    finally:
        set_tree_readonly(expanded, False)

    assert before == after
    assert (expanded / dist_info / "RECORD").read_bytes() == record_before
    assert digest == sha256_hex(rebuilt)

    rows = _read_record_rows(rebuilt, dist_info)
    row_map = {row[0]: (row[1], row[2]) for row in rows}
    assert row_map["native_pkg/_bin/tool"] == (
        f"sha256={sha256_b64(signed_bin)}",
        str(len(signed_bin)),
    )
    assert row_map["native_pkg/__init__.py"] == (
        f"sha256={sha256_b64(b'X = 42\n')}",
        str(len(b"X = 42\n")),
    )
    assert row_map[f"{dist_info}/RECORD"] == ("", "")


def test_stdlib_only_works_under_python_isolated_no_site_mode(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "iso_pkg-0.1.0-py2.py3-none-any.whl"
    wheel_path = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        dist="iso_pkg",
        version="0.1.0",
        tags=["py2-none-any", "py3-none-any"],
    )
    expanded = tmp_path / "wheels" / wheel_name
    rebuilt = tmp_path / "out" / wheel_name
    script = (
        "import sys; from pathlib import Path; "
        f"sys.path.insert(0, {str(OFFLINE_SEED_DIR)!r}); "
        "import wheels; "
        f"wheels.expand_wheel(Path({str(wheel_path)!r}), Path({str(expanded)!r})); "
        f"print(wheels.rebuild_wheel(Path({str(expanded)!r}), Path({str(rebuilt)!r})))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == sha256_hex(rebuilt)


def test_expand_rejects_existing_destination_and_non_wheel_inputs(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"
    good_wheel = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        files={
            "sample_pkg/__init__.py": b"VALUE = 1\n",
            "sample_pkg/mod.py": b"OTHER = 2\n",
        },
    )

    existing_dir = tmp_path / "exists" / wheel_name
    existing_dir.mkdir(parents=True)
    with pytest.raises(ValueError, match="already exists"):
        wheels_mod.expand_wheel(good_wheel, existing_dir)

    if os.name == "posix":
        dangling = tmp_path / "dangling" / wheel_name
        dangling.parent.mkdir(parents=True)
        os.symlink(tmp_path / "missing-target", dangling)
        with pytest.raises(ValueError, match="already exists"):
            wheels_mod.expand_wheel(good_wheel, dangling)

    with pytest.raises(ValueError):
        wheels_mod.expand_wheel(tmp_path / "missing-1.0.0-py3-none-any.whl", tmp_path / "w1" / "missing-1.0.0-py3-none-any.whl")

    dir_input = tmp_path / "dir-1.0.0-py3-none-any.whl"
    dir_input.mkdir()
    with pytest.raises(ValueError):
        wheels_mod.expand_wheel(dir_input, tmp_path / "w2" / dir_input.name)

    if os.name == "posix":
        link_wheel = tmp_path / "link" / wheel_name
        link_wheel.parent.mkdir()
        os.symlink(good_wheel, link_wheel)
        with pytest.raises(ValueError, match="symlink"):
            wheels_mod.expand_wheel(link_wheel, tmp_path / "w3" / wheel_name)

    not_wheel = tmp_path / "archive.zip"
    not_wheel.write_bytes(good_wheel.read_bytes())
    with pytest.raises(ValueError, match="wheel filename"):
        wheels_mod.expand_wheel(not_wheel, tmp_path / "w4" / not_wheel.name)

    bad_name = tmp_path / "not-enough-parts.whl"
    bad_name.write_bytes(good_wheel.read_bytes())
    with pytest.raises(ValueError, match="wheel filename"):
        wheels_mod.expand_wheel(bad_name, tmp_path / "w5" / bad_name.name)

    bad_build = tmp_path / "sample_pkg-1.0.0-abc-py3-none-any.whl"
    bad_build.write_bytes(good_wheel.read_bytes())
    with pytest.raises(ValueError, match="build tag"):
        wheels_mod.expand_wheel(bad_build, tmp_path / "w6" / bad_build.name)

    with pytest.raises(ValueError, match="destination"):
        wheels_mod.expand_wheel(good_wheel, tmp_path / "w7" / "other-1.0.0-py3-none-any.whl")

    corrupt = tmp_path / "corrupt-1.0.0-py3-none-any.whl"
    corrupt.write_bytes(b"not a zip archive at all")
    dest = tmp_path / "w8" / corrupt.name
    with pytest.raises(ValueError):
        wheels_mod.expand_wheel(corrupt, dest)
    assert not dest.exists()


@pytest.mark.parametrize(
    "bad_path",
    [
        "../escape.py",
        "sample_pkg/../../escape.py",
        "/etc/passwd",
        "./sample_pkg/a.py",
        "sample_pkg/./a.py",
        "sample_pkg//a.py",
        "sample_pkg\\a.py",
        "C:/evil.py",
        "sample_pkg/bad\x01.py",
        "sample_pkg/bad\n.py",
    ],
)
def test_expand_rejects_malicious_zip_paths(
    wheels_mod, tmp_path: Path, bad_path: str
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"
    wheel_path = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        files={
            "sample_pkg/__init__.py": b"",
            bad_path: b"x",
        },
    )
    dest = tmp_path / "out" / wheel_name
    with pytest.raises(ValueError):
        wheels_mod.expand_wheel(wheel_path, dest)
    assert not dest.exists()


def _patch_zip_member_encrypted(wheel_path: Path, member_name: str) -> None:
    raw = bytearray(wheel_path.read_bytes())
    target = member_name.encode("utf-8")
    idx = 0
    patched = 0
    while True:
        pos = raw.find(b"PK\x03\x04", idx)
        if pos == -1:
            break
        name_len = struct.unpack_from("<H", raw, pos + 26)[0]
        if raw[pos + 30 : pos + 30 + name_len] == target:
            flags = struct.unpack_from("<H", raw, pos + 6)[0]
            struct.pack_into("<H", raw, pos + 6, flags | 0x1)
            patched += 1
        idx = pos + 4
    idx = 0
    while True:
        pos = raw.find(b"PK\x01\x02", idx)
        if pos == -1:
            break
        name_len = struct.unpack_from("<H", raw, pos + 28)[0]
        if raw[pos + 46 : pos + 46 + name_len] == target:
            flags = struct.unpack_from("<H", raw, pos + 8)[0]
            struct.pack_into("<H", raw, pos + 8, flags | 0x1)
            patched += 1
        idx = pos + 4
    assert patched == 2
    wheel_path.write_bytes(bytes(raw))


def test_expand_accepts_dir_entries_crlf_record_windows_attrs_and_case_dist_name(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "my_pkg-2026.7.22-py3-none-any.whl"
    dist_info = "My_Pkg-2026.7.22.dist-info"
    meta = default_metadata("My-Pkg", "2026.07.22")
    wheel_meta = default_wheel_metadata(["py3-none-any"])
    init_bytes = b"OK = True\n"
    crlf_record = (
        f"my_pkg/__init__.py,sha256={sha256_b64(init_bytes)},{len(init_bytes)}\r\n"
        f"{dist_info}/METADATA,sha256={sha256_b64(meta)},{len(meta)}\r\n"
        f"{dist_info}/WHEEL,sha256={sha256_b64(wheel_meta)},{len(wheel_meta)}\r\n"
        f"{dist_info}/RECORD,,\r\n"
    ).encode("utf-8")

    wheel_path = tmp_path / "in" / wheel_name
    wheel_path.parent.mkdir(parents=True)
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for dirname in ("my_pkg/", f"{dist_info}/"):
            dinfo = zipfile.ZipInfo(dirname)
            dinfo.create_system = 0
            dinfo.external_attr = 0
            archive.writestr(dinfo, b"")
        for rel, payload in (
            ("my_pkg/__init__.py", init_bytes),
            (f"{dist_info}/METADATA", meta),
            (f"{dist_info}/WHEEL", wheel_meta),
            (f"{dist_info}/RECORD", crlf_record),
        ):
            finfo = zipfile.ZipInfo(rel)
            finfo.create_system = 0
            finfo.external_attr = 0
            archive.writestr(finfo, payload)

    expanded = tmp_path / "wheels" / wheel_name
    wheels_mod.expand_wheel(wheel_path, expanded)

    out = tmp_path / "out" / wheel_name
    out.parent.mkdir(parents=True)
    out.write_bytes(b"stale-previous-output")
    digest = wheels_mod.rebuild_wheel(expanded, out)
    assert digest == sha256_hex(out)

    with zipfile.ZipFile(out, "r") as archive:
        assert all(not i.is_dir() for i in archive.infolist())
        rec_raw = archive.read(f"{dist_info}/RECORD")
        assert b"\r\n" not in rec_raw
        assert rec_raw.endswith(b"\n")


def test_expand_rejects_duplicate_casefold_unicode_and_prefix_collisions(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"

    dup_info = zipfile.ZipInfo("sample_pkg/__init__.py")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        dup_wheel = build_wheel_zip(
            tmp_path / "dup" / wheel_name,
            raw_entries=[(dup_info, b"shadowed")],
        )
    with pytest.raises(ValueError, match="duplicate"):
        wheels_mod.expand_wheel(dup_wheel, tmp_path / "out_dup" / wheel_name)

    case_wheel = build_wheel_zip(
        tmp_path / "case" / wheel_name,
        files={"sample_pkg/Foo.py": b"1", "sample_pkg/foo.py": b"2"},
    )
    with pytest.raises(ValueError, match="collision"):
        wheels_mod.expand_wheel(case_wheel, tmp_path / "out_case" / wheel_name)

    dir_case_wheel = build_wheel_zip(
        tmp_path / "dircase" / wheel_name,
        files={"Sample_Pkg/a.py": b"1", "sample_pkg/b.py": b"2"},
    )
    with pytest.raises(ValueError, match="collision"):
        wheels_mod.expand_wheel(dir_case_wheel, tmp_path / "out_dircase" / wheel_name)

    nfc_nfd_wheel = build_wheel_zip(
        tmp_path / "norm" / wheel_name,
        files={"sample_pkg/caf\u00e9.py": b"1", "sample_pkg/cafe\u0301.py": b"2"},
    )
    with pytest.raises(ValueError, match="collision"):
        wheels_mod.expand_wheel(nfc_nfd_wheel, tmp_path / "out_norm" / wheel_name)

    prefix_wheel = build_wheel_zip(
        tmp_path / "prefix" / wheel_name,
        files={"sample_pkg/sub": b"1", "sample_pkg/sub/a.py": b"2"},
    )
    with pytest.raises(ValueError, match="collision"):
        wheels_mod.expand_wheel(prefix_wheel, tmp_path / "out_prefix" / wheel_name)


def test_expand_rejects_links_special_files_encrypted_and_orphan_dirs_in_zip(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"

    link_info = zipfile.ZipInfo("sample_pkg/link.py")
    link_info.create_system = 3
    link_info.external_attr = (stat.S_IFLNK | 0o777) << 16
    link_wheel = build_wheel_zip(
        tmp_path / "link" / wheel_name,
        raw_entries=[(link_info, b"../outside")],
    )
    with pytest.raises(ValueError, match="symlink|regular"):
        wheels_mod.expand_wheel(link_wheel, tmp_path / "out_link" / wheel_name)

    fifo_info = zipfile.ZipInfo("sample_pkg/pipe")
    fifo_info.create_system = 3
    fifo_info.external_attr = (stat.S_IFIFO | 0o644) << 16
    fifo_wheel = build_wheel_zip(
        tmp_path / "fifo" / wheel_name,
        raw_entries=[(fifo_info, b"")],
    )
    with pytest.raises(ValueError, match="regular"):
        wheels_mod.expand_wheel(fifo_wheel, tmp_path / "out_fifo" / wheel_name)

    enc_wheel = build_wheel_zip(tmp_path / "enc" / wheel_name)
    _patch_zip_member_encrypted(enc_wheel, "sample_pkg/__init__.py")
    with pytest.raises(ValueError, match="encrypted"):
        wheels_mod.expand_wheel(enc_wheel, tmp_path / "out_enc" / wheel_name)

    nonempty_dir = zipfile.ZipInfo("sample_pkg/")
    nonempty_dir.create_system = 3
    nonempty_dir.external_attr = (stat.S_IFDIR | 0o755) << 16
    bad_dir_wheel = build_wheel_zip(
        tmp_path / "baddir" / wheel_name,
        raw_entries=[(nonempty_dir, b"payload-in-dir")],
    )
    with pytest.raises(ValueError, match="directory"):
        wheels_mod.expand_wheel(bad_dir_wheel, tmp_path / "out_baddir" / wheel_name)

    orphan_dir = zipfile.ZipInfo("empty_orphan/")
    orphan_dir.create_system = 3
    orphan_dir.external_attr = (stat.S_IFDIR | 0o755) << 16
    orphan_wheel = build_wheel_zip(
        tmp_path / "orphan" / wheel_name,
        raw_entries=[(orphan_dir, b"")],
    )
    with pytest.raises(ValueError, match="empty directory"):
        wheels_mod.expand_wheel(orphan_wheel, tmp_path / "out_orphan" / wheel_name)


def test_expand_rejects_metadata_and_record_issues(
    wheels_mod, tmp_path: Path
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"
    dist_info = "sample_pkg-1.0.0.dist-info"

    cases = [
        ("missing_record", {"include_record": False}),
        ("missing_metadata", {"include_metadata": False}),
        ("missing_wheel", {"include_wheel": False}),
        ("bad_dist_info_name", {"dist_info_dir": "other_pkg-1.0.0.dist-info"}),
        ("bad_wheel_version", {"wheel_bytes": default_wheel_metadata(["py3-none-any"], wheel_version="2.0")}),
        ("bad_tag", {"wheel_bytes": default_wheel_metadata(["cp312-cp312-macosx_13_0_arm64"])}),
        ("bad_meta_name", {"metadata_bytes": default_metadata("wrong-pkg", "1.0.0")}),
        ("bad_meta_ver", {"metadata_bytes": default_metadata("sample-pkg", "9.9.9")}),
        ("dup_meta_name", {"metadata_bytes": b"Metadata-Version: 2.1\nName: sample-pkg\nName: evil-pkg\nVersion: 1.0.0\n"}),
        ("non_utf8_record", {"record_bytes": b"\xff\xfe"}),
        ("bad_columns", {"record_bytes": b"sample_pkg/__init__.py,sha256=abc\n"}),
        ("empty_hash", {"record_bytes": f"sample_pkg/__init__.py,,10\n{dist_info}/METADATA,sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,1\n{dist_info}/WHEEL,sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,1\n{dist_info}/RECORD,,\n".encode("utf-8")}),
        ("md5_hash", {"record_bytes": f"sample_pkg/__init__.py,md5=1234,10\n{dist_info}/METADATA,sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,1\n{dist_info}/WHEEL,sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,1\n{dist_info}/RECORD,,\n".encode("utf-8")}),
        ("record_with_hash", {"record_bytes": f"sample_pkg/__init__.py,sha256={sha256_b64(b'VALUE = 1\\n')},10\n{dist_info}/METADATA,sha256={sha256_b64(default_metadata('sample-pkg', '1.0.0'))},{len(default_metadata('sample-pkg', '1.0.0'))}\n{dist_info}/WHEEL,sha256={sha256_b64(default_wheel_metadata(['py3-none-any']))},{len(default_wheel_metadata(['py3-none-any']))}\n{dist_info}/RECORD,sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,1\n".encode("utf-8")}),
    ]
    for label, kwargs in cases:
        whl = build_wheel_zip(tmp_path / label / wheel_name, **kwargs)
        dest = tmp_path / f"out_{label}" / wheel_name
        with pytest.raises(ValueError):
            wheels_mod.expand_wheel(whl, dest)
        assert not dest.exists(), f"{label} left destination behind"

    tampered_record = make_record(
        [
            ("sample_pkg/__init__.py", b"TAMPERED"),
            (f"{dist_info}/METADATA", default_metadata("sample-pkg", "1.0.0")),
            (f"{dist_info}/WHEEL", default_wheel_metadata(["py3-none-any"])),
        ],
        f"{dist_info}/RECORD",
    )
    tampered_whl = build_wheel_zip(
        tmp_path / "tampered" / wheel_name,
        record_bytes=tampered_record,
    )
    with pytest.raises(ValueError, match="digest|size|hash"):
        wheels_mod.expand_wheel(tampered_whl, tmp_path / "out_tampered" / wheel_name)

    unlisted_whl = build_wheel_zip(
        tmp_path / "unlisted" / wheel_name,
        raw_entries=[(zipfile.ZipInfo("sample_pkg/sneaky.py"), b"evil")],
    )
    with pytest.raises(ValueError, match="RECORD"):
        wheels_mod.expand_wheel(unlisted_whl, tmp_path / "out_unlisted" / wheel_name)

    two_dist_info_whl = build_wheel_zip(
        tmp_path / "twodi" / wheel_name,
        files={
            "sample_pkg/__init__.py": b"1",
            "extra-1.0.0.dist-info/METADATA": default_metadata("extra", "1.0.0"),
        },
    )
    with pytest.raises(ValueError, match="dist-info"):
        wheels_mod.expand_wheel(two_dist_info_whl, tmp_path / "out_twodi" / wheel_name)


def test_rebuild_rejects_bad_expanded_tree_links_record_and_output_paths(
    wheels_mod, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel_name = "sample_pkg-1.0.0-py3-none-any.whl"
    dist_info = "sample_pkg-1.0.0.dist-info"
    good_wheel = build_wheel_zip(
        tmp_path / "in" / wheel_name,
        files={
            "sample_pkg/__init__.py": b"VALUE = 1\n",
            "sample_pkg/mod.py": b"OTHER = 2\n",
        },
    )

    def fresh_expanded(tag: str) -> Path:
        dest = tmp_path / tag / wheel_name
        wheels_mod.expand_wheel(good_wheel, dest)
        return dest

    with pytest.raises(ValueError):
        wheels_mod.rebuild_wheel(tmp_path / "missing-1.0.0-py3-none-any.whl", tmp_path / "o1.whl")

    with pytest.raises(ValueError):
        wheels_mod.rebuild_wheel(good_wheel, tmp_path / "o2.whl")

    exp_bad_name = tmp_path / "not_a_wheel_dir"
    exp_bad_name.mkdir()
    with pytest.raises(ValueError, match="wheel filename"):
        wheels_mod.rebuild_wheel(exp_bad_name, tmp_path / "o3.whl")

    exp_out_inside = fresh_expanded("inside")
    with pytest.raises(ValueError, match="inside"):
        wheels_mod.rebuild_wheel(exp_out_inside, exp_out_inside / "out.whl")

    out_dir = tmp_path / "out_is_dir"
    out_dir.mkdir()
    with pytest.raises(ValueError):
        wheels_mod.rebuild_wheel(exp_out_inside, out_dir)

    if os.name == "posix":
        link_exp = tmp_path / "link_exp" / wheel_name
        link_exp.parent.mkdir()
        os.symlink(exp_out_inside, link_exp)
        with pytest.raises(ValueError, match="symlink|directory"):
            wheels_mod.rebuild_wheel(link_exp, tmp_path / "o4.whl")

        link_out = tmp_path / "link_out.whl"
        os.symlink(tmp_path / "target.whl", link_out)
        with pytest.raises(ValueError, match="symlink"):
            wheels_mod.rebuild_wheel(exp_out_inside, link_out)

    exp_extra = fresh_expanded("extra")
    (exp_extra / "sample_pkg/untracked.py").write_bytes(b"rogue")
    with pytest.raises(ValueError, match="RECORD"):
        wheels_mod.rebuild_wheel(exp_extra, tmp_path / "o5.whl")

    exp_missing = fresh_expanded("missing_file")
    (exp_missing / "sample_pkg/mod.py").unlink()
    with pytest.raises(ValueError, match="RECORD"):
        wheels_mod.rebuild_wheel(exp_missing, tmp_path / "o6.whl")

    exp_missing_rec = fresh_expanded("missing_record")
    (exp_missing_rec / dist_info / "RECORD").unlink()
    with pytest.raises(ValueError, match="RECORD"):
        wheels_mod.rebuild_wheel(exp_missing_rec, tmp_path / "o6b.whl")

    exp_dup_rec = fresh_expanded("dup_record")
    rec_path = exp_dup_rec / dist_info / "RECORD"
    rec_path.write_text(
        rec_path.read_text(encoding="utf-8") + f"sample_pkg/MOD.py,sha256={sha256_b64(b'x')},1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="collision|duplicate"):
        wheels_mod.rebuild_wheel(exp_dup_rec, tmp_path / "o6c.whl")

    exp_empty_sub = fresh_expanded("empty_sub")
    (exp_empty_sub / "sample_pkg/empty_subdir").mkdir()
    with pytest.raises(ValueError, match="empty directory"):
        wheels_mod.rebuild_wheel(exp_empty_sub, tmp_path / "o7.whl")

    exp_bad_rec = fresh_expanded("bad_rec")
    (exp_bad_rec / dist_info / "RECORD").write_text(
        f"sample_pkg/__init__.py,md5=deadbeef,10\n{dist_info}/RECORD,,\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        wheels_mod.rebuild_wheel(exp_bad_rec, tmp_path / "o8.whl")

    if os.name == "posix":
        exp_symlink = fresh_expanded("inner_link")
        os.symlink(exp_symlink / "sample_pkg/__init__.py", exp_symlink / "sample_pkg/link.py")
        with pytest.raises(ValueError, match="symlink"):
            wheels_mod.rebuild_wheel(exp_symlink, tmp_path / "o9.whl")

        exp_dir_symlink = fresh_expanded("inner_dir_link")
        os.symlink(exp_dir_symlink / "sample_pkg", exp_dir_symlink / "linked_dir")
        with pytest.raises(ValueError, match="symlink"):
            wheels_mod.rebuild_wheel(exp_dir_symlink, tmp_path / "o9b.whl")

        exp_fifo = fresh_expanded("inner_fifo")
        os.mkfifo(exp_fifo / "sample_pkg/pipe")
        with pytest.raises(ValueError, match="special file|regular"):
            wheels_mod.rebuild_wheel(exp_fifo, tmp_path / "o10.whl")

    exp_casefold = fresh_expanded("casefold_sim")
    real_listdir = os.listdir
    real_lstat = os.lstat
    target_pkg = exp_casefold / "sample_pkg"
    (target_pkg / "Foo.py").write_bytes(b"1")

    def fake_listdir(path: os.PathLike[str] | str) -> list[str]:
        if Path(path) == target_pkg:
            return ["__init__.py", "Foo.py", "foo.py", "mod.py"]
        return real_listdir(path)

    def fake_lstat(path: os.PathLike[str] | str) -> os.stat_result:
        p = Path(path)
        if p.parent == target_pkg and p.name == "foo.py":
            return real_lstat(target_pkg / "Foo.py")
        return real_lstat(path)

    monkeypatch.setattr(os, "listdir", fake_listdir)
    monkeypatch.setattr(os, "lstat", fake_lstat)
    with pytest.raises(ValueError, match="collision"):
        wheels_mod.rebuild_wheel(exp_casefold, tmp_path / "o11.whl")
