"""A synthetic Codex login for in-process starts.

A Codex start is refused without a native credential in the Agent's own home.
The home is made by the start itself, so a test cannot write the file before
it. The ``codex_login`` fixture writes a synthetic ``auth.json`` into that home
just before the product's own preflight reads it, and then runs the unchanged
preflight on the file. Tests of the refusal itself do not request it.
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def codex_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Codex member started in this test has logged in."""

    from mobe.core.edge.adapters.harness.codex import interface
    from mobe.core.runtime.ports import native_secrets_root
    from mobe.kernel import secure_private_directory, write_private_file_atomic

    preflight = interface.preflight_member_credential

    def logged_in(spec, agent, receipt):
        if receipt is not None:
            root = native_secrets_root(Path(receipt.path), "codex")
            secure_private_directory(root, create=True)
            credential = root / "auth.json"
            if not credential.exists():
                write_private_file_atomic(credential, b'{"OPENAI_API_KEY": "synthetic"}\n')
        return preflight(spec, agent, receipt)

    monkeypatch.setattr(interface, "preflight_member_credential", logged_in)
