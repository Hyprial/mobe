"""Synthetic foreground CLI. Only speak to the real local MCP channel in this temporary root."""

import json
import os
import subprocess
import sys
import time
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
            "agent-channel",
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

            def call(index, name, args):
                say("tools/call", {"name": name, "arguments": args}, id=index)
                for raw in proc.stdout:
                    item = json.loads(raw)
                    if item.get("method") == "ping":
                        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": item["id"], "result": {}}) + "\n")
                        proc.stdin.flush()
                    elif item.get("id") == index:
                        if "error" in item or item["result"].get("isError"):
                            if name == "harness_read" and "STALE_SESSION" not in raw:
                                raise RuntimeError("unexpected read failure")
                            return None
                        return item["result"]["structuredContent"]
                raise RuntimeError("MCP exited")

            read = here / "read-once"
            permit = here / "permit"
            index = 0
            while proc.poll() is None:
                if not read.is_file():
                    time.sleep(0.1)
                    continue
                read.unlink()
                index += 2
                result = call(index, "harness_read", {})
                if result is None:
                    note("read-refused")
                    continue
                assert result["format"] == "inbox-batch-v1"
                ids = [item["messageId"] for item in result["items"]]
                out.write(json.dumps(ids) + "\n")
                out.flush()
                note("read-ok")
                if permit.is_file() and permit.read_text() in ids:
                    permit_id = permit.read_text()
                    permit.unlink()
                    answer = call(index + 1, "harness_ack", {"messageId": permit_id})
                    note("ack-error" if answer is None else "ack-ok")


if __name__ == "__main__":
    main()
