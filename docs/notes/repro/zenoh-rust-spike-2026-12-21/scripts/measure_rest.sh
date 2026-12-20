#!/usr/bin/env bash
# Incremental rebuild, no-op rebuild, baseline build, sizes (stripped/unstripped).
set -u
D=/tmp/zenoh-spike-20261221
S=$D/scripts_build_measure.sh
echo "##### noop rebuild (nothing changed)"
bash "$S" incremental-noop
echo "##### incremental rebuild (only src/lib.rs touched)"
bash "$S" incremental
echo "##### incremental rebuild #2 (second touch, warm)"
bash "$S" incremental
echo "##### baseline (pyo3 hello, no zenoh) clean build"
bash "$S" baseline
echo
echo "##### sizes"
cd "$D"
Z=target/release/libzspike.so
B=base/target/release/libzbase.so
P=venv/lib/python3.12/site-packages/zenoh/zenoh.abi3.so
mkdir -p logs/size
cp "$Z" logs/size/zspike.so && cp logs/size/zspike.so logs/size/zspike.stripped.so && strip logs/size/zspike.stripped.so
cp "$B" logs/size/zbase.so && cp logs/size/zbase.so logs/size/zbase.stripped.so && strip logs/size/zbase.stripped.so
cp "$P" logs/size/eclipse.so && cp logs/size/eclipse.so logs/size/eclipse.stripped.so && strip logs/size/eclipse.stripped.so
printf '%-26s %12s %12s %12s\n' FILE BYTES KiB MiB
for f in zspike.so zspike.stripped.so zbase.so zbase.stripped.so eclipse.so eclipse.stripped.so; do
  b=$(stat -c %s logs/size/$f)
  printf '%-26s %12d %12.1f %12.2f\n' "$f" "$b" "$(echo "$b/1024" | bc -l)" "$(echo "$b/1048576" | bc -l)"
done
echo
echo "##### text / data section breakdown (unstripped)"
for f in zspike.so zbase.so eclipse.so; do echo "== $f"; size -A logs/size/$f | grep -E "^\.(text|rodata|data|bss|eh_frame|gcc_except_table|debug_info|debug_line|comment|symtab|strtab|rela)" | awk '{printf "  %-22s %12d\n",$1,strtonum($2)}'; done
echo
echo "##### linked shared libraries (DT_NEEDED)"
for f in zspike.so eclipse.so zbase.so; do echo "== $f"; readelf -d logs/size/$f | grep NEEDED | awk '{print "  "$2,$3,$4,$5}'; done
echo
echo "##### GLIBC / GLIBCXX versioned symbols required (max)"
for f in zspike.so eclipse.so; do echo "== $f"; objdump -T logs/size/$f | grep -o -E "GLIBC_[0-9.]+|GLIBCXX_[0-9.]+|CXXABI_[0-9.]+" | sort -t_ -k2 -V | awk -F_ '{m[$1]=$2} END{for(k in m) print "  "k" max = "m[k]}'; done
