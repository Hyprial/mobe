"""New connections have no public launch switch or ambient credential fallback."""

import json
from pathlib import Path

import pytest

from mobe.core.edge.adapters.harness.pi.bindings.launch import bind_launch, PiModelBindingError, start_failure
from mobe.core.edge.adapters.harness.pi.bindings.errors import PI_VERSION_TEXT, failure_data
from mobe.kernel import redact
from .test_binding import binding


def payload(tmp_path, version="1.2.0"):
    package = tmp_path / "sdk"
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"version": version}))
    session = tmp_path / "agent" / "state" / "pi"
    session.mkdir(parents=True)
    return {"piPackageRoot": str(package), "sessionRoot": str(session)}


def test_bound_payload_never_contains_key(tmp_path):
    data, env = payload(tmp_path), {}
    bind_launch(data, env, binding=binding(), agent_home=tmp_path / "agent", mode="rpc")
    assert "synthetic-pi-test-key" not in json.dumps(data)
    assert env == {"MOBE_PI_CONNECTION_KEY": "synthetic-pi-test-key"}
    assert data["modelBinding"]["bindingRef"].startswith("fixture:")


@pytest.mark.parametrize("version", ["0.84.0", "0.85.2", "1.2.0-beta", "1.3.1", "2.0.0"])
def test_unverified_version_refused(tmp_path, version):
    data = payload(tmp_path, version)
    with pytest.raises(PiModelBindingError) as error:
        bind_launch(data, {}, binding=binding(), agent_home=tmp_path / "agent", mode="rpc")
    assert error.value.data == {"phase": "admission", "reason": "sdk-version"}
    sentence = str(error.value)
    assert sentence == PI_VERSION_TEXT == (
        "Unsupported Pi version. A Pi Agent with a bound model needs Pi 0.85.1, 1.2.0, 1.3.0 or 1.11.0. "
        "Run: npm install -g @earendil-works/pi-coding-agent@1.11.0"
    )
    code = error.value.code
    published = f"harness.ensure failed: {code}: {sentence}"
    assert failure_data(code, published) == error.value.data
    assert redact(published) == published and len(published) <= 300


@pytest.mark.parametrize("prefix", ["", "harness.ensure failed: MODEL_COMBINATION_UNSUPPORTED: "])
def test_a_version_refusal_keeps_its_reason_in_the_new_and_the_saved_form(prefix):
    code, expected = "MODEL_COMBINATION_UNSUPPORTED", {"phase": "admission", "reason": "sdk-version"}
    for sentence in (PI_VERSION_TEXT, "MODEL_COMBINATION_UNSUPPORTED: admission/sdk-version"):
        assert failure_data(code, prefix + sentence) == expected
        assert failure_data(code, prefix + sentence + " and more") == {}
    assert failure_data(code, prefix + f"{code}: admission/session-storage")["reason"] == "session-storage"


@pytest.mark.parametrize("problem", ["not-installed", "not-running", "no-models", "unknown"])
def test_a_magpie_refusal_keeps_its_problem_through_the_launch(problem):
    from mobe.core.runtime.agent.model_binding.coordinator import refuse
    from mobe.kernel import DaemonRequestError

    code, reason = (("TARGET_NOT_FOUND", "model-not-found") if problem == "no-models"
                    else ("SERVICE_UNAVAILABLE", "gateway-unavailable"))
    with pytest.raises(DaemonRequestError) as error:
        refuse(code, reason, "admission", problem=problem)
    published = f"harness.ensure failed: {code}: {error.value}"
    assert failure_data(code, published) == error.value.data
    assert failure_data(code, published + " and more") == {}


def test_a_windows_open_gateway_refusal_keeps_its_problem_through_the_launch():
    from mobe.core.edge.adapters.provider.magpie.service import OPEN_GATEWAY
    from mobe.core.runtime.agent.model_binding.coordinator import refuse
    from mobe.kernel import DaemonRequestError

    with pytest.raises(DaemonRequestError) as error:
        refuse("SERVICE_UNAVAILABLE", "gateway-unavailable", "admission", guidance=OPEN_GATEWAY, problem="not-running")
    assert len(str(error.value)) <= 300
    published = f"harness.ensure failed: SERVICE_UNAVAILABLE: {error.value}"
    assert failure_data("SERVICE_UNAVAILABLE", published) == error.value.data
    assert failure_data("TARGET_NOT_FOUND", published) == {}
    assert failure_data("SERVICE_UNAVAILABLE", published + " and more") == {}


def test_the_page_test_reads_the_sentence_this_adapter_sends():
    page_test = Path(__file__).parents[5] / "gui/tests/features/agents/pi-version.test.ts"
    assert f"'{PI_VERSION_TEXT}'" in page_test.read_text(encoding="utf-8")


def test_external_and_shared_roots_refused(tmp_path, monkeypatch):
    data = payload(tmp_path)
    foreign = tmp_path / "external"
    foreign.mkdir()
    with pytest.raises(PiModelBindingError, match="session-storage"):
        bind_launch(data, {}, binding=binding(), agent_home=foreign, mode="rpc")
    monkeypatch.setattr("mobe.kernel.manysys.local_filesystem", lambda _: False)
    with pytest.raises(PiModelBindingError, match="session-storage"):
        bind_launch(data, {}, binding=binding(), agent_home=tmp_path / "agent", mode="rpc")


def test_marker_decodes_without_copying_stderr():
    error = start_failure(b"secret must not escape\nMOBE_PI_START_FAILURE:MODEL_RESUME_MISMATCH\nresume/provenance-missing\n")
    assert error.code == "MODEL_RESUME_MISMATCH"
    assert error.data["reason"] == "provenance-missing"
    assert "secret" not in str(error)
    assert start_failure(b"untrusted MODEL_SESSION_BUSY text") is None


def test_root_alias_is_refused_before_canonicalization(tmp_path):
    data = payload(tmp_path)
    alias = tmp_path / "agent" / "alias"
    alias.symlink_to(tmp_path / "agent" / "state" / "pi", target_is_directory=True)
    data["sessionRoot"] = str(alias)
    with pytest.raises(PiModelBindingError, match="session-storage"):
        bind_launch(data, {}, binding=binding(), agent_home=tmp_path / "agent", mode="rpc")


def test_missing_key_marker_is_classified():
    error = start_failure(b"MOBE_PI_START_FAILURE:MODEL_AUTH_UNAVAILABLE\nauthorize/missing\n")
    assert error.code == "MODEL_AUTH_UNAVAILABLE"
    assert error.data == {"phase": "authorize", "reason": "missing"}


def test_arbitrary_subtree_inside_agent_home_is_not_managed_sessions(tmp_path):
    data = payload(tmp_path)
    foreign = tmp_path / "agent" / "workspace" / "arbitrary"
    foreign.mkdir(parents=True)
    data["sessionRoot"] = str(foreign)
    with pytest.raises(PiModelBindingError, match="session-storage"):
        bind_launch(data, {}, binding=binding(), agent_home=tmp_path / "agent", mode="rpc")


@pytest.mark.parametrize("same", [True, False])
def test_explicit_selection_must_match_resolved_binding(tmp_path, same):
    data, env, selected = payload(tmp_path), {}, binding()
    data.update(modelProvider=selected.provider_id, model=selected.model if same else "different")
    if same:
        bind_launch(data, env, binding=selected, agent_home=tmp_path / "agent", mode="rpc")
        assert data["model"] == selected.model
    else:
        before = data.copy()
        with pytest.raises(PiModelBindingError, match="runtime-option"):
            bind_launch(data, env, binding=selected, agent_home=tmp_path / "agent", mode="rpc")
        assert data == before and env == {}
