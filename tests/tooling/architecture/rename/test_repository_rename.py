"""Repository-rename regressions for distribution and TS cleanup seams."""

from __future__ import annotations

import json
from pathlib import Path

import mobe.core.app.updates as updates


ROOT = Path(__file__).resolve().parents[4]


def test_upgrade_channel_default_is_the_public_download_host(monkeypatch) -> None:
    monkeypatch.delenv("MOBE_DL_BASE", raising=False)
    assert updates.channel_base() == "https://dl.hyprial.com"
    assert not hasattr(updates, "FORGEJO_GIT_URL")


def test_retired_ts_install_is_removed_before_fresh_python_install() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    operator_guide = (ROOT / "docs" / "guides" / "operator-guide.md").read_text(
        encoding="utf-8"
    )
    cutover = (ROOT / "docs" / "guides" / "cutover-runbook.md").read_text(encoding="utf-8")

    for text in (readme, operator_guide, cutover):
        assert "mobe-migrate-from-ts" not in text
    assert "npm uninstall -g @hyprial/harness-bridge" in operator_guide
    assert "https://dl.hyprial.com/install.sh | sh" in operator_guide
    assert "不迁移旧状态" in operator_guide
    assert "先删除旧版，再安装" in cutover


def test_wire_golden_sources_follow_archived_ts_repository_name() -> None:
    expectations = json.loads(
        (ROOT / "contract/wire/golden/expectations.json").read_text(encoding="utf-8")
    )
    external_sources = [
        source
        for expectation in expectations["cases"]
        for source in expectation["sources"]
        if source.startswith("../")
    ]
    assert external_sources
    assert all(source.startswith("../harness-bridge-ts/") for source in external_sources)
