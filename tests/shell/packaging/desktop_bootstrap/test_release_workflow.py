"""Regression checks for the package-clients macOS release interfaces.

Decision record (2026-12-11): workflow dispatch matching, artifact naming,
Developer ID/notary/Team ID evidence, and the three signing entry modes are
release-gaps-owned compatibility surfaces. Thin-shell changes must not rename
or remove them. These are static checks only and never dispatch a workflow.
"""

from __future__ import annotations

import re

from tests.shell.packaging.desktop_bootstrap.support import ROOT

WORKFLOW = ROOT / ".github" / "workflows" / "package-clients.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def _job(name: str, next_name: str) -> str:
    return TEXT.split(f"\n  {name}:\n", 1)[1].split(f"\n  {next_name}:\n", 1)[0]


def test_run_name_remains_compatible_with_stable_formal_macos_dispatch_matching() -> None:
    expected = (
        "run-name: package-clients ${{ inputs.track }} ${{ inputs.sha || github.sha }} "
        "platforms=${{ inputs.platforms }} signing=${{ inputs.signing }}"
    )
    assert expected in TEXT
    example = "package-clients stable 1234567890abcdef1234567890abcdef12345678 platforms=macos signing=formal"
    assert re.fullmatch(
        r"package-clients stable [0-9a-f]{40} platforms=macos signing=formal",
        example,
    )


def test_candidate_and_signed_jobs_keep_the_client_macos_arm64_artifact_name() -> None:
    assert len(re.findall(r"^\s+name: client-macos-arm64$", TEXT, re.M)) == 2
    for section in (
        _job("desktop-macos", "desktop-macos-signed"),
        _job("desktop-macos-signed", "desktop-windows"),
    ):
        assert re.search(r"^\s+name: client-macos-arm64$", section, re.M)


def test_formal_job_keeps_signed_dmg_developer_id_notary_and_team_id_checks() -> None:
    section = _job("desktop-macos-signed", "desktop-windows")
    assert '"$RUNNER_TEMP"/macos-out/*_aarch64-signed.dmg' in section
    assert "Developer ID sign, notarize, and staple staged macOS app bundle" in section
    assert "--developer-id" in section
    assert "--discover-identity" in section
    assert '--notary-profile "$NOTARY_PROFILE"' in section
    assert "EXPECTED_TEAM_ID: X477ZWLC8H" in section
    assert "NOTARY_PROFILE: mobe-notary" in section
    assert 'test "$team" = "$EXPECTED_TEAM_ID"' in section
    assert "codesign -dvv" in section


def test_all_three_packaging_entry_modes_remain_in_their_original_steps() -> None:
    section = _job("desktop-macos-signed", "desktop-windows")
    for option in ("--build-only", "--from-staged", "--smoke-signed"):
        assert option in section
    assert section.index("--build-only") < section.index("--from-staged") < section.index("--smoke-signed")
    assert "--skip-prenotarize-launch" in section
    assert "emit-macos --mode candidate" in TEXT
    assert "emit-macos --mode formal" in section
