"""Authentication source selection must distinguish native files from Key grants."""

import json

import pytest

from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.harness.model_provider import pi_provider_environment


@pytest.mark.parametrize("environment", [{}, {"DEEPSEEK_API_KEY": "synthetic-grant"}])
def test_pi_marks_only_native_deepseek_and_clears_previous_selection(tmp_path, environment):
    root = tmp_path / "native"
    root.mkdir(mode=0o700)
    (root / "auth.json").write_text(json.dumps({"deepseek": {"type": "api_key", "key": "synthetic-native"}}))
    selected = []
    spec = HarnessLaunchSpec(name="worker", harness="pi", headless=True, model_provider="deepseek", model="deepseek-flash")
    result = pi_provider_environment(spec, environment, native_root=root,
        allow_legacy_home_fallback=False, on_native_selected=selected.append)
    assert selected == ([None] if environment else [None, root])
    assert result == environment


def test_unsupported_pi_source_keeps_confirmation_unknown(tmp_path):
    selected = []
    spec = HarnessLaunchSpec(name="worker", harness="pi", headless=True, model_provider="openai", model="gpt-5")
    pi_provider_environment(spec, {}, native_root=tmp_path, on_native_selected=selected.append)
    assert selected == [None]
