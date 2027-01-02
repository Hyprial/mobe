"""No destructive check until the participant can read the published source."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "contract/e2e/product"))
    return importlib.import_module("shared_feed")


@pytest.mark.parametrize("seen,published", [(True, None), (False, True), (True, False), (False, None)])
def test_access_prerequisites(feed, monkeypatch, seen, published):
    monkeypatch.setattr(feed, "browser_check", lambda *args, **kwargs: pytest.fail("premature removal"))
    result = feed.reader_check(None, "group", "post", "reply", [[65, published, seen]])
    assert result["stage"] == "waiting-for-shared-post"


@pytest.mark.parametrize("mode", ["comment", "reply", "link", "locate", "retry"])
@pytest.mark.parametrize("verified", [False, True, None])
def test_access_requires_matching_browser_receipt(feed, monkeypatch, mode, verified):
    lab = SimpleNamespace(a=SimpleNamespace(root=Path("author")), b=SimpleNamespace(root=Path("reader")))
    samples = [[0, None, False], [15, True, True]]
    report = {"mode": mode, "before": True, "removed": True, "hidden": verified, "unrelated": "sensitive"}

    def run(args, **kwargs):
        assert args == ["node", "gui/tests/acceptance/product/reader-access.mjs", "author", "reader",
                        "group", "post", feed.ORG, mode]
        assert kwargs["capture_output"] and kwargs["check"]
        return SimpleNamespace(stdout=json.dumps(report))

    monkeypatch.setattr(feed.subprocess, "run", run)
    result = feed.reader_check(lab, "group", "post", mode, samples)
    assert result == {"stage": "reader-access", "mode": mode, "samples": samples,
                      "sent": None, "before": True, "removed": True, "hidden": verified}
    report.update(hidden=1)
    result = feed.reader_check(lab, "group", "post", mode, samples)
    assert result["hidden"] is None
    report.update(mode="unrelated")
    assert feed.reader_check(lab, "group", "post", mode, samples)["stage"] == "waiting-for-shared-post"


@pytest.mark.parametrize('partial,listed,published,error,wait', [
    (True, False, False, 'DAEMON_UNAVAILABLE', True),
    (False, False, False, 'DAEMON_UNAVAILABLE', False),
    (True, True, False, 'DAEMON_UNAVAILABLE', False),
    (True, False, True, 'DAEMON_UNAVAILABLE', False),
    (True, False, False, 'IPC_TIMEOUT', False),
    (True, False, False, 'CONVERSATION_NOT_MEMBER', False),
])
def test_wait_only_for_an_unconfirmed_publication(feed, partial, listed, published, error, wait):
    user = {'conversationId': 'g1', 'from': 'user:member'}
    item = {'conversationId': 'g1', 'blockId': 'post', 'message': 'original'}

    def request(method, params):
        if method == 'feed.blocks.list':
            return {'partial': partial, 'items': [item] if listed else []}
        assert method == 'feed.blocks.get' and params == {**user, 'blockId': 'post'}
        raise feed.ScenarioFailure(f'{method}: {error}')

    daemon = SimpleNamespace(request=request)
    if wait:
        assert feed.visible_publication(daemon, user, 'post', 'original', published) is False
    else:
        with pytest.raises(feed.ScenarioFailure, match=error):
            feed.visible_publication(daemon, user, 'post', 'original', published)
