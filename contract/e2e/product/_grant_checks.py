"""Exercise only the isolated E2E-033 mappings while the original GUI session stays open."""
from __future__ import annotations

import json
import os
import sys
from uuid import uuid4

from _local_members import Unavailable
from _service_grant_fixture import probe_echo


def mapped_access(ports, *, directory=False):
    expected = ["echo", "closed"] if directory else ["echo", "echo", "echo"]
    if (os.environ.get("MOBE_NETWORK_ISOLATED") != "1" or not isinstance(ports, list)
            or len(ports) != len(expected) or any(type(p) is not int or not 1 <= p <= 65535 for p in ports)
            or len(set(ports)) != len(ports)):
        raise Unavailable("expected isolated mappings for separate connections")
    return [probe_echo(p, uuid4().hex.encode()) == target for p, target in zip(ports, expected, strict=True)]


if __name__ == "__main__":
    if sys.argv[1:] not in (["directory"], ["revoke"]):
        raise Unavailable("expected the current access check")
    print(json.dumps(mapped_access(
        json.loads(os.environ["MOBE_TEST_GRANT_MAPPINGS"]), directory=sys.argv[1] == "directory",
    )))
