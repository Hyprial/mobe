#!/usr/bin/env bash
# Runs the interop harness.
#   $1 = comma-separated transports      $2 = base tcp port      $3 = result name
#   ZSPIKE_ZENOH_RUNTIME (optional) = value of ZENOH_RUNTIME for every child ("default" = unset)
D=/tmp/zenoh-spike-20261221
cd "$D"
export ZSPIKE_MOD=$D/mod
export ZSPIKE_RUN=$D/run
export ZSPIKE_RESULT=$D/logs/interop-$3.json
export RUST_LOG=off
# Never export an EMPTY ZENOH_RUNTIME: zenoh parses it as RON and panics.
unset ZENOH_RUNTIME
mkdir -p "$ZSPIKE_RUN"
$D/venv/bin/python interop.py "$1" "$2" > "logs/interop-$3.log" 2>&1
echo "EXIT=$?" >> "logs/interop-$3.log"
tail -1 "logs/interop-$3.log"
