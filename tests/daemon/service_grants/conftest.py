"""The service-grant harness serves the OIDC account pinned in its fixture homes.

The harness pins an owner/login in every member home (``binding.pin_account``)
and constructs ``DaemonApplication`` without an explicit owner, so the serving
identity must come from those homes.  The suite-wide autouse fixture exports
``MOBE_OWNER``/``MOBE_USER_ID`` for tests that build no home of their own;
those overrides outrank the pinned settings and would make the daemon serve
``mobe-unit-owner`` instead.  This fixture removes them for the whole
service-grant subtree, not only ``enforcement/wiring``, because the gateway-kind
and renewal tests mount the same harness through an imported fixture.
"""

import pytest


@pytest.fixture(autouse=True)
def use_grantor_home_identity(monkeypatch, _isolated_mobe_home):
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.delenv("MOBE_USER_ID", raising=False)
