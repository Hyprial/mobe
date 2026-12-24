"""Exercise the installed Magpie on an isolated loopback listener using only disposable rows."""

import ipaddress
import os
import re
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from unittest.mock import patch

from mobe.core.app.composition import build_provider_accounts
from mobe.core.edge.adapters.provider.magpie.interface import MagpieProvider
from mobe.core.edge.adapters.provider.magpie.gateway import discover
from mobe.core.runtime.ports import ModelProviderError
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors


def check(condition):
    if not condition:
        raise RuntimeError("isolated check failed")


def exercise(home, binary):
    loop = socket.gethostbyname("localhost")
    check(ipaddress.ip_address(loop).is_loopback)
    with socket.socket() as listener:
        listener.bind((loop, 0))
        port = listener.getsockname()[1]
    for name in ("bin", "run", "data", "state", "cache", "config", "tmp"):
        (home / name).mkdir(mode=0o700)
    command = home / "bin" / "magpie"
    command.symlink_to(binary)
    os.environ.clear()
    os.environ.update(
        HOME=str(home),
        CFFIXED_USER_HOME=str(home),
        TMPDIR=str(home / "tmp"),
        PATH=str(command.parent),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_STATE_HOME=str(home / "state"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_RUNTIME_DIR=str(home / "run"),
        MAGPIE_ADDR=f"{loop}:{port}",
        MAGPIE_NO_ACCOUNTS="1",
        HTTP_PROXY=f"http://{loop}:1",
        HTTPS_PROXY=f"http://{loop}:1",
        NO_PROXY=f"localhost,{loop},{ipaddress.IPv6Address(1)}",
    )
    version = subprocess.check_output(
        [command, "--version"], cwd=home, text=True
    ).strip()
    check(version == "magpie 0.1.7042")
    process = subprocess.Popen(
        [command, "serve"],
        cwd=home,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    class Fixture:
        directory = home / "private"

        def ready(self, *, connect_only=False):
            check(process.poll() is None)
            gw = discover(require_receipt=True)
            check(gw.host == loop and gw.port == port and gw.pid == process.pid)
            gw.verify()
            return gw, ()

    provider = Fixture()
    readiness = patch.object(MagpieProvider, "ready", provider.ready)
    try:
        for _ in range(100):
            try:
                provider.ready()
                break
            except ModelProviderError:
                time.sleep(0.1)
        else:
            raise RuntimeError("no isolated receipt")
        check(provider.ready()[0].get("/").get("version") == "0.1.7042")
        print(version, "isolated address, version and PID verified", flush=True)
        readiness.start()
        account = build_provider_accounts(home)
        admin = account._management
        admin.ensure_admin()
        print("fixture admin verified", flush=True)
        ident = "fixture-catalog"
        initial = admin.request("providers")
        check(not initial.get("fileError") and not initial.get("providers"))
        presets = initial.get("presets", [])
        print("preset rows", len(presets))
        check(
            all(
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", p["id"])
                for p in presets
            )
        )
        check(not any(p.get("id") == ident for p in presets))
        admin.request(
            "provider/save",
            {
                "id": ident,
                "name": ident,
                "new": True,
                "chat": f"http://{loop}:1/v1",
                "key": "synthetic-fake-local-only-first",
            },
        )

        def row():
            rows = account.list_accounts()["providers"]
            check(len(rows) == 1 and rows[0]["provider"] == ident)
            return rows[0]

        check(len(row()["keys"]) == 1)
        account.import_key(ident, "synthetic-fake-local-only-second")
        start = row()
        check(len(start["keys"]) == 2 and not start["accounts"])
        print("fixture issued, two synthetic keys, zero accounts", flush=True)
        app = SimpleNamespace(provider_accounts=account)

        def invoke(method, params):
            return METHOD_REGISTRY.invoke(
                app, "user.provider." + method, params, trusted_message_origin="ipc"
            )

        directory = invoke("catalog", {})
        flags = directory["capabilities"]
        check(len(flags) == 1 and flags[0]["provider"] == ident)
        check(flags[0]["canSetEnabled"])
        check(len(flags[0]["keys"]) == 2)
        check(all(k["canSetEnabled"] for k in flags[0]["keys"]))
        first, second = [item["keyId"] for item in start["keys"]]

        def switch(enabled, ref=None):
            params = {
                "scope": "key" if ref else "provider",
                "provider": ident,
                "enabled": enabled,
            }
            if ref:
                params["keyId"] = ref
            check(invoke("setEnabled", params) == params)
            current = row()
            by_id = {item["keyId"]: item["enabled"] for item in current["keys"]}
            if ref:
                check(by_id[ref] is enabled and by_id[first] and current["enabled"])
            else:
                check(current["enabled"] is enabled)
            print(
                params["scope"],
                "enabled" if enabled else "disabled",
                "confirmed",
                flush=True,
            )

        switch(False)
        switch(True)
        switch(False, second)
        switch(True, second)
        switch(False, second)
        try:
            switch(False, first)
        except DaemonRequestError as error:
            check(error.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT)
            check(sum(k["enabled"] for k in row()["keys"]) == 1)
            print("last enabled key protected")
        else:
            raise RuntimeError("last key unexpectedly disabled")
        print("subscription toggles NOT_RUN, no disposable subscription", flush=True)
    finally:
        readiness.stop()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        print("test gateway exited", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="mp-fixture-") as raw:
        try:
            exercise(Path(raw), Path(sys.argv[1]).resolve(strict=True))
        except Exception as error:
            print(
                "verification stopped",
                type(error).__name__,
                getattr(error, "code", ""),
                "line",
                end=" ",
            )
            trace = error.__traceback__
            while trace:
                if trace.tb_frame.f_code.co_filename == __file__:
                    print(trace.tb_lineno, end=" ")
                trace = trace.tb_next
            print()
            sys.exit(1)
    check(not Path(raw).exists())
    print("fixture removed")
