#!/bin/sh
set -eu
cd "$VISUAL_SOURCE"
export MOBE_GUI_BACKEND_DRIVER=contract-mock
export MOBE_GUI_CONTRACT_MOCK_SCENARIO=success
export MOBE_ACTOR_BACKEND=reference-abi
export PYTHONPATH="$VISUAL_SOURCE/src"
exec "$VISUAL_PYTHON" -m mobe.cli "$@"
