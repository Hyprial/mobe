"""The samples both sides read: the digests of every method, and an older phone's exact answers."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from mobe.core.edge.api.request_catalog.mobile.wire import (
    CONFIRMATION_FIELDS, compute_catalog_digest, compute_method_revision,
)

SCRIPT = Path(__file__).resolve().parents[4] / "contract/fixtures/mobile-catalog/reissue.py"
_SPEC = importlib.util.spec_from_file_location("mobile_catalog_samples", SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
samples = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(samples)


@pytest.mark.parametrize("name", ["paired", "legacy"])
def test_the_daemon_still_gives_the_sample(name: str) -> None:
    path = samples.FILES[name]
    assert path.is_file(), f"{path.name} was never issued; see the README beside it"
    assert samples.render(samples.ISSUERS[name]()).splitlines() == path.read_text(encoding="utf-8").splitlines()


def test_the_digests_follow_from_the_sample_alone() -> None:
    sample = json.loads(samples.FILES["paired"].read_text(encoding="utf-8"))
    assert sample["catalogDigest"] == compute_catalog_digest(sample["methods"])
    for entry in sample["methods"]:
        assert entry["revision"] == compute_method_revision(
            entry["name"], entry["mutates"], entry["paramsSchema"], entry["resultSchema"],
            mode=entry.get("mode", "unary"),
            confirmation={field: entry[field] for field in CONFIRMATION_FIELDS if field in entry},
        ), entry["name"]
