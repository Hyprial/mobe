"""Only the model ID travels; the new device makes its own binding and the launch rows point to it (#2719)."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.runtime.agent.desired_state.bindings.models import Configuration, Coordination
from mobe.core.runtime.agent.interface import Coordinator, DesiredStateStore, LogicalConfiguration, ModelMovePart, intent_digest
from mobe.core.runtime.ports import ModelProviderError
from mobe.core.runtime.ports.interface import MoveError, MovingCell, entries, made_entry
from mobe.kernel import HarnessLaunchSpec

OLD, NEW = "agent:owner:old:worker", "agent:owner:new:worker"
MODEL = "group/work"


class FixedCell:
    cell_id, revision = "cell", 1

    def __init__(self, harness):
        self.intent = {"kind": harness, "model": MODEL}

    def read(self):
        return self, self.intent


def bind(store, member, harness="pi", mode="headless", agent="a.worker"):
    return Coordinator(store, agent, member, store=store.model_binding_store, cell=FixedCell(harness), authorize=None,
                       configuration_type=LogicalConfiguration).adopt_committed_selection(
        agent, member, MODEL, harness=harness, mode=mode, operation_id="source", expected_binding=0, expected_cell=1)


@pytest.fixture
def devices(tmp_path):
    root = tmp_path.resolve()
    homes = root / "old/worker", root / "new/worker"
    for home in homes:
        home.mkdir(parents=True, mode=0o700)
    stores = tuple(DesiredStateStore(home.parent / "desired.json") for home in homes)
    rows = (
        HarnessLaunchSpec("pi", "worker", True, cwd=str(homes[0] / "workspace"), session_ref="talk", model=MODEL,
                          model_binding=bind(stores[0], OLD), command=("/old/bin/pi",), effort="high",
                          args=("--add-dir", str(homes[0] / "extra"), f"--log={homes[0]}/log", "--name=x")),
        HarnessLaunchSpec("claude", "worker", False, member="helper", session_ref="two", model=MODEL,
                          model_binding=bind(stores[0], "helper", "claude", "interactive")),
        HarnessLaunchSpec("codex", "worker", True, member="unbound", session_ref="three", status="failed"),
    )
    old = MovingCell(homes[0], rows, agent_id="a.worker", cell_id="cell")
    new = MovingCell(homes[1], (), moved=((str(homes[0]), str(homes[1])),), addresses=((OLD, NEW),),
                     agent_id="a.worker", cell_id="cell", arriving=True)
    return SimpleNamespace(old=old, new=new, stores=stores, source=part(stores[0]), target=part(stores[1]))


def part(store, models=(MODEL,)):
    def listed():
        if models is None:
            raise ModelProviderError("gateway_offline")
        return models
    return ModelMovePart(store, listed)


def landed_rows(cell):
    name, = (item.name for item in part(None).owns(cell))
    return {row["row"].get("member", "worker"): HarnessLaunchSpec.from_json(row["row"], "row")
            for row in json.loads((cell.home / name).read_text())["rows"]}


def test_the_new_device_makes_its_own_bindings_and_the_rows_point_to_them(devices):
    before = devices.stores[0].load().to_json()
    devices.target.land(devices.new, devices.source.export(devices.old))
    rows, store = landed_rows(devices.new), devices.stores[1]
    for member, row, harness, mode in ((NEW, "worker", "pi", "headless"), ("helper", "helper", "claude", "interactive")):
        binding = store.model_binding_store.status("a.worker", member).binding
        assert binding.configuration == LogicalConfiguration(MODEL, harness, mode, intent_digest(member, harness, MODEL))
        assert rows[row].model_binding == {"bindingRef": binding.binding_ref, "bindingRevision": 1}
        assert rows[row].model_binding != next(
            item for item in devices.old.members if item.member == row).model_binding
    assert store.model_binding_store.status("a.worker", OLD).binding is None
    assert rows["unbound"].model_binding is None
    assert {row.session_ref for row in rows.values()} == {"talk", "two", "three"}
    assert devices.stores[0].load().to_json() == before


def test_the_rows_are_corrected_and_stopped(devices):
    devices.target.land(devices.new, devices.source.export(devices.old))
    row, home = landed_rows(devices.new)["worker"], devices.new.home
    assert (row.cwd, row.command, row.effort, row.model) == (str(home / "workspace"), (), "high", MODEL)
    assert row.args == ("--add-dir", str(home / "extra"), f"--log={home}/log", "--name=x")
    assert {item.status for item in landed_rows(devices.new).values()} == {"stopped"}


def test_a_member_listed_by_address_gets_the_new_address(devices):
    row = replace(devices.old.members[0], member=OLD)
    devices.target.land(devices.new, devices.source.export(replace(devices.old, members=(row,))))
    assert set(landed_rows(devices.new)) == {NEW}


def test_landing_registers_no_launch(devices):
    devices.target.land(devices.new, devices.source.export(devices.old))
    state = devices.stores[1].load()
    assert state.harnesses == () and state.lifecycle_resources == ()


def test_no_binding_of_the_old_device_is_sent(devices):
    sent = b"".join(block for item in devices.source.export(devices.old) for block in item.blocks()).decode()
    assert MODEL in sent and "mb." not in sent and "/old/bin/pi" not in sent


def test_a_model_chosen_after_the_last_start_is_carried(devices):
    bind(devices.stores[0], "new-member", "codex")
    devices.target.land(devices.new, devices.source.export(devices.old))
    assert devices.stores[1].model_binding_store.status("a.worker", "new-member").binding.configuration.model == MODEL


@pytest.mark.parametrize(("models", "word"), [((), "does not have"), (None, "cannot be checked")])
def test_a_missing_model_is_a_notice(devices, models, word):
    problems = part(devices.stores[0], models).check(devices.old)
    assert len(problems) == 2 and all(word in item.message and MODEL in item.message and not item.blocks for item in problems)
    assert part(devices.stores[0]).check(devices.old) == ()


def test_an_unfinished_model_change_blocks(devices):
    devices.stores[0].model_binding_store.prepare(
        "a.worker", "helper", "next", 1, LogicalConfiguration("group/other", "claude", "interactive", "a" * 64).to_json(),
        coordination=Coordination("cell", 1, ()).to_json())
    assert [(item.blocks, "helper" in item.message) for item in devices.source.check(devices.old)] == [(True, True)]


def test_a_binding_of_an_older_version_and_a_lost_binding_block(devices, tmp_path):
    store = DesiredStateStore(tmp_path / "older/desired.json")
    item = store.model_binding_store.prepare(
        "a.worker", "helper", "first", 0, Configuration("connection", MODEL, "pi", "headless", "a" * 64, "ref", 1).to_json())
    store.model_binding_store.finalize("a.worker", "helper", "first", item.request_digest, 0)
    problems = part(store).check(replace(devices.old, members=(replace(devices.old.members[1], model_binding=None),)))
    assert [item.blocks for item in problems] == [True]
    problems = part(DesiredStateStore(tmp_path / "empty/desired.json")).check(replace(devices.old, members=devices.old.members[:1]))
    assert [item.blocks for item in problems] == [True]


def test_a_failed_landing_is_undone(devices):
    item, = devices.source.export(devices.old)
    body = json.loads(b"".join(item.blocks()))
    body["models"][-1]["harness"] = "agy"
    with pytest.raises(MoveError) as refused:
        devices.target.land(devices.new, [made_entry(item.path, json.dumps(body).encode())])
    assert "cannot be set up here" in str(refused.value) and "Error(" not in str(refused.value)
    devices.target.undo(devices.new)
    state = devices.stores[1].load()
    assert state.model_bindings == () and state.model_binding_operations == ()
    assert not list(entries(devices.new.home))
    devices.target.land(devices.new, [item])


def test_a_binding_that_is_there_already_is_left_alone(devices):
    kept = bind(devices.stores[1], "helper", "claude", "interactive")
    with pytest.raises(MoveError, match="already"):
        devices.target.land(devices.new, devices.source.export(devices.old))
    devices.target.undo(devices.new)
    assert devices.stores[1].model_binding_store.status("a.worker", "helper").binding.binding_ref == kept["bindingRef"]
    assert not list(entries(devices.new.home))


def test_only_its_own_file_is_accepted_and_only_on_the_new_device(devices):
    with pytest.raises(MoveError, match="workspace/file"):
        devices.target.land(devices.new, [made_entry("workspace/file", b"")])
    with pytest.raises(MoveError):
        devices.target.land(devices.new, [])
    assert not list(entries(devices.new.home))
    with pytest.raises(MoveError):
        devices.source.land(devices.old, devices.source.export(devices.old))
    with pytest.raises(MoveError):
        devices.source.undo(devices.old)


def test_rows_left_by_an_earlier_move_stay(devices):
    devices.target.land(devices.new, devices.source.export(devices.old))
    owned, = devices.target.owns(devices.new)
    assert (str(owned.fate), owned.secret) == ("stays", False)
