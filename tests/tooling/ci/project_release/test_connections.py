"""The connection checks need independent evidence from the desktop."""

import pytest

from scripts.ci.project_release import catalog


@pytest.mark.parametrize(
    ("code", "scope", "additional"),
    [
        ("F31.01", "full", ("offline", "login-expired", "version-conflict")),
        ("F31.03", "partial", ("unknown",)),
    ],
)
def test_connection_checks_registered(code, scope, additional):
    case = next(row for row in catalog.load("3175") if row.code == code)
    assert case.scope == scope
    assert catalog.registered(case.test)
    assert case.checks == (*catalog.DEFAULT_CHECKS, *additional)
    assert case.test.startswith("gui/tests/acceptance/product/")
    assert case.test.endswith(".mjs")
