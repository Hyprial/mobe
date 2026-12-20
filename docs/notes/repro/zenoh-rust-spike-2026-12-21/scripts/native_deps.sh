#!/usr/bin/env bash
# Lists crates in the resolved dependency graph that have a build script and/or ship C/C++/asm
# sources, plus which of them the linker actually pulled objects from.
set -u
D=/tmp/zenoh-spike-20261221
cd "$D"
R=$(ls -d ~/.cargo/registry/src/* | head -1)
cargo tree --prefix none -e normal,build 2>/dev/null \
  | sed -E 's/ \(\*\)$//; s/ \(.*$//' | sort -u > logs/crates.txt
echo "normal+build crates in graph: $(wc -l < logs/crates.txt)"
echo
printf '%-24s %-14s %-6s %-7s %s\n' CRATE VERSION BUILD C/ASM "NATIVE LIBS NAMED IN build.rs"
while read -r name ver; do
  [ -n "${name:-}" ] || continue
  ver=${ver#v}   # cargo tree prints "name v1.2.3"; the registry dir is name-1.2.3
  d=$R/$name-$ver
  [ -d "$d" ] || { echo "  (source not found: $name-$ver)"; continue; }
  [ -f "$d/build.rs" ] || continue
  cc=$(find "$d" \( -name '*.c' -o -name '*.S' -o -name '*.s' -o -name '*.cpp' -o -name '*.cc' \) 2>/dev/null | wc -l)
  libs=$(grep -o -E '\b(ring|aws-lc-[a-z]+|aws_lc_[a-z]+|openssl(-[a-z]+)?|libz|zstd|lz4|sqlite3|sodium|libclang|libsystemd|pqclean|idn2|unistring|libgcrypt|readline|libz-sys)\b' "$d/build.rs" 2>/dev/null | sort -u | tr '\n' ',')
  printf '%-24s %-14s %-6s %-7s %s\n' "$name" "$ver" yes "$cc" "${libs:-none}"
done < logs/crates.txt
echo
echo "=== C/C++/asm files in ANY crate of the graph (compiled or merely vendored) ==="
while read -r name ver; do
  [ -n "${name:-}" ] || continue
  ver=${ver#v}
  d=$R/$name-$ver
  [ -d "$d" ] || continue
  n=$(find "$d" \( -name '*.c' -o -name '*.S' -o -name '*.s' -o -name '*.cpp' -o -name '*.cc' \) 2>/dev/null | wc -l)
  [ "$n" -gt 0 ] && printf '%-24s %-14s %s files\n' "$name" "$ver" "$n"
done < logs/crates.txt
echo
echo "=== which crates produced native objects in target/release/build (cc / bindgen etc.) ==="
for d in target/release/build/*/; do
  [ -d "$d/out" ] || continue
  o=$(find "$d/out" \( -name '*.o' -o -name '*.a' \) 2>/dev/null | wc -l)
  echo "$(basename "$d")  native_objects=$o  out_entries=$(ls "$d/out" 2>/dev/null | wc -l)"
done
