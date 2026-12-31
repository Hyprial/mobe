"""Exact allowances for historical calls and current dynamic factories.

TRANSITIONS keys use the source path and qualified owner. Each signature pins
exact statement and diagnostic pairs. The shared forwarding factory has no
same-file caller, so FACTORY_TRANSITIONS pins its return and requires the
original name parameter at that site. Its imported callers are checked at their declaration sites, including wrappers.
"""

from .rules import API, CLI, CODEX, CORE

TRANSITIONS = {
    ('contract/e2e/_upgrade_continuity/attached.py', 'register'): ('7aee400e26c8f9943e7d4bc5', (
        ('e983190281e4f7099337e78a', 'legacy agent attach argv'),
    )),
    ('contract/e2e/_upgrade_continuity/channel_probe.py', 'channel_spawn'): ('41600745763594df424a2507', (
        ('118d530cce1a8a245db29411', 'legacy Claude machine argv'),
    )),
    ('contract/e2e/_upgrade_continuity/scenario.py', 'main'): ('9dcee1b828c5a6f1d0dfbc1c', (
        ('2e07c80ee53c3f5b18a6d13f', 'retired RPC session.register'),
        ('a7f16c9bbff565306a2f1f74', 'retired RPC session.register'),
        ('78682fc9b8f37cb8a5f66b3d', 'retired RPC session.heartbeat'),
    )),
    ('contract/e2e/product/participants.py', 'start_worker'): ('385652c62c8b9583ea408a2a', (
        ('3ad1d56f7541e20ee2a8e947', 'legacy agent start flag --headless'),
    )),
    ('contract/e2e/product/suite_3179.py', 'start_profile'): ('87c731a1973755e22327391f', (
        ('2f30fac677c5adc64bd7ebd9', 'legacy agent.model.configure parameter mode'),
        ('995f1f6b06391409f16641b7', 'legacy agent start flag --headless'),
    )),
    ('contract/e2e/run-group-members.py', 'start_agent'): ('aa769908b3829fed8386a776', (
        ('fdc9718d37d4e6d0264c9d90', 'legacy agent start flag --headless'),
    )),
    (CLI + 'runtime/machine_argv.py', '<module>'): (None, (
        ('af0f40849a32eaa2340eaff7', 'legacy Claude machine selector claude-channel'),
        ('af0f40849a32eaa2340eaff7', 'legacy Claude machine selector claude-channel-recover'),
    )),
    (CORE + 'app/application/actors/agent_start/orchestrator.py', '_start_claimed_member'): ('417328a209cd66add4c47d2f', (
        ('5f5607b5e47747f336627a72', 'retired RPC lifecycle.start'),
    )),
    (CORE + 'app/application/actors/routines.py', '_RoutinesMixin._ensure_routine_coordinator_from_specs'): ('5e0b1dbd418d97c9d92fab37', (
        ('b8f35cc127f59cd8376b05a7', 'retired RPC lifecycle.start'),
    )),
    (CORE + 'app/composition/cells/own_member/effects.py', 'OwnMemberEffects._own_start'): ('55a2d035e8267dacc2972c84', (
        ('312e11cf022303559a8c5663', 'retired RPC lifecycle.start'),
    )),
    (CODEX + '__init__.py', '<module>'): (None, (
        ('dc2bdfc3c75f2c033f7ad3c2', 'legacy Codex import/export CodexInteractiveAppServer'),
    )),
    (CODEX + '__init__.py', '__getattr__'): ('55cc417c5cca25d0d2dd9b03', (
        ('9d24ae1d44fbe9fee3c34a2f', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.app_server'),
        ('9d24ae1d44fbe9fee3c34a2f', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process'),
    )),
    (CODEX + 'app_server.py', '<module>'): (None, (
        ('50a87b3ba203b54b0de57c52', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.transport.CodexRpcConnection'),
        ('50a87b3ba203b54b0de57c52', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.transport.open_app_server_connection'),
        ('ebf5fdb7dcbc49f18e2606b8', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process.PROCESS_GROUP_KILL_SECONDS'),
        ('ebf5fdb7dcbc49f18e2606b8', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process.PROCESS_GROUP_TERM_SECONDS'),
        ('ebf5fdb7dcbc49f18e2606b8', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process.REQUEST_TIMEOUT_SECONDS_DEFAULT'),
        ('ebf5fdb7dcbc49f18e2606b8', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process.CodexAppServerRpcError'),
        ('ebf5fdb7dcbc49f18e2606b8', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process._managed_process_group'),
    )),
    (CODEX + 'transport/__init__.py', '<module>'): (None, (
        ('2bfb955247a3cb53a680d37b', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.transport.connection.CodexRpcConnection'),
        ('2bfb955247a3cb53a680d37b', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.transport.connection.open_app_server_connection'),
    )),
    (CODEX + 'transport/connection.py', '<module>'): (None, (
        ('a9930bfd8de55895c9445ce0', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process._notification_turn_id'),
        ('a9930bfd8de55895c9445ce0', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.process.encode_app_server_message'),
    )),
    (API + 'mcp/channel/adapter.py', 'ClaudeChannelAdapter._ensure_started'): ('d9ddf2078d396adc4c3d9169', (
        ('b7544fe0865cda49c3f5ae17', 'retired RPC agent.member.turn.started'),
    )),
    (API + 'mcp/channel/adapter.py', 'ClaudeChannelAdapter._request'): ('ab6233764d88db98744f1d0d', (
        ('a1c0ac84ab40280400266237', 'retired RPC agent.member.carrier.hello'),
    )),
    (API + 'mcp/entry.py', '_build_parser'): ('746fdcb73a74c82a7a5c105c', (
        ('a2f1ff0c6b06f01ce16c45e8', 'legacy Claude parser claude-channel'),
        ('d61d08d6318f6eaf6a686695', 'legacy Claude parser claude-channel-recover'),
    )),
    (CORE + 'runtime/harness/__init__.py', '<module>'): (None, (
        ('7d3281104a2733fb8fbd3752', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.app_server.CodexInteractiveAppServer'),
        ('9822974d33eb8c9510bd63c0', 'legacy Codex import/export CodexInteractiveAppServer'),
        ('9822974d33eb8c9510bd63c0', 'legacy Codex import/export mobe.core.edge.adapters.harness.codex.app_server'),
        ('aa485628cc367a25718429f8', 'legacy Codex import/export CodexInteractiveAppServer'),
    )),
}


FACTORY_TRANSITIONS = frozenset({
    (API + 'request_catalog/daemon/declared.py', 'declared_spec', 'a9a56d57666473e1bfbcfb9d',
     '87761eacd4189afb14f7d029', 'unresolved MethodSpec target', 'declared_spec',
     '87761eacd4189afb14f7d029', '46ec0158e958b6e76ce56b07'),
})
