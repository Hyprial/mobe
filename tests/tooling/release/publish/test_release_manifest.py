import hashlib
from pathlib import Path

import pytest


@pytest.fixture
def verify_manifest(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "scripts/ci"))
    from stable_release import verify_manifest
    return verify_manifest


def test_manifest_is_bound_to_each_filename_and_exact_bytes(tmp_path, verify_manifest):
    wheel = tmp_path / "mobe-1-cp312-abi3-win_amd64.whl"
    wheel.write_bytes(b"wheel")
    row = f"{hashlib.sha256(b'wheel').hexdigest()}  {wheel.name}\n"
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(row)
    verify_manifest(sums, [wheel])
    for bad in (row * 2, row.replace(wheel.name, "../other.whl"), "", row.replace(row[:64], "0" * 64)):
        sums.write_text(bad)
        with pytest.raises(ValueError):
            verify_manifest(sums, [wheel])


@pytest.mark.parametrize("failure", ["none", "sdist", "moving-tag"])
def test_complete_stage_is_verified_again_after_approval(tmp_path, monkeypatch, failure):
    from tests.tooling.ci.tailcat_wheel.test_verify import TARGETS, write_wheel

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "scripts/ci"))
    import stable_release

    version, sha = "0.5.5.5", "a" * 40
    resolved = iter([sha, "b" * 40 if failure == "moving-tag" else sha])
    monkeypatch.setattr(stable_release, "resolve", lambda tag: next(resolved))
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    wheels = [write_wheel(tmp_path, target, version=version, commit=sha, abi="cp312-abi3") for target in TARGETS]
    rows = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in wheels]
    (tmp_path / "SHA256SUMS").write_text("".join(rows))
    if failure == "sdist":
        (tmp_path / "mobe-0.5.5.5.tar.gz").touch()
    if failure == "none":
        assert stable_release.verify_release("v" + version, tmp_path, False) == sha
    else:
        with pytest.raises(ValueError, match="unexpected file|stable moved"):
            stable_release.verify_release("v" + version, tmp_path, False)


@pytest.mark.parametrize("case", ["v2-matches-with-held-legacy", "v2-404-fallback", "v2-differs"])
def test_stable_release_main_verifies_complete_public_manifest(tmp_path, monkeypatch, case):
    from tests.tooling.ci.tailcat_wheel.test_verify import TARGETS, write_wheel

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "scripts/ci"))
    import stable_release

    version, sha = "0.5.6.3", "a" * 40
    monkeypatch.setattr(stable_release, "resolve", lambda tag: sha)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    wheels = [write_wheel(tmp_path, target, version=version, commit=sha, abi="cp312-abi3") for target in TARGETS]
    rows = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in wheels]
    manifest = "".join(rows).encode("ascii")
    (tmp_path / "SHA256SUMS").write_bytes(manifest)
    held_legacy = "".join(rows).replace(f"mobe-{version}-cp312-abi3-win_amd64.whl",
                                        "mobe-0.5.5.7-cp312-abi3-win_amd64.whl").encode("ascii")
    verified_wheels: list[str] = []
    seen_urls: list[str] = []

    def fake_verify_public(obj):
        verified_wheels.append(obj.key)

    def fake_fetch(url: str) -> bytes:
        seen_urls.append(url)
        if url.endswith("/SHA256SUMS.v2"):
            if case == "v2-404-fallback":
                raise FileNotFoundError(url)
            return b"wrong\n" if case == "v2-differs" else manifest
        if url.endswith("/SHA256SUMS"):
            return held_legacy if case == "v2-matches-with-held-legacy" else manifest
        raise AssertionError(url)

    monkeypatch.setattr(stable_release, "verify_public", fake_verify_public)
    monkeypatch.setattr(stable_release, "public_manifest", fake_fetch)
    if case == "v2-differs":
        with pytest.raises(ValueError, match="manifest differs"):
            stable_release.main(["v" + version, str(tmp_path)])
    else:
        stable_release.main(["v" + version, str(tmp_path)])
        assert sorted(verified_wheels) == sorted(f"wheel/stable/{w.name}" for w in wheels)
        assert seen_urls[0].endswith("/wheel/stable/SHA256SUMS.v2")
        if case == "v2-matches-with-held-legacy":
            assert len(seen_urls) == 1
        else:
            assert seen_urls[1].endswith("/wheel/stable/SHA256SUMS")
