"""Exercise the same bundle checks with small synthetic v1/v2 files, never production credentials."""

import hashlib
import json
import zipfile

import pytest

from scripts.ci.project_release import packages

SHA = "c" * 40
RUN = {"id": 49, "run_attempt": 2}
PLATFORMS = packages.DESKTOP | {packages.APK}


def client_fixture(folder, v2=True, defect="", targets=PLATFORMS):
    built = sorted({p for p, _ in targets})
    items = []
    platforms = {p: {"manifestFile": f"manifest-{p}.json"} for p in built}
    for row in platforms.values():
        (folder / row["manifestFile"]).write_text("{}")
    for platform, kind in sorted(targets):
        name = f"product.{kind}"
        path = folder / name
        path.write_text(kind)
        signing = {}
        if kind == "dmg":
            signing.update(
                mode="formal", notarized=defect != "unsigned", method="developer-id"
            )
        if kind == "apk":
            signing.update(method="persistent-keystore", certSha256="a" * 64)
        items.append(
            {
                "filename": name,
                "platform": platform,
                "kind": kind,
                "signing": signing,
                "sha256": packages.digest(path),
                "bytes": len(kind),
            }
        )
    doc = {
        "sourceCommit": SHA,
        "shortCommit": SHA[:7],
        "track": "stable",
        "version": "0.5.7",
        "platforms": platforms,
        "builtPlatforms": built,
        "files": items,
    }
    if v2:
        doc.update(expectedVersion="0.5.7", runId=49, runAttempt=2)
    if defect == "duplicate":
        items.append(items[0])
    if defect == "missing":
        items.pop()
    if defect == "wrong-commit":
        doc["sourceCommit"] = SHA[:7] + "d" * 33
    if defect == "wrong-run":
        doc["runAttempt"] = 1
    if defect == "wrong-inner-digest":
        items[0]["sha256"] = "0" * 64
    (folder / "clients-manifest.json").write_text(json.dumps(doc))
    table = folder / ("clients-SHA256SUMS" if v2 else "SHA256SUMS")
    table.write_bytes(
        "".join(
            f"{packages.digest(p)}  {p.name}\n" for p in sorted(folder.iterdir())
        ).encode()
    )
    if defect == "tampered":
        (folder / "product.dmg").write_bytes(b"changed")


@pytest.mark.parametrize("v2", [False, True])
def test_accept_bound_versions_and_preserve_individual_file_digests(tmp_path, v2):
    client_fixture(tmp_path, v2)
    result = packages.clients(tmp_path, SHA, "stable", "0.5.7", RUN, PLATFORMS)
    assert result["product.dmg"] == hashlib.sha256(b"dmg").hexdigest()
    assert result["product.apk"] == hashlib.sha256(b"apk").hexdigest()


@pytest.mark.parametrize(
    "defect",
    [
        "duplicate",
        "missing",
        "unsigned",
        "wrong-run",
        "wrong-commit",
        "tampered",
        "wrong-inner-digest",
    ],
)
def test_wrong_artifact_cannot_pass(tmp_path, defect):
    client_fixture(tmp_path, defect=defect)
    with pytest.raises(ValueError):
        packages.clients(tmp_path, SHA, "stable", "0.5.7", RUN, PLATFORMS)


@pytest.mark.parametrize(
    "name", ["../package", "/package", "x/part", "x\\file", ".env"]
)
def test_unsafe_bundle_rejected_before_extraction(tmp_path, name):
    src = tmp_path / "in.zip"
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr(name, b"")
    with pytest.raises(ValueError):
        packages.unpack(src, tmp_path / "artifacts")


@pytest.mark.parametrize(
    "change", ["ok", "wheel-index", "artifact", "ios", "dmg", "missing"]
)
def test_published_receipt_must_match_downloaded_artifacts(change):
    parts = {
        "wheels": {"artifact": 12, "sha256sums": "a" * 64},
        "clients": {
            "artifact": 13,
            "files": {"mac.dmg": "c" * 64, "manifest.json": "b" * 64},
        },
        "ios": {"build": "42.2"},
    }
    published = {
        "wheels": {"artifactId": 12, "sha256sums": "a" * 64, "conclusion": "success"},
        "clients": {
            "artifactId": 13,
            "files": [{"filename": "mac.dmg", "sha256": "c" * 64}],
            "conclusion": "success",
        },
        "ios": {"buildNumber": "42.2", "conclusion": "success"},
    }
    if change == "ok":
        packages.compare_published(parts, published)
        return
    if change == "wheel-index":
        published["wheels"]["sha256sums"] = "f" * 64
    if change == "artifact":
        published["clients"]["artifactId"] = 99
    if change == "ios":
        published["ios"]["buildNumber"] = "42.1"
    if change == "dmg":
        published["clients"]["files"][0]["sha256"] = "0" * 64
    if change == "missing":
        published["clients"]["files"].clear()
    with pytest.raises(ValueError):
        packages.compare_published(parts, published)


@pytest.mark.parametrize("v2", [False, True])
def test_057_desktop_bundle_does_not_require_an_android_build(tmp_path, v2):
    client_fixture(tmp_path, v2, targets=packages.DESKTOP)
    files = packages.clients(tmp_path, SHA, "stable", "0.5.7", RUN, PLATFORMS)
    assert "product.dmg" in files and "product.apk" not in files


def test_057_optional_apk_does_not_make_desktop_files_optional(tmp_path):
    client_fixture(tmp_path, targets=packages.DESKTOP - {("macos", "dmg")})
    with pytest.raises(ValueError, match="incomplete"):
        packages.clients(tmp_path, SHA, "stable", "0.5.7", RUN, PLATFORMS)
