#!/usr/bin/env bash
# Timed release builds of the zenoh spike cdylib and of the pyo3-only baseline.
# Usage: bash build_measure.sh <phase>   (clean-build | incremental | baseline)
set -u
D=/tmp/zenoh-spike-20261221
FEAT="--features pyo3/extension-module"
case "${1:-}" in
  clean-build)
    cd "$D"
    cargo clean
    echo "cores=$(nproc) load_before=$(cut -d' ' -f1-3 /proc/loadavg)"
    /usr/bin/time -f 'WALL=%e s  USER=%U s  SYS=%S s  MAXRSS=%M KB' \
      cargo build --release $FEAT > logs/build_clean.log 2>&1
    echo "EXIT=$?" >> logs/build_clean.log
    tail -3 logs/build_clean.log
    ls -l target/release/libzspike.so
    ;;
  incremental)
    cd "$D"
    echo "cores=$(nproc) load_before=$(cut -d' ' -f1-3 /proc/loadavg)"
    # touch the source so cargo rebuilds only the leaf crate
    touch src/lib.rs
    /usr/bin/time -f 'WALL=%e s  USER=%U s  SYS=%S s  MAXRSS=%M KB' \
      cargo build --release $FEAT > logs/build_incr.log 2>&1
    echo "EXIT=$?" >> logs/build_incr.log
    tail -3 logs/build_incr.log
    ;;
  incremental-noop)
    cd "$D"
    /usr/bin/time -f 'WALL=%e s  USER=%U s  SYS=%S s  MAXRSS=%M KB' \
      cargo build --release $FEAT > logs/build_noop.log 2>&1
    echo "EXIT=$?" >> logs/build_noop.log
    tail -3 logs/build_noop.log
    ;;
  baseline)
    cd "$D/base"
    cargo clean
    echo "cores=$(nproc) load_before=$(cut -d' ' -f1-3 /proc/loadavg)"
    /usr/bin/time -f 'WALL=%e s  USER=%U s  SYS=%S s  MAXRSS=%M KB' \
      cargo build --release $FEAT > ../logs/build_base.log 2>&1
    echo "EXIT=$?" >> ../logs/build_base.log
    tail -3 ../logs/build_base.log
    ls -l target/release/libzbase.so
    ;;
  *) echo "unknown phase"; exit 2;;
esac
