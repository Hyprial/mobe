"""The decision model directory is scoped to one ready TypeSafe preset instance."""

import pytest

from mobe.core.edge.adapters.provider.magpie.service import MagpieProvider
from mobe.core.runtime.ports import ModelProviderError


def test_configure_and_launch_read_the_same_live_decision_directory(tmp_path, monkeypatch):
    from mobe.core.edge.adapters.provider.magpie.admin import MagpieManagement
    from mobe.core.edge.adapters.provider.magpie.gateway import Gateway

    service = MagpieProvider(tmp_path)
    row = {"id": "typesafe-2", "preset": "typesafe", "off": False, "ready": True,
           "models": [{"id": "jev-latest", "on": True}, {"id": "jev-preview", "on": True}]}
    foreign = {**row, "id": "unrelated", "preset": "other"}
    state = {"providers": [row, foreign]}
    endpoint = Gateway("127.0.0.1", 34567)
    monkeypatch.setattr(MagpieManagement, "decision_inventory", lambda self: (endpoint, state), raising=False)
    models = ("typesafe-2/jev-latest", "typesafe-2/jev-preview")
    assert service.decision_models() == models
    result = service.prepare_decision_model(models[0])
    assert result.model_id == models[0] and result.gateway_url == endpoint.url
    assert result.allowed_models == models and result.gateway_key == "magpie"
    assert "gateway_key" not in repr(result)
    for forbidden in ("jev-latest", "unrelated/jev-latest", "group/test"):
        with pytest.raises(ModelProviderError, match="model_not_found"):
            service.prepare_decision_model(forbidden)
    state["providers"].append({**row, "id": "another-typesafe"})
    assert service.prepare_decision_model(models[0]).allowed_models == models
    row["models"][1]["on"] = False
    assert service.prepare_decision_model(models[0]).allowed_models == models[:1]
    with pytest.raises(ModelProviderError, match="model_not_found"):
        service.prepare_decision_model(models[1])
    state["providers"].pop()
    row["off"] = True
    assert not service.decision_models()
    with pytest.raises(ModelProviderError, match="model_not_found"):
        service.prepare_decision_model(models[0])
