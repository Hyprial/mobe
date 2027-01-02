"""A completed revoke or sidecar replacement must supersede an older in-flight grant."""

from typing import Any

from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.domain.cells.service_grants.enforcement import enforcer as enforcement

from .._support import BOB_NODE, CAROL_NODE, ORG, PORT
from ..test_enforcement_e2e import BOB_KEY, CAROL_KEY, OTHER_PORT, _Derivation
from ..test_enforcement_e2e import harness as harness
from ..test_enforcement_e2e import make_rig as make_rig


def test_revoke_during_a_push_is_applied_even_if_the_previous_receipt_matches(make_rig: Any) -> None:
    rig = make_rig()
    enforcer = rig.build()
    rig.grant(CAROL_NODE.slug)
    enforcer.apply_now()
    assert rig.connect(CAROL_NODE)["admitted"]
    grant_id = rig.grant(BOB_NODE.slug)["grantId"]
    pushing = _Derivation(rig, step="push")
    pushing.start(enforcer)
    try:
        rig.harness.grants().revoke(org=ORG, grant_id=grant_id)
        enforcer.apply_now()
    finally:
        pushing.finish()
    assert rig.exposes(port=PORT)[-1]["keys"] == [CAROL_KEY]
    assert not rig.connect(BOB_NODE)["admitted"]
    assert rig.connect(CAROL_NODE)["admitted"]


def test_old_derivation_cannot_send_its_admission_to_a_replacement_sidecar(make_rig: Any) -> None:
    rig = make_rig()
    enforcer = rig.build()
    rig.grant(BOB_NODE.slug)
    pushing = _Derivation(rig, step="push")
    pushing.start(enforcer)
    try:
        rig.supervisor.restart(reason="test")
        replayed = len(rig.exposes(port=PORT))
    finally:
        pushing.finish()
    assert len(rig.exposes(port=PORT)) == replayed
    assert not rig.connect(BOB_NODE)["admitted"]
    enforcer.tick()
    assert rig.connect(BOB_NODE)["admitted"]


def test_retry_reads_new_revocations_before_reapplying_a_restriction(make_rig: Any) -> None:
    rig = make_rig()
    enforcer = rig.build()
    bob = rig.grant(BOB_NODE.slug)["grantId"]
    carol = rig.grant(CAROL_NODE.slug)["grantId"]
    enforcer.apply_now()
    assert rig.connect(CAROL_NODE)["admitted"]
    assert rig.connect(BOB_NODE)["admitted"]
    expose = rig.supervisor.expose

    def reject_once(*args: Any, **kwargs: Any) -> None:
        rig.supervisor.expose = expose
        rig.harness.grants().revoke(org=ORG, grant_id=carol)
        raise ForwardingSidecarError("rejected", code="INTERNAL")

    rig.supervisor.expose = reject_once
    rig.harness.grants().revoke(org=ORG, grant_id=bob)
    enforcer.apply_now()
    assert not rig.connect(BOB_NODE)["admitted"]
    assert not rig.connect(CAROL_NODE)["admitted"]
    assert rig.exposes(port=PORT)[-1]["keys"] == []


def test_failed_empty_gate_withdraws_only_that_listener_until_current_rules_arrive(make_rig: Any) -> None:
    rig = make_rig()
    rig.add_exposure(OTHER_PORT)
    enforcer = rig.build(interval_seconds=300)
    bob = rig.grant(BOB_NODE.slug)["grantId"]
    rig.grant(CAROL_NODE.slug, port=OTHER_PORT)
    enforcer.apply_now()
    assert rig.connect(BOB_NODE)["admitted"]
    assert rig.connect(CAROL_NODE, port=OTHER_PORT)["admitted"]
    expose = rig.supervisor.expose

    def reject(*args: Any, **kwargs: Any) -> None:
        raise ForwardingSidecarError("rejected", code="INTERNAL")

    rig.supervisor.expose = reject
    rig.harness.grants().revoke(org=ORG, grant_id=bob)
    enforcer.apply_now()
    assert rig.connect(BOB_NODE)["reason"] == "not-exposed"
    assert rig.connect(CAROL_NODE, port=OTHER_PORT)["admitted"]
    assert enforcer.last_set(PORT) is None
    rig.supervisor.expose = expose
    rig.grant(CAROL_NODE.slug)
    enforcer.tick()
    assert rig.connect(CAROL_NODE)["admitted"]
    assert not rig.connect(BOB_NODE)["admitted"]


def test_overflow_preserves_only_existing_keys_with_the_earlier_deadline(make_rig: Any, monkeypatch: Any) -> None:
    rig = make_rig()
    enforcer = rig.build()
    now = rig.harness.clock[0]
    rig.grant(BOB_NODE.slug, expires_at_ms=now + 80)
    enforcer.apply_now()
    monkeypatch.setattr(enforcement, "MAX_KEYS", 1)
    rig.grant(CAROL_NODE.slug)
    rig.grant(BOB_NODE.slug, expires_at_ms=now + 100)
    enforcer.apply_now()
    assert rig.exposes(port=PORT)[-1]["keys"] == [BOB_KEY]
    assert rig.exposes(port=PORT)[-1]["keyExpiresAtMs"] == [now + 80]
    rig.grant(BOB_NODE.slug, expires_at_ms=now + 50)
    enforcer.apply_now()
    assert rig.exposes(port=PORT)[-1]["keys"] == [BOB_KEY]
    assert rig.exposes(port=PORT)[-1]["keyExpiresAtMs"] == [now + 50]
    assert not rig.connect(CAROL_NODE)["admitted"]
