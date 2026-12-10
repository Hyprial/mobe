"""Scenario 1: Owner service -> managed-worker launch composition [security]."""
from __future__ import annotations

from .flows import owner_key_flow


def test_owner_key_login_allow_launch_revoke_logout_end_to_end(world, launch_clock):
    outcome = owner_key_flow(world)
    assert outcome["key"]["keyId"].startswith("pk.")
