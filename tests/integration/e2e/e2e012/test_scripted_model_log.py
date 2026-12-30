"""The scripted model writes down when it was asked and what it answered, without the text of the request."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "contract" / "e2e"))

from _fake_provider import FakeProvider  # noqa: E402

LINE = 'A "message" has arrived.'


def _ask(provider: FakeProvider, text: str, tools: list[dict[str, object]]) -> None:
    body = {"model": "m", "input": [{"role": "user", "content": text}], "tools": tools}
    request = Request(f"{provider.openai_base_url}/responses", json.dumps(body).encode(), {"content-type": "application/json"})
    with urlopen(request, timeout=10) as answer:
        answer.read()


def test_every_request_and_its_answer_is_one_line_without_text(tmp_path: Path) -> None:
    log = tmp_path / "state" / "logs" / "requests.jsonl"
    with FakeProvider(reply_to_harness_requests=True, typed_line=LINE, log=log) as provider:
        _ask(provider, "private words", [])
        _ask(provider, LINE, [
            {"type": "function", "name": "harness_read"}, {"type": "function", "function": {"name": "shell"}},
            {"type": "namespace", "name": "mobe", "tools": [{"type": "function", "name": "send"}]}, {"type": "web_search"},
        ])
    rows = [json.loads(row) for row in log.read_text().splitlines()]
    assert [(row["event"], row["typedLine"], row["canRead"], row.get("answer")) for row in rows] == [
        ("request", False, False, None), ("answered", False, False, "text"),
        ("request", True, True, None), ("answered", True, True, "harness_read"),
    ]
    assert all(row["time"] and row["model"] == "m" and row["items"] == 1 for row in rows)
    assert rows[0]["tools"] == [] and rows[2]["tools"] == ["harness_read", "mobe/send", "shell", "web_search"]
    assert "private words" not in log.read_text() and "has arrived" not in log.read_text()


def test_without_a_file_nothing_is_written(tmp_path: Path) -> None:
    with FakeProvider() as provider:
        _ask(provider, "hello", [])
    assert not list(tmp_path.iterdir())
