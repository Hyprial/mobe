"""Two serving daemons while teleport is rebuilt: both sides refuse, nothing moves."""

from uuid import uuid4

import pytest

from mobe.core.edge.adapters.transport.transport import ZenohConfig, ZenohTransport
from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.teleport.protocol import PrepareRequest
from mobe.core.engine.teleport.source.link import TeleportLink

from .conftest import (
    SOURCE_NODE,
    TARGET_NODE,
    agent_home,
    agent_rows,
    ok,
    teleport,
)


@pytest.mark.parametrize("dry_run", [True, False])
def test_teleport_run_is_refused_and_the_agent_stays(pair, dry_run):
    name = f"tp-stays-{int(dry_run)}"
    ok(pair.source, "agent.create", {"name": name})
    before = agent_rows(pair.source)[name]
    refused = teleport(pair.source, name, TARGET_NODE, dry_run=dry_run)
    assert refused["error"]["code"] == "TELEPORT_RUNTIME_UNSUPPORTED", refused
    assert agent_rows(pair.source)[name] == before
    assert agent_home(pair.source, name).is_dir()
    assert name not in agent_rows(pair.target)
    assert pair.stub_calls() == []


def test_an_older_source_is_refused_at_prepare_over_zenoh(pair):
    owner = pair.source.env["MOBE_OWNER"]
    transport = ZenohTransport(
        ZenohConfig(connect=(pair.source.env["MOBE_ZENOH_LISTEN"],))
    )
    try:
        request = PrepareRequest(
            uuid4().hex,
            "fixture",
            SOURCE_NODE,
            owner,
            "tp-older",
            f"agent:{owner}:fixture:tp-older",
            "claude",
            (),
        )
        with pytest.raises(TeleportError) as refused:
            TeleportLink(transport).prepare(SOURCE_NODE, request)
        assert refused.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    finally:
        transport.close()
