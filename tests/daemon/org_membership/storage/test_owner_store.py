"""Personal-org removal (J10) and binding.json guard (J21)."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from mobe.identity import OrgMembership, org_space_name

OWNER = "owner@example"
SRC_ROOT = Path(__file__).resolve().parents[4] / "src" / "mobe"
REPO_ROOT = Path(__file__).resolve().parents[4]


def test_personal_org_symbols_and_module_are_removed() -> None:
    import mobe.daemon as daemon
    import mobe.core.domain.cells.kinds.org.membership as membership

    for symbol in (
        "ORG_KIND_PERSONAL",
        "PERSONAL_ORG_PREFIX",
        "personal_org_for",
    ):
        assert not hasattr(OrgMembership, symbol), symbol

    for symbol in (
        "PersonalOrgService",
        "PersonalOrgResult",
        "PersonalOrgSpace",
        "PersonalOrgOwnerStore",
        "personal_org_for",
        "resolve_personal_org",
        "ensure_personal_org",
        "OWNER_SCOPE_PERSONAL_ORG",
    ):
        assert not hasattr(membership, symbol), symbol
        assert not hasattr(daemon, symbol), symbol
        assert symbol not in daemon.__all__

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.core.domain.cells.kinds.org.membership.personal")

    with pytest.raises(ValueError):
        org_space_name("personal-owner-example")


def test_source_removes_legacy_binding_json_and_personal_org_markers_and_keeps_machine_binding(
    tmp_path: Path,
) -> None:
    from mobe.core.domain.cells.kinds.user.device import (
        MachineBinding,
        machine_binding_path,
        read_machine_binding,
        write_machine_binding,
    )

    machine_binding = SRC_ROOT / "core/domain/cells/kinds/user/device/machine_binding.py"
    assert machine_binding.is_file()
    assert "state/tailcat/machine-binding.json" in machine_binding.read_text(encoding="utf-8")
    expected_path = tmp_path / "state/tailcat/machine-binding.json"
    binding = MachineBinding(machine_fingerprint="a" * 64)
    assert machine_binding_path(tmp_path) == expected_path
    assert read_machine_binding(tmp_path) is None
    write_machine_binding(tmp_path, binding)
    assert json.loads(expected_path.read_text(encoding="utf-8")) == binding.as_record()
    assert read_machine_binding(tmp_path) == binding

    forbidden = (
        "ORG_KIND_PERSONAL",
        "personal_org_for",
        "ensure_personal_org",
        "resolve_personal_org",
        "AGENT_LAST_ORG",
        "AGENT_PERSONAL_ORG",
    )
    for path in sorted(SRC_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            assert "binding.json" not in line.replace("machine-binding.json", ""), f"{path}: {line}"
        for marker in forbidden:
            assert marker not in text, f"{path} still references {marker}"


def test_non_worm_sources_reject_retired_personal_org_terms() -> None:
    retired = (
        "personal-example",
        "personal-only",
        "org.personal.ensure",
        "ORG_KIND_PERSONAL",
        "personal_org_for",
        "ensure_personal_org",
        "resolve_personal_org",
        "AGENT_LAST_ORG",
        "AGENT_PERSONAL_ORG",
    )
    active_gui_docs = (
        REPO_ROOT / "gui" / "docs" / "modules" / "dev-04.md",
        REPO_ROOT / "gui" / "docs" / "org" / "interaction-design.zh-CN.md",
        REPO_ROOT / "gui" / "docs" / "org" / "prd.zh-CN.md",
        REPO_ROOT / "gui" / "docs" / "business-lines" / "org-members.zh-CN.md",
        REPO_ROOT / "docs" / "gui" / "org" / "index.html",
    )
    for doc in active_gui_docs:
        assert not doc.is_relative_to(REPO_ROOT / "docs" / "notes")
    targets = (
        *sorted((REPO_ROOT / "src" / "mobe").rglob("*.py")),
        *sorted((REPO_ROOT / "gui" / "src").rglob("*.ts")),
        *sorted((REPO_ROOT / "gui" / "src").rglob("*.tsx")),
        REPO_ROOT / "contract" / "daemon-request" / "openapi.json",
        REPO_ROOT / "contract" / "daemon-request" / "README.md",
        REPO_ROOT / "contract" / "org-network" / "membership.md",
        REPO_ROOT / "gui" / "src" / "dev" / "contract-mock" / "contract.generated.json",
        *active_gui_docs,
    )
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for term in retired:
            assert term not in text, f"{path} still references retired term {term}"
    retired_doc_terms = (
        "个人组织",
        "personal organization",
        "我的组织（个人）",
        "work/personal",
        "兜底归属",
        "至少属于一个组织",
    )
    for doc in active_gui_docs:
        text = doc.read_text(encoding="utf-8")
        for term in retired_doc_terms:
            assert term not in text, (
                f"{doc} still prescribes the retired org model via term {term}"
            )
