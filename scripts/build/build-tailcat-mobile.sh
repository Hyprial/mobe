#!/bin/bash
# WP5 reproducible mobile artifact builder. The required Go version is read from
# sidecar/mobe-tailcat/go.mod and checked against the selected toolchain on every
# invocation. Outputs are explicit, formats are asserted, raw/stripped artifacts
# are retained with sizes and hashes, and the host path links the real Rust ABI.
# Linux CI compatibility (2026-12-09): size_of dispatches BSD stat -f %z on
# Darwin and GNU stat -c %s on Linux; hash_of accepts shasum or sha256sum;
# ndk_host accepts darwin-x86_64, darwin-arm64, and linux-x86_64 so Android
# cross-builds run identically on macOS and ubuntu-24.04 hosted runners.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
GO_MODULE="$ROOT/sidecar/mobe-tailcat"
OUT="${MOBE_MOBILE_OUT:?set MOBE_MOBILE_OUT to an isolated output directory}"
GO_BIN="${GO_BIN:-go}"
CARGO_BIN="${CARGO_BIN:-cargo}"
RUSTC_BIN="${RUSTC_BIN:-rustc}"
MODE="${1:-}"

fail() {
    printf 'build-tailcat-mobile: %s\n' "$*" >&2
    exit 1
}

need() {
    command -v "$1" >/dev/null 2>&1 || fail "missing required tool: $1"
}

module_version() {
    local key value remainder
    while read -r key value remainder; do
        if [[ "$key" == "go" ]]; then
            printf '%s\n' "$value"
            return 0
        fi
    done < "$GO_MODULE/go.mod"
    return 1
}

verify_go() {
    local required actual
    required="$(module_version)" || fail "go directive not found"
    actual="$("$GO_BIN" version)"
    [[ "$actual" == *" go$required "* ]] || fail "go.mod requires go$required; toolchain reports: $actual"
    printf 'go_required=%s\ntoolchain=%s\n' "$required" "$actual" >> "$OUT/toolchains.txt"
}

build_go() {
    local target="$1" goos="$2" goarch="$3" buildmode="$4" cc="$5" output="$6" ldflags="${7:-}"
    local arguments=(build -buildmode="$buildmode" -trimpath -o "$output")
    if [[ -n "$ldflags" ]]; then
        arguments+=(-ldflags="$ldflags")
    fi
    arguments+=(./mobile)
    mkdir -p "$(dirname "$output")"
    (
        cd "$GO_MODULE"
        env CGO_ENABLED=1 GOOS="$goos" GOARCH="$goarch" GOFLAGS=-mod=readonly GOTOOLCHAIN=local \
            CC="$cc" "$GO_BIN" "${arguments[@]}"
    )
    printf '%s GOOS=%s GOARCH=%s buildmode=%s ldflags=%s\n' "$target" "$goos" "$goarch" "$buildmode" "$ldflags" >> "$OUT/formats.txt"
}

size_of() {
    if [[ "$(uname -s)" == Darwin ]]; then
        stat -f %z "$1"
    else
        stat -c %s "$1"
    fi
}

hash_of() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | while read -r hash remainder; do printf '%s\n' "$hash"; done
    else
        sha256sum "$1" | while read -r hash remainder; do printf '%s\n' "$hash"; done
    fi
}

record_pair() {
    local target="$1" raw="$2" stripped="$3"
    printf '%s\traw\t%s\t%s\t%s\n' "$target" "$(size_of "$raw")" "$(hash_of "$raw")" "$raw" >> "$OUT/artifacts.tsv"
    printf '%s\tstripped\t%s\t%s\t%s\n' "$target" "$(size_of "$stripped")" "$(hash_of "$stripped")" "$stripped" >> "$OUT/artifacts.tsv"
}

assert_format() {
    local path="$1" expected="$2" actual
    actual="$(file "$path")"
    printf '%s\n' "$actual" >> "$OUT/formats.txt"
    [[ "$actual" == *"$expected"* ]] || fail "unexpected format for $path: $actual"
}

build_host() {
    need xcrun
    local target=host-darwin-arm64
    local raw="$OUT/raw/$target/libmobe_tailcat_mobile.a"
    local stripped="$OUT/stripped/$target/libmobe_tailcat_mobile.a"
    local clang sdk
    [[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]] || fail "host ABI build requires Apple Silicon macOS"
    sdk="$(xcrun --sdk macosx --show-sdk-path)"
    clang="$(xcrun --sdk macosx -f clang) --target=arm64-apple-macosx11.0 -isysroot $sdk"
    build_go "$target" darwin arm64 c-archive "$clang" "$raw"
    build_go "$target" darwin arm64 c-archive "$clang" "$stripped" "-s -w"
    assert_format "$stripped" "current ar archive"
    record_pair "$target" "$raw" "$stripped"
    mkdir -p "$OUT/stripped/$target"
    local cargo_target="$OUT/cargo-target-$(hash_of "$stripped")"
    env CARGO_TARGET_DIR="$cargo_target" RUSTC="$RUSTC_BIN" \
        RUSTFLAGS="-L native=$OUT/stripped/$target -l static=mobe_tailcat_mobile -C link-arg=-framework -C link-arg=CoreFoundation -C link-arg=-framework -C link-arg=Foundation -C link-arg=-framework -C link-arg=Security -C link-arg=-framework -C link-arg=SystemConfiguration -C link-arg=-lresolv" \
        "$CARGO_BIN" build --locked --release --manifest-path "$ROOT/crates/Cargo.toml" -p mobe-tailcat-mobile \
        --features native-abi,abi-smoke --bin mobe-tailcat-mobile-abi-smoke
    cp "$cargo_target/release/mobe-tailcat-mobile-abi-smoke" "$OUT/stripped/$target/mobe-tailcat-mobile-abi-smoke"
    printf '%s\n' "$OUT/stripped/$target/mobe-tailcat-mobile-abi-smoke" > "$OUT/host-rust-abi-bin"
    printf 'host-rust\tstripped\t%s\t%s\t%s\n' "$(size_of "$OUT/stripped/$target/mobe-tailcat-mobile-abi-smoke")" \
        "$(hash_of "$OUT/stripped/$target/mobe-tailcat-mobile-abi-smoke")" "$OUT/stripped/$target/mobe-tailcat-mobile-abi-smoke" >> "$OUT/artifacts.tsv"
}

build_ios_one() {
    local sdk_name="$1" target="$2" compiler_target="$3"
    local sdk clang raw stripped
    sdk="$(xcrun --sdk "$sdk_name" --show-sdk-path)" || fail "missing iOS SDK $sdk_name"
    clang="$(xcrun --sdk "$sdk_name" -f clang) --target=$compiler_target -isysroot $sdk"
    raw="$OUT/raw/$target/libmobe_tailcat_mobile.a"
    stripped="$OUT/stripped/$target/libmobe_tailcat_mobile.a"
    build_go "$target" ios arm64 c-archive "$clang" "$raw"
    build_go "$target" ios arm64 c-archive "$clang" "$stripped" "-s -w"
    assert_format "$stripped" "current ar archive"
    record_pair "$target" "$raw" "$stripped"
}

build_ios() {
    need xcrun
    xcodebuild -version >/dev/null || fail "full Xcode with iOS SDKs is required"
    build_ios_one iphoneos ios-iphoneos-arm64 arm64-apple-ios13.0
    build_ios_one iphonesimulator ios-iphonesimulator-arm64 arm64-apple-ios13.0-simulator
}

ndk_host() {
    local ndk="$1"
    local host
    for host in darwin-x86_64 darwin-arm64 linux-x86_64; do
        if [[ -d "$ndk/toolchains/llvm/prebuilt/$host" ]]; then
            printf '%s\n' "$host"
            return 0
        fi
    done
    fail "Android NDK has no supported host toolchain under $ndk"
}

build_android_one() {
    local abi="$1" goarch="$2" compiler="$3" expected="$4"
    local ndk host toolchain cc raw stripped
    ndk="${ANDROID_NDK_ROOT:?set ANDROID_NDK_ROOT for Android builds}"
    host="$(ndk_host "$ndk")"
    toolchain="$ndk/toolchains/llvm/prebuilt/$host/bin"
    cc="$toolchain/$compiler-linux-android26-clang"
    raw="$OUT/raw/android-$abi/libmobe_tailcat_mobile.so"
    stripped="$OUT/stripped/android-$abi/libmobe_tailcat_mobile.so"
    build_go "android-$abi" android "$goarch" c-shared "$cc" "$raw"
    build_go "android-$abi" android "$goarch" c-shared "$cc" "$stripped" "-s -w"
    assert_format "$stripped" "$expected"
    record_pair "android-$abi" "$raw" "$stripped"
}

build_android() {
    build_android_one arm64-v8a arm64 aarch64 "ELF 64-bit LSB shared object, ARM aarch64"
    build_android_one x86_64 amd64 x86_64 "ELF 64-bit LSB shared object, x86-64"
}

[[ "$MODE" == host || "$MODE" == ios || "$MODE" == android || "$MODE" == all ]] || \
    fail "usage: MOBE_MOBILE_OUT=<dir> $0 host|ios|android|all"
need "$GO_BIN"
need file
command -v shasum >/dev/null 2>&1 || command -v sha256sum >/dev/null 2>&1 || fail "missing required tool: shasum or sha256sum"
mkdir -p "$OUT"
: > "$OUT/artifacts.tsv"
: > "$OUT/formats.txt"
: > "$OUT/toolchains.txt"
verify_go
if [[ "$MODE" == host || "$MODE" == all ]]; then
    need "$CARGO_BIN"
    need "$RUSTC_BIN"
fi
case "$MODE" in
    host) build_host ;;
    ios) build_ios ;;
    android) build_android ;;
    all) build_host; build_ios; build_android ;;
esac
printf 'WP5 artifacts: %s\n' "$OUT/artifacts.tsv"
