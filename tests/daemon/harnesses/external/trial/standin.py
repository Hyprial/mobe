"""Synthetic foreground CLI. Only speak to the real local MCP channel in this temporary root."""

import json
import os
import subprocess
import sys
from pathlib import Path


def main():
    here = Path(__file__).resolve().parent
    if (
        not __debug__
        or here.parent != Path("/tmp").resolve()
        or not here.name.startswith("e45-")
    ):
        raise SystemExit(2)
    if "--version" in sys.argv:
        print("2.1.88")
        sys.exit()

    def note(value):
        with (here / "claude.started").open("a") as f:
            f.write(value + "\n")

    note("started")
    with (here / "claude.lines").open("a") as out:
        for value in sys.argv[sys.argv.index("--mcp-config") + 1 :]:
            if value.startswith("--"):
                break
            config = Path(value).resolve()
            assert config.is_relative_to(here)
            entry = json.loads(config.read_text())["mcpServers"].get("mobe")
            if entry:
                break
        assert (
            entry and Path(entry["command"]).resolve() == Path(sys.executable).resolve()
        )
        assert entry["args"][:4] == [
            "-P",
            "-m",
            "mobe.core.edge.api.mcp.entry",
            "claude-channel",
        ]
        with (here / "mcperr").open("a") as err:
            proc = subprocess.Popen(
                [entry["command"], *entry["args"]],
                env={**os.environ, **entry["env"]},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=err,
                text=True,
            )

            def say(name, params, **kw):
                proc.stdin.write(
                    json.dumps(
                        {"jsonrpc": "2.0", "method": name, "params": params, **kw}
                    )
                    + "\n"
                )
                proc.stdin.flush()

            say(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "trial", "version": "1"},
                },
                id=1,
            )
            init = json.loads(proc.stdout.readline())
            assert init.get("result")
            note("initialized")
            say("notifications/initialized", {})
            for raw in proc.stdout:
                item = json.loads(raw)
                note(item.get("method", "result"))
                if item.get("method") == "notifications/claude/channel":
                    out.write(raw)
                    out.flush()
                    permit = here / "permit"
                    if permit.is_file() and permit.read_text() in raw:
                        permit_id = permit.read_text()
                        permit.unlink()
                        say(
                            "tools/call",
                            {
                                "name": "harness_ack",
                                "arguments": {"messageId": permit_id},
                            },
                            id=21,
                        )
                elif item.get("id") == 21:
                    note(
                        "ack-error"
                        if "error" in item or item["result"].get("isError")
                        else "ack-ok"
                    )
                elif item.get("method") == "ping":
                    proc.stdin.write(
                        json.dumps({"jsonrpc": "2.0", "id": item["id"], "result": {}})
                        + "\n"
                    )
                    proc.stdin.flush()


if __name__ == "__main__":
    main()
