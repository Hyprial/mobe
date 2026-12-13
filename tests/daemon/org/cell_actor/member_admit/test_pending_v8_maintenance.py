"""Exercise the future maintenance hook without directly invoking reconciliation."""

from unittest.mock import Mock

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin

from .test_decisions import authority as authority
from .test_member_admit_callback import _active_modes


@pytest.mark.xfail(strict=False, raises=AssertionError, reason="pending: v8 org maintenance admission")
def test_maintenance_applies_committed_invitation_to_directory_and_acl(authority):
    app, fs, root, acl, _ = authority
    app._retry_degraded_redemption_throttled = Mock()
    app._publish_org_directory_if_address_changed = Mock()
    app._process_org_leave_requests_throttled = Mock()
    _ForwardingOpsMixin._run_org_maintenance(app)
    assert _active_modes(fs, root).get("user:bob") == "rw"
    assert _active_modes(fs, acl).get("user:bob") == "ro"
