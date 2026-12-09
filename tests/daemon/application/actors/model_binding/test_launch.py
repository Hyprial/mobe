"""A pinned binding survives the actor projections and never falls back to ambient auth.

Provider retirement (2026-12-09, coordinator ruling): a v1 connection or native
binding counts as no logical binding, so start refuses it before launch
(``test_admission``).  The tests that drove a v1 connection binding through the
launch seam and a real Pi request were deleted with ``test_connection``.  The
ambient-fallback guard does not depend on the binding's kind, so it now uses a
plain pinned spec instead of the v1 fixture.
"""

import pytest

from mobe.kernel import HarnessLaunchSpec
from mobe.core.app.composition.views import harness_launch_projection
from mobe.core.runtime.harness.actor.contracts import _launch_projection, _launch_spec

_REF = {"bindingRef": "binding-1", "bindingRevision": 3}


def test_bound_launch_without_composition_cannot_use_ambient_fallback(monkeypatch):
    from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
    from mobe.core.edge.adapters.harness.pi.bindings.errors import PiModelBindingError

    processes = []
    monkeypatch.setattr(
        "mobe.core.runtime.harness.runtime.launcher.PiRpcProcess",
        lambda *args, **kwargs: processes.append(kwargs),
    )
    spec = HarnessLaunchSpec("pi", "worker", True, model_binding=dict(_REF))
    with pytest.raises(PiModelBindingError) as error:
        HarnessLauncher()._make_pi_process(spec)
    assert error.value.code == "MODEL_AUTH_UNAVAILABLE"
    assert processes == []


def test_binding_survives_each_actor_projection_and_payload():
    ref = dict(_REF)
    spec = HarnessLaunchSpec("pi", "worker", True, model_binding=ref)
    for projection in (harness_launch_projection(spec), _launch_projection(spec)):
        restored = _launch_spec(projection)
        assert restored.model_binding == ref
        assert projection.to_payload()["modelBinding"] == ref
        payload = projection.to_payload()
        payload["modelBinding"]["bindingRevision"] = 9
        assert projection.to_payload()["modelBinding"] == ref
