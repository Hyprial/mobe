"""Keep the two selected workers distinct through the F12.10 fixture."""

import importlib
from pathlib import Path
from types import SimpleNamespace


def test_multi_recipient_readbacks(monkeypatch, tmp_path):
    product = Path(__file__).resolve().parents[5] / "contract/e2e/product"
    monkeypatch.syspath_prepend(str(product.parent))
    monkeypatch.syspath_prepend(str(product))
    suite = importlib.import_module("suite_3328")
    calls = []
    workers = {"Code": "worker-1", "Review": "worker-2"}

    def create(*args):
        assert args.count("--member") == 2
        assert [args[i + 1] for i, arg in enumerate(args) if arg == "--member"] == list(workers)
        return {"conversationId": "test-group"}

    owner = SimpleNamespace(command=create)
    monkeypatch.setattr(suite, "environment", lambda stack: ("mobe", tmp_path, "provider"))
    monkeypatch.setattr(suite, "pair", lambda *args: ([owner, "member"], {"nameA": "alice"}))
    monkeypatch.setattr(suite, "start_worker", lambda peer, name: calls.append(name))
    monkeypatch.setattr(suite, "agents", lambda peer: [{"actor": k, "agentId": v} for k, v in workers.items()])
    monkeypatch.setattr(suite, "membership", lambda peer, info, add: calls.append(add))
    monkeypatch.setattr(suite, "serve_gui", lambda peer, stack: peer)
    monkeypatch.setattr(suite, "daemon_request", lambda peer, method, params: calls.append((method, params)))
    seen = []

    def turns(model, group, message, recipient):
        seen.append((model, group, message, recipient))
        return ["turn"] if recipient == workers["Code"] else []

    monkeypatch.setattr(suite, "turns", turns)
    info, control = suite.setup("multi", tmp_path, None)
    assert calls == ["Code", "Review", True]
    assert info["urls"] == ["member"]
    assert control('turns:"task"') == {"Code": 1, "Review": 0}
    assert seen == [("provider", "test-group", "task", worker) for worker in workers.values()]
    assert control("remove-review")
    method, params = calls[-1]
    assert method == "conversations.members.remove"
    assert params["conversationId"] == "test-group"
    assert params["memberId"] == workers["Review"]
