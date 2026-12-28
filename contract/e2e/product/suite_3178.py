"""Two-account conversation setup and membership changes."""

from participants import environment, main, membership, paired_group, serve_gui
from _org_network_membership_topology import remove_preview_and_confirm


def setup(mode, root, stack):
    assert mode in {"direct", "questions", "membership"}
    binary, tools, model = environment(stack, needs_harness=mode != "direct")
    peers, info = paired_group(root, stack, binary, tools, model, running=mode != "direct")
    peer = peers[0]
    if mode == "questions":
        membership(peer, info, True)
    info["urls"] = [serve_gui(p, stack) for p in peers]

    def control(op):
        if op == "revoke" and mode == "direct":
            remove_preview_and_confirm(peer, info["org"], info["nameB"], step="direct", retry_on_timeout=False)
            return True
        if op in ("remove", "add") and mode in {"questions", "membership"}:
            membership(peer, info, op == "add")
            return True
        if op == "requests":
            return len(model.requests)
        raise ValueError("unknown fixture command")

    return info, control


if __name__ == "__main__":
    main(setup)
