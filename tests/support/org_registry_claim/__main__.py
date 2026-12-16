"""Run the isolated test daemon with only the registry claim adapter replaced."""

import os

from mobe.cli import main

from . import registry_claim_fixture


if __name__ == "__main__":
    if os.environ.get("MOBE_NETWORK_ISOLATED") != "1":
        raise RuntimeError("registry fixture requires an isolated daemon")
    with registry_claim_fixture():
        main()
