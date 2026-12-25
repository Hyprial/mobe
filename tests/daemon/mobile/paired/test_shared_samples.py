"""The samples both sides read: the digests of every method, and an older phone's exact answers."""

from __future__ import annotations

import importlib.util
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
    saved = samples.saved(name)
    assert saved, f"{name} was never issued; see the README of the samples"
    issued = samples.render(name, samples.ISSUERS[name]())
    assert issued.keys() == saved.keys()
    for file, text in issued.items():
        assert text.splitlines() == saved[file].splitlines(), file


@pytest.mark.parametrize("name", ["paired", "legacy"])
def test_each_file_is_small_enough_for_github_to_show_its_difference(name: str) -> None:
    sizes = {file: len(text.encode()) for file, text in samples.saved(name).items()}
    assert {file: size for file, size in sizes.items() if size > samples.PART_BYTES} == {}, "add a name to PARTS"


@pytest.mark.parametrize("name", ["paired", "legacy"])
def test_the_files_hold_the_whole_sample(name: str) -> None:
    sample = samples.load(name)
    assert samples.render(name, sample) == samples.saved(name)


def test_the_digests_follow_from_the_sample_alone() -> None:
    sample = samples.load("paired")
    assert sample["catalogDigest"] == compute_catalog_digest(sample["methods"])
    for entry in sample["methods"]:
        assert entry["revision"] == compute_method_revision(
            entry["name"], entry["mutates"], entry["paramsSchema"], entry["resultSchema"],
            mode=entry.get("mode", "unary"),
            confirmation={field: entry[field] for field in CONFIRMATION_FIELDS if field in entry},
        ), entry["name"]
