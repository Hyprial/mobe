"""Keep the model-gateway recipient docs tied to the code that manages the provider."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from mobe.core.app.application.netendpoints.gateway_pass import _WARN, STATE_EVENT
from mobe.core.app.composition import build_grant_gateways

ROOT = Path(__file__).resolve().parents[4]
GUIDE = ROOT / "docs" / "guides" / "service-grants-recipient.md"
CONTRACT = ROOT / "contract" / "service-grants" / "README.md"
ADAPTER = ROOT / "src" / "mobe" / "core" / "edge" / "adapters" / "provider" / "magpie" / "grants.py"
STATE_ROW = re.compile(r"^\| `([a-z]+)` \| (info|warn) \|", re.MULTILINE)


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    rest = text[start + len(heading):]
    end = re.search(r"^#{2,4} ", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def _guide_section() -> str:
    return _section(GUIDE.read_text(encoding="utf-8"), "#### 3a. ")


def _contract_states() -> dict[str, str]:
    text = _section(CONTRACT.read_text(encoding="utf-8"), "`service.grant.gateway.state.state`:")
    return dict(STATE_ROW.findall(text))


def _adapter_states() -> set[str]:
    tree = ast.parse(ADAPTER.read_text(encoding="utf-8"))
    [gateways] = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MagpieGrantGateways"]
    return {
        node.value
        for method in gateways.body
        if isinstance(method, ast.FunctionDef) and method.name != "__init__"
        for node in ast.walk(method)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_the_model_gateway_section_never_sends_the_recipient_to_bind_a_key():
    section = _guide_section()
    for misleading in ("agent secret grant", "grant-key", "provider-configure", "--field-name", "expectedRevision"):
        assert misleading not in section


def test_guide_and_contract_list_the_same_states_the_adapter_returns():
    guide = dict(STATE_ROW.findall(_guide_section()))
    contract = _contract_states()
    assert guide == contract
    assert set(contract) == _adapter_states()


def test_warning_states_and_event_name_match_the_pass():
    assert {state for state, level in _contract_states().items() if level == "warn"} == _WARN
    contract = CONTRACT.read_text(encoding="utf-8")
    assert f"| `{STATE_EVENT}` |" in _section(contract, "## Log events")
    assert f"`{STATE_EVENT}`" in _guide_section()


def test_the_contract_names_the_ledger_the_daemon_writes(tmp_path):
    ledger = build_grant_gateways(tmp_path / "state")._ledger.relative_to(tmp_path).as_posix()
    assert f"| `{ledger}` | 0600 |" in _section(CONTRACT.read_text(encoding="utf-8"), "## Files on the recipient")
    assert f"`{ledger}`" in _guide_section()


def test_the_untested_real_path_stays_marked_until_e2e_evidence():
    section = _guide_section()
    assert "UNKNOWN" in section
    assert "E2E-033" in section


def test_every_cited_test_file_exists():
    cited = re.findall(r"`(tests/[^`]+\.py)`", _guide_section())
    assert cited
    for path in cited:
        assert (ROOT / path).is_file(), path


def test_the_expose_command_turns_the_proxy_preface_off():
    section = _guide_section()
    assert "--proxy-protocol none --kind model-gateway" in section
    assert "`MODEL_GATEWAY_PROXY_UNSUPPORTED`" in section
