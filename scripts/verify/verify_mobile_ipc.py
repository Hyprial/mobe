"""Exercise the real Python listener and Go dialer without a running daemon.

Run with the checkout's src on PYTHONPATH and the Go module toolchain available.
A second process between listener and dialer is the negative control. A rejected
connection is only evidence if the listener accepted it and observed no data.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from mobe.kernel import listen_local_ipc, mkdir_private_directory


ROOT = Path(__file__).resolve().parents[2]
WRAPPER = "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]))"


def exchange(listener, binary: Path, *, direct: bool) -> None:
    command = [str(binary)]
    if not direct:
        command = [sys.executable, "-I", "-c", WRAPPER, *command]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            assert proc.stdin is not None
            proc.stdin.write((listener.forwarding_target + "\n").encode("ascii"))
            proc.stdin.flush()
            stream, _peer = listener.accept()
            with stream:
                stream.settimeout(5.0)
                if direct:
                    payload = bytearray()
                    while len(payload) < 7:
                        chunk = stream.recv(7 - len(payload))
                        if not chunk:
                            raise RuntimeError("unexpected EOF from verified child")
                        payload.extend(chunk)
                    if payload != b"from-go":
                        raise RuntimeError("incorrect child payload")
                    stream.sendall(b"from-python")
                elif stream.recv(1):
                    raise RuntimeError("data sent before parent identity was established")
                output, _ = proc.communicate(timeout=10)
                expected = b"verified" if direct else b"rejected"
                if proc.returncode or output.strip() != expected:
                    raise RuntimeError(f"unexpected dialer outcome: exit {proc.returncode}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="mobile-ipc-") as scratch:
        directory = Path(scratch).resolve()
        binary = directory / ("dial.exe" if os.name == "nt" else "dial")
        subprocess.run(
            ["go", "build", "-mod=readonly", "-o", str(binary), "./internal/mobileprobe"],
            cwd=ROOT / "sidecar" / "mobe-tailcat", check=True, timeout=240,
        )
        endpoint = directory / "private" / "mobile.sock"
        mkdir_private_directory(endpoint.parent)
        listener = listen_local_ipc(endpoint, exclusive=True, mobile=True)
        try:
            target = listener.forwarding_target
            if not isinstance(target, str) or not re.fullmatch(r"local:[0-9a-f]{32}", target):
                raise RuntimeError("listener did not publish the unified local target")
            listener.settimeout(10.0)
            exchange(listener, binary, direct=True)
            exchange(listener, binary, direct=False)
            exchange(listener, binary, direct=True)
        finally:
            listener.close()
    print("PASS: Python/Go duplex, wrong parent received zero bytes, reconnect")


if __name__ == "__main__":
    main()
