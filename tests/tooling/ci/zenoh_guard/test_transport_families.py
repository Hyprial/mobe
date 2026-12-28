"""Golden transport keys and per-family operation classification."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.ci import gen_transport_families as generator

ROOT = Path(generator.__file__).resolve().parents[2]


def test_families_and_golden_keys_are_byte_identical_to_the_builders() -> None:
    assert (ROOT / generator.CONTRACT_PATH).read_bytes() == generator.render_families(ROOT).encode()
    assert (ROOT / generator.GOLDEN_PATH).read_bytes() == generator.render_golden(ROOT).encode()
    document = json.loads(generator.render_families(ROOT))
    assert document["schema"] == 1
    assert len(document["families"]) == 28


def test_conversation_sync_only_admits_queries_for_one_device() -> None:
    document = json.loads((ROOT / generator.CONTRACT_PATH).read_bytes())
    key = generator.load_keyspace(ROOT).conversation_sync("device/a")
    assert key == "mobe/v1/conversation-sync/v1/~ZGV2aWNlL2E"
    for operation in generator.OPERATIONS:
        expected = ["conversation-sync"] if operation in {"query", "declare_query_handler"} else []
        assert generator.classify(document, key, operation) == expected
        assert generator.classify(document, f"{key}/extra", operation) == []


def test_golden_covers_every_keyspace_builder_and_unsafe_identities() -> None:
    rows = generator.golden_rows(ROOT)
    assert {row["builder"] for row in rows} == set(generator.keyspace_builder_names(ROOT))
    unsafe = [row for row in rows if any("unsafe/" in argument for argument in row["arguments"])]
    assert unsafe
    assert all("/~" in row["key"] for row in unsafe)
    assert all("unsafe/" not in row["key"] for row in unsafe)


@pytest.mark.parametrize(
    "case",
    generator.operation_cases(ROOT),
    ids=lambda case: f"{case.family}-{case.operation}-{case.builder}",
)
def test_each_allowed_family_operation_classifies_the_real_built_key(case) -> None:
    document = json.loads((ROOT / generator.CONTRACT_PATH).read_text(encoding="utf-8"))
    assert generator.classify(document, case.key, case.operation) == [case.family]


def test_both_announced_forms_of_a_mailbox_name_are_allowed_queries() -> None:
    document = json.loads((ROOT / generator.CONTRACT_PATH).read_text(encoding="utf-8"))
    keys = [
        row["key"] for row in generator.golden_rows(ROOT)
        if row["builder"] == "mailbox_liveliness_keys" and row["arguments"] == ["n safe"]
    ]
    assert sorted(keys) == ["mobe/v1/liveliness/mailbox/n safe", "mobe/v1/liveliness/mailbox/~biBzYWZl"]
    assert [generator.classify(document, key, "get_liveliness") for key in keys] == [["liveliness-mailbox"]] * 2


def test_unknown_family_is_rejected_for_every_operation() -> None:
    document = json.loads(generator.render_families(ROOT))
    for operation in generator.OPERATIONS:
        assert generator.classify(document, "mobe/v1/not-a-family/a.safe/m.safe", operation) == []


def test_pre_s1_check_compares_only_the_contract_and_prints_a_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    generator.write(tmp_path, source_root=ROOT)
    expected = generator.build_families(ROOT)
    monkeypatch.setattr(generator, "build_families", lambda root=ROOT: expected)
    assert generator.main(["--root", str(tmp_path), "--check"]) == 0
    captured = capsys.readouterr()
    assert "pre-S1" in captured.out
    assert "checked contract/transport-wire/families.json only" in captured.out
    assert captured.err == ""


def test_existing_crate_requires_byte_identical_rust_source(tmp_path: Path) -> None:
    generator.write(tmp_path, source_root=ROOT)
    (tmp_path / generator.CRATE_DIR).mkdir(parents=True)
    missing = generator.check(tmp_path, source_root=ROOT)
    assert missing["status"] == "FAIL"
    assert missing["violations"] == [{"kind": "missing-crate-source", "path": generator.CRATE_PATH}]
    generator.write(tmp_path, source_root=ROOT)
    assert generator.check(tmp_path, source_root=ROOT)["status"] == "PASS"
    (tmp_path / generator.CRATE_PATH).write_text("\n", encoding="utf-8")
    stale = generator.check(tmp_path, source_root=ROOT)
    assert stale["status"] == "FAIL"
    assert stale["violations"] == [{"kind": "stale-crate-source", "path": generator.CRATE_PATH}]


def test_changed_builder_makes_check_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / generator.CRATE_DIR).mkdir(parents=True)
    generator.write(tmp_path, source_root=ROOT)
    keys = generator.load_keyspace(ROOT)
    monkeypatch.setattr(keys, "inbox", lambda actor, message_id: f"mobe/v2/inbox/{actor}/{message_id}")
    monkeypatch.setattr(generator, "load_keyspace", lambda root: keys)
    report = generator.check(tmp_path, source_root=ROOT)
    assert report["status"] == "FAIL"
    assert [row["kind"] for row in report["violations"]] == ["stale-contract", "stale-crate-source"]


@pytest.mark.parametrize(
    "line",
    ['KEY = "mobe/v1/feed-read/device"', 'key = f"{keys.prefix}/dm/{device}"', 'key = keys.prefix + "/dm/" + device'],
)
def test_a_key_built_outside_keyspace_makes_check_fail(tmp_path: Path, line: str) -> None:
    generator.write(tmp_path, source_root=ROOT)
    module = tmp_path / generator.PRODUCT_ROOT / "caller.py"
    module.parent.mkdir(parents=True)
    module.write_text(f"import keys\n{line}\n", encoding="utf-8")
    report = generator.check(tmp_path, source_root=ROOT)
    assert report["violations"] == [{"kind": "hand-built-key", "path": "src/mobe/caller.py", "line": 2}]


def test_the_product_builds_no_key_outside_keyspace() -> None:
    assert generator.hand_built_keys(ROOT) == []
