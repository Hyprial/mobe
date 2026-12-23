#!/bin/sh
# E2E-001 container entrypoint: persist role state, then run the daemon as
# PID 1 (so `docker stop` SIGTERMs the daemon for a graceful close).
#
# The launcher supplies the private Unix backend, pinned Tailcat binary and
# private relay on every boot. Device keys are created only in this node's
# disposable home and adopted unchanged on its normal container restart.
# The fixture's OS machine-id is unique per container and persists through
# stop/start; product copied-home protection must never be disabled for tests.
set -eu

mkdir -p "${MOBE_HOME}" "${HARNESS_STATE_DIR}"

# The mailbox role IS still desired state: a node that only takes the role
# from its environment loses it on a restart, and a mailbox that quietly
# stops being one strands custody.
/app/.venv/bin/python - <<'PY'
import os
from pathlib import Path

from e2e_machine_identity import ensure_machine_id
from mobe.core.edge.adapters.transport.network.interface import ensure_device_key
from mobe.core.runtime.agent.interface import DesiredStateStore

ensure_machine_id(Path("/etc/machine-id"))
home = Path(os.environ["MOBE_HOME"])
(home / "net").mkdir(mode=0o700, parents=True, exist_ok=True)
if os.environ.get("MOBE_E2E_LOGIN_REQUIRED") != "1":
    ensure_device_key(
        home, owner=os.environ["MOBE_OWNER"],
        device_id=os.environ["MOBE_NODE_ID"], environ=os.environ,
    )

state_dir = Path(os.environ["HARNESS_STATE_DIR"])
store = DesiredStateStore(state_dir / "desired-state.json")
store.set_mailbox_role(os.environ.get("MOBE_AS_MAILBOX", "") not in ("", "0"))
PY

if [ "${MOBE_E2E_LOGIN_REQUIRED:-0}" = 1 ]; then
    touch /data/login-ready
    until [ -f /data/login-complete ]; do sleep 1; done
    unset MOBE_OWNER
    export SSL_CERT_FILE=/data/issuer-ca.pem
    exec /app/.venv/bin/mobe daemon run
fi

exec /app/.venv/bin/python -c '
from org_registry_claim import registry_claim_fixture
from mobe.cli import main

with registry_claim_fixture():
    main()
' daemon run
