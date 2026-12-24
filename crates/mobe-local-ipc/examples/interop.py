"""Echo one line from the Rust client through the real ``listen_local_ipc``.

Usage: ``python interop.py PATH_TO_BUILT_INTEROP_EXAMPLE``. Exits non-zero
unless the client received its own line back.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from mobe.kernel import listen_local_ipc

TIMEOUT = 30.0


def main(client: str) -> int:
    program = shutil.which(client)
    if program is None:
        raise SystemExit(f"no such program: {client}")
    with tempfile.TemporaryDirectory(prefix="mobe-ipc-") as root:
        endpoint = Path(root) / "daemon.sock"
        listener = listen_local_ipc(endpoint)
        listener.settimeout(TIMEOUT)
        process = subprocess.Popen([str(Path(program).resolve()), str(endpoint)])
        try:
            stream, _peer = listener.accept()
            with stream:
                stream.settimeout(TIMEOUT)
                line = bytearray()
                while not line.endswith(b"\n"):
                    chunk = stream.recv(64 * 1024)
                    if not chunk:
                        raise SystemExit("the client left before a full line")
                    line.extend(chunk)
                stream.sendall(bytes(line))
                code = process.wait(TIMEOUT)
        finally:
            process.kill()
            process.wait()
            listener.close()
    print(f"interop: {len(line)} bytes echoed, client exit {code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
