from __future__ import annotations

from mobe.cli.commands.service.presentation import (
    render_connect,
    render_disconnect,
    render_guide,
    render_list,
)


_LIST_HEADERS = ("NAME", "DEVICE", "PORT", "LOCAL", "PATH", "DIAL", "STATE", "LAST ERROR")


def _column_starts(header: str) -> list[int]:
    starts: list[int] = []
    offset = 0
    for column in _LIST_HEADERS:
        index = header.find(column, offset)
        assert index != -1, f"missing header {column!r} in {header!r}"
        if starts:
            assert index >= offset + 2, f"header {column!r} not separated by two spaces in {header!r}"
        starts.append(index)
        offset = index + len(column)
    return starts


def _cells_by_header(header: str, row_line: str) -> list[str]:
    starts = _column_starts(header)
    cells: list[str] = []
    for idx, start in enumerate(starts):
        assert start < len(row_line), f"row too short for column {_LIST_HEADERS[idx]}: {row_line!r}"
        assert row_line[start] != " ", f"column {_LIST_HEADERS[idx]} misaligned in {row_line!r}"
        if idx > 0:
            assert row_line[start - 2 : start] == "  ", (
                f"column {_LIST_HEADERS[idx]} missing two-space separator in {row_line!r}"
            )
        end = starts[idx + 1] if idx + 1 < len(starts) else len(row_line)
        cells.append(row_line[start:end].rstrip())
    return cells


def _row(*, state: str = "listening", path: str = "unknown", last_dial_ms: int | None = None) -> dict[str, object]:
    return {
        "name": "api",
        "deviceId": "sub2api",
        "remotePort": 8080,
        "recordGeneration": 7,
        "localPort": 18080,
        "activeConnections": 0,
        "path": path,
        "pathDetail": None,
        "observedAtMs": None,
        "lastDialState": "unknown",
        "lastDialMs": last_dial_ms,
        "lastError": None,
        "lastErrorAtMs": None,
        "state": state,
        "errorCode": None if state == "listening" else "SERVICE_UNAVAILABLE",
    }


def test_connect_render_is_loopback_and_manual_without_secret_injection() -> None:
    text = render_connect(
        {
            "service": _row(path="direct"),
            "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:18080"},
            "auth": "create an application key separately",
            "guide": "Use the loopback endpoint.",
        }
    )

    assert "Connected: api (sub2api:8080) → http://127.0.0.1:18080   [direct]" in text
    assert "Use:  export ANTHROPIC_BASE_URL=http://127.0.0.1:18080" in text
    assert "Guide: mobe org service guide api" in text
    assert "address" not in text
    assert "target" not in text


def test_connect_render_shell_quotes_environment_values() -> None:
    text = render_connect(
        {
            "service": _row(path="relay"),
            "env": {"SERVICE_URL": "http://127.0.0.1:18080/x y"},
            "auth": "public app login",
            "guide": "Use the service.",
        }
    )

    assert "export SERVICE_URL='http://127.0.0.1:18080/x y'" in text
    assert "[relay]" in text


def test_list_distinguishes_unknown_path_and_tcp_dial_duration_from_rtt() -> None:
    text = render_list(
        {
            "services": [_row(path="unknown", last_dial_ms=12)],
            "registry": {"source": "builtin", "error": None},
        }
    )
    header, row_line, source_line = text.splitlines()
    cells = _cells_by_header(header, row_line)

    assert cells[0] == "api"
    assert cells[1] == "sub2api"
    assert cells[2] == "8080"
    assert "sub2api:8080" not in text
    assert cells[4] == "unknown"
    assert cells[5] == "12ms"
    assert source_line == "source: builtin"
    assert "rtt" not in text.lower()


def test_list_aligns_minted_and_short_device_ids_in_separate_columns() -> None:
    minted_id = "d." + "a1b2c3d4" * 4
    text = render_list(
        {
            "services": [
                {
                    **_row(path="direct", last_dial_ms=5),
                    "name": "gateway",
                    "deviceId": minted_id,
                    "remotePort": 8447,
                },
                {
                    **_row(path="relay", last_dial_ms=42),
                    "name": "db",
                    "deviceId": "x",
                    "remotePort": 5432,
                    "localPort": None,
                },
            ],
        }
    )
    lines = text.splitlines()

    assert len(lines) == 3
    assert all(line == line.rstrip() for line in lines)
    header, first_row, second_row = lines
    assert "DEVICE:PORT" not in header
    assert _cells_by_header(header, first_row) == [
        "gateway",
        minted_id,
        "8447",
        "127.0.0.1:18080",
        "direct",
        "5ms",
        "listening",
        "—",
    ]
    assert _cells_by_header(header, second_row) == [
        "db",
        "x",
        "5432",
        "127.0.0.1:-",
        "relay",
        "42ms",
        "listening",
        "—",
    ]


def test_list_keeps_colon_in_device_id_unambiguous() -> None:
    text = render_list(
        {
            "services": [{**_row(), "deviceId": "node:1", "remotePort": 8080}],
        }
    )
    lines = text.splitlines()

    assert len(lines) == 2
    assert all(line == line.rstrip() for line in lines)
    cells = _cells_by_header(lines[0], lines[1])
    assert cells[1] == "node:1"
    assert cells[2] == "8080"
    assert "node:1:8080" not in text


def test_list_aligns_max_length_device_id_and_service_name() -> None:
    long_device_id = "d." + "f" * 198
    long_name = "s" * 63
    assert len(long_device_id) == 200
    assert len(long_name) == 63
    text = render_list(
        {
            "services": [
                {**_row(), "name": long_name, "deviceId": long_device_id, "remotePort": 443},
                {**_row(), "name": "a", "deviceId": "b", "remotePort": 80},
            ],
        }
    )
    lines = text.splitlines()

    assert len(lines) == 3
    assert all(line == line.rstrip() for line in lines)
    assert _cells_by_header(lines[0], lines[1])[:3] == [long_name, long_device_id, "443"]
    assert _cells_by_header(lines[0], lines[2])[:3] == ["a", "b", "80"]


def test_list_empty_prints_header_and_none() -> None:
    for payload in ({"services": []}, {"services": ["ignored", None]}):
        text = render_list(payload)
        lines = text.splitlines()

        assert lines == [
            "NAME  DEVICE  PORT  LOCAL  PATH  DIAL  STATE  LAST ERROR",
            "(none)",
        ]
        assert all(line == line.rstrip() for line in lines)


def test_failed_row_is_not_presented_as_listening_and_registry_warning_is_visible() -> None:
    text = render_list(
        {
            "services": [
                {
                    **_row(state="failed", path="unknown"),
                    "errorCode": "SERVICE_UNAVAILABLE",
                    "lastError": "upstream unavailable",
                }
            ],
            "registry": {"source": "cache", "error": "using cached catalog"},
        }
    )

    assert "failed" in text
    assert "listening" not in text
    assert "using cached catalog" in text
    assert "source: cache" in text


def test_guide_supports_short_and_full_views() -> None:
    data = {
        "source": "orgfs",
        "entry": {
            "name": "db",
            "deviceId": "database",
            "remotePort": 5432,
            "protocol": "tcp",
            "localPort": None,
            "usage": "psql",
            "env": {"DATABASE_URL": "tcp://127.0.0.1:{port}"},
            "auth": "Use the app's own login.",
            "guide": "Connect with the assigned loopback port.",
        },
    }

    short = render_guide(data, full=False)
    full = render_guide(data, full=True)

    assert short.endswith("Connect with the assigned loopback port.")
    assert "untrusted" in short.lower()
    assert "source: orgfs" in full
    assert "deviceId: database" in full
    assert "DATABASE_URL" in full
    assert "Use the app's own login." in full
    assert "untrusted" in full.lower()


def test_disconnect_render_is_literal_and_small() -> None:
    assert render_disconnect({"name": "api", "removed": True}) == "Disconnected: api"
    assert render_disconnect({"name": "api", "removed": False}) == "Not connected: api"
