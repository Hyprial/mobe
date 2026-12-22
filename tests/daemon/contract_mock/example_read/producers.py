"""Replay real OrgFS read producers in a fresh, isolated local runtime.

Only nondeterministic identifiers, versions and clock values are normalized for
comparison.  Package S (2026-11-25): an OrgFS ``version`` is an opaque digest
over rows that carry random ids, so each distinct version is bound to the next
``orgfs-version-N`` placeholder in the order it is first seen (the written
node's version first), with the same mechanism as ids and timestamps.
Org-context admission is outside this read-example test; the bridge is given an
already admitted local caller. The facade, runtime reads and wire serializer run.
Multi-org preview (2026-12-09): ``orgfs.members`` ``sub-org-members`` is
observed in a runtime authored by alice, who creates the sub-org space and
invites bob; its space id and both member times are bound like the others.
"""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from collections.abc import Mapping
from contextlib import closing, contextmanager
from pathlib import Path
import re
from uuid import UUID

from mobe.core.app.application.messaging.orgfs_bridge import _OrgFsBridgeMixin
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.api.request_catalog.org.orgfs.read_specs import BATCH3_ORGFS_BINDINGS

SPACE = "b363d762-a06e-496d-94d0-e4695b66e206"
NODE = "89fd8adf4f8f43f48f475bef6914c61f"
DOC = "doc-b6fa1d65-6c38-4232-a3ab-15cdc45f8949"
AT = "2026-11-03T09:00:00Z"
SUB_SPACE = "6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b"
SUB_AT = "2026-11-03T09:05:00Z"
SUB_JOINED_AT = "2026-11-03T09:06:00Z"
SUB_ORG_CASE = ("orgfs.members", "sub-org-members")
MOBE_DEV_SPACE = '12345678-1234-4234-8234-123456789abc'
MOBE_DEV_AT = "2026-11-03T09:04:00Z"
SPACES_CASE = ("orgfs.spaces", "producer-success")
MOBE_DEV_MEMBERS_CASE = ("orgfs.members", "mobe-dev-members")
VERSIONS = tuple(f"orgfs-version-{index}" for index in range(1, 9))
HANDLERS = {spec.name: handler for spec, handler in BATCH3_ORGFS_BINDINGS}


def plain(value):
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    return value


class ReadApp(_OrgFsBridgeMixin):
    def __init__(self, runtime, caller):
        self.runtime = runtime
        self.caller = caller

    def _require_orgfs_runtime(self):
        return self.runtime


class Observation:
    def __init__(self, runtime, caller):
        self.runtime = runtime
        self.app = ReadApp(runtime, caller)
        self.replacements = {}

    def bind(self, actual, fixed):
        if fixed in (SPACE, SUB_SPACE, MOBE_DEV_SPACE):
            assert str(UUID(actual)) == actual
        elif fixed == NODE:
            assert re.fullmatch(r"[0-9a-f]{32}", actual)
        elif fixed == DOC:
            assert actual.startswith("doc-")
            assert str(UUID(actual[4:])) == actual[4:]
        elif fixed in (AT, SUB_AT, SUB_JOINED_AT, MOBE_DEV_AT):
            assert actual.endswith("Z")
        elif fixed in VERSIONS:
            assert isinstance(actual, str) and actual
        else:
            raise AssertionError("normalization is limited to opaque IDs, versions and timestamps")
        self.replacements[actual] = fixed

    def transform(self, value, *, inverse=False):
        mapping = self.replacements
        if inverse:
            mapping = {fixed: actual for actual, fixed in mapping.items()}
        if isinstance(value, str):
            for old, new in sorted(mapping.items(), key=lambda item: -len(item[0])):
                value = value.replace(old, new)
            return value
        if isinstance(value, Mapping):
            return {key: self.transform(item, inverse=inverse) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [self.transform(item, inverse=inverse) for item in value]
        return value

    def bind_version(self, actual):
        if actual in self.replacements:
            return
        bound = sum(1 for fixed in self.replacements.values() if fixed in VERSIONS)
        self.bind(actual, VERSIONS[bound])

    def bind_versions(self, value):
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key == "version" and isinstance(item, str):
                    self.bind_version(item)
                else:
                    self.bind_versions(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                self.bind_versions(item)

    def call(self, method, params):
        result = HANDLERS[method](self.app, self.transform(params, inverse=True))
        self.bind_versions(result)
        return self.transform(result)


@contextmanager
def observation(path: Path, method: str, case_name: str):
    case = (method, case_name)
    generic_space = None
    if case == SPACES_CASE:
        with closing(OrgFsRuntime(path, node_id="node-example", author="user:example", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))) as seed:
            generic_space = seed.facade.create_space("example-space")
    author = "user:alice" if case in (SUB_ORG_CASE, SPACES_CASE, MOBE_DEV_MEMBERS_CASE) else "user:example"
    runtime = OrgFsRuntime(path, node_id="node-example", author=author, actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    result = Observation(runtime, author)
    try:
        if case in (SPACES_CASE, MOBE_DEV_MEMBERS_CASE):
            if generic_space is not None:
                result.bind(generic_space.space_id, SPACE)
                result.bind(generic_space.created_at, AT)
            space = runtime.facade.create_space(f"group-{MOBE_DEV_SPACE}", space_id=MOBE_DEV_SPACE)
            result.bind(space.space_id, MOBE_DEV_SPACE)
            result.bind(space.created_at, MOBE_DEV_AT)
            yield result
            return
        if case == SUB_ORG_CASE:
            space = runtime.facade.create_space("group-mobe-design")
            result.bind(space.space_id, SUB_SPACE)
            result.bind(space.created_at, SUB_AT)
            member = runtime.facade.invite(space.space_id, "user:bob", "rw")
            result.bind(member.added_at, SUB_JOINED_AT)
            yield result
            return
        if method == "orgfs.spaces" and case_name == "producer-empty":
            yield result
            return
        space = runtime.facade.create_space("example-space")
        result.bind(space.space_id, SPACE)
        result.bind(space.created_at, AT)
        if method == "orgfs.ls" and case_name == "producer-empty":
            yield result
            return
        text = "" if case_name == "producer-empty" and method == "orgfs.read" else "hello world!"
        node = runtime.facade.write_text(space.space_id, "readme.txt", text)
        result.bind(node.node_id, NODE)
        result.bind(node.doc_id, DOC)
        result.bind_version(node.version)
        if method == "orgfs.trash" and case_name == "producer-success":
            runtime.facade.remove(space.space_id, "readme.txt")
        yield result
    finally:
        runtime.close()
