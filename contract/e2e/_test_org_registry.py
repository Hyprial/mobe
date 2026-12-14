"""Opt-in registry wiring for disposable E2E daemon processes."""

from __future__ import annotations

import os
from pathlib import Path


def install_registry_fixture(
    env: dict[str, str], root: Path, *, synthetic_issuer: str | None = None,
) -> None:
    """Scope startup wiring to one scenario's daemon, home and state directory."""
    root = root.resolve()
    for key, name in (("MOBE_HOME", "home"), ("HARNESS_STATE_DIR", "state")):
        path = root / name
        if path.resolve() != path or Path(env[key]).resolve() != path:
            raise ValueError("registry fixture requires disposable home and state directories")
    if synthetic_issuer is None and env.get("MOBE_NETWORK_ISOLATED") != "1":
        raise ValueError("registry fixture requires network isolation or a synthetic issuer")
    hook = root / "org-registry-fixture"
    hook.mkdir(mode=0o700, parents=True)
    startup = hook / "sitecustomize.py"
    startup.write_text(
        "from _test_org_registry import activate_daemon_fixture\n"
        f"activate_daemon_fixture(__file__, synthetic_issuer={synthetic_issuer!r})\n",
        encoding="utf-8",
    )
    startup.chmod(0o600)
    scenario_source = Path(__file__).resolve().parent
    repository = scenario_source.parents[1]
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(hook), env.get("PYTHONPATH"), str(scenario_source), str(repository)) if part
    )


def activate_daemon_fixture(startup: str, *, synthetic_issuer: str | None) -> None:
    """Keep the test port out of CLI clients, providers and unrelated daemons."""
    import sys

    if sys.argv[1:3] != ["daemon", "run"]:
        return
    root = Path(startup).resolve().parents[1]
    if (Path(os.environ.get("MOBE_HOME", "")).resolve() != root / "home"
            or Path(os.environ.get("HARNESS_STATE_DIR", "")).resolve() != root / "state"):
        return
    try:
        if synthetic_issuer is None:
            from tests.support.org_registry_claim import registry_claim_fixture

            if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
                raise ValueError("registry fixture lost network isolation")
            registry_claim_fixture().start()
        else:
            from tests.support.org_registry_claim.synthetic import install_synthetic_registry

            install_synthetic_registry(root / "home", root.parent, synthetic_issuer)
    except Exception as error:
        raise SystemExit("could not activate the offline organization registry fixture") from error
