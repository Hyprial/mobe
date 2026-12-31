"""Two isolated workers and per-recipient evidence for F12.10."""

import json
from uuid import uuid4

from participants import (
    TITLE, agents, daemon_request, environment, main, membership, pair, serve_gui, start_worker,
)
from suite_3178 import turns


def setup(mode, root, stack):
    assert mode == "multi"
    binary, tools, model = environment(stack)
    peers, info = pair(binary, root, stack, model, tools / "mobe-tailcat-labrelay")
    owner = peers[0]
    for name in ("Code", "Review"):
        start_worker(owner, name)
    ids = {row["actor"]: row["agentId"] for row in agents(owner) if row["actor"] in {"Code", "Review"}}
    assert ids["Code"] != ids["Review"]
    info["workers"] = ids
    info["group"] = owner.command(
        "message", "group", "create", "--title", TITLE, "--member", "Code", "--member", "Review", "--json",
    )["conversationId"]
    membership(owner, info, True)
    info["urls"] = [serve_gui(peers[1], stack)]

    def control(op):
        if op == "remove-review":
            daemon_request(owner, "conversations.members.remove", {
                "from": "user:" + info["nameA"], "conversationId": info["group"],
                "memberId": ids["Review"], "idempotencyKey": str(uuid4()),
            })
            return True
        if op.startswith("turns:"):
            entry = json.loads(op.removeprefix("turns:"))
            return {key: len(turns(model, info["group"], entry, value)) for key, value in ids.items()}
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
