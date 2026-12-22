#!/usr/bin/env bash
# Shared helpers of the U3 hosted-runner probe (slices/u3-runner-test.md).
# Decision record (file header; no other comments by repository rule):
# - Temporary signature test only. The one application is build P: the
#   unchanged product code, built on the runner and signed ad hoc. Nothing
#   here, and nothing this file calls, uses a signing key, a certificate, a
#   keychain or a Gatekeeper database. macOS itself is asked to refuse, never
#   told to accept.
# - The installed application is the real user-level path
#   <user home>/Applications/mobe.app, because the product accepts only that
#   path and /Applications/mobe.app as an update target. The runner account is
#   an administrator and /Applications is writable by it, but the user-level
#   path is the one an ordinary account can use.
# - The product reads its staging folder, receipt and log from the real user
#   home of the runner account: the application is started by `open` through
#   LaunchServices with an empty environment, so no other home can reach it
#   without MOBE_HOME, which switches the update off. The runner is discarded
#   after the job; this must never run on a machine that is kept.
# - Isolation of what the application starts therefore comes from launchd
#   (`launchctl setenv`), the only environment an `open`-started process
#   inherits here. MOBE_HOME and MOBE_SHELL_LAUNCHER are never set for it.
# - A verdict is one line `RESULT <case> <PASS|FAIL|UNKNOWN> <evidence>`.
#   Each case function returns 0 for PASS and 1 otherwise and never exits the
#   shell, so one case cannot hide another. A check that cannot be observed is
#   reported, never assumed.
# - The refusal time of Gatekeeper is read from the driver, which runs the
#   product's own identity check; this file starts no such tool itself.
# - Nothing here prints a name, an e-mail address, a token or a daemon log.
#   Evidence is verdict lines, version keys, timings, counts, file names and
#   screenshots of the application window. Failures that otherwise vanish get
#   their last 30 sanitized lines printed: remove both spellings of the home,
#   credential-shaped fields and link tokens, including inside long words.
# - "Byte-identical" is the digest of the whole bundle: every regular file's
#   bytes, every symbolic link's target and each entry's relative name and
#   kind, in one SHA-256. It is computed by the system Perl and its core
#   Digest::SHA in one process, because the bundle holds the expanded wheels
#   of the offline seed and starting one `shasum` per file measured 12 ms per
#   file on a development Mac (2000 files: 24 s), minutes per bundle and
#   several bundles per case. Permission bits and modification times are not
#   part of it: they are checked where they matter (unpack.sh) and the product
#   does not change them. The line starts with the number of entries, so a
#   bundle that is gone prints `absent` and can never equal a real digest.
# - "The GUI session loaded" is read from the product's own handoff
#   (`mobe gui --no-open` writes launch.url, the shell's webview opens it once
#   and the host then removes the file). The same file is also removed in two
#   other situations: when the grant expires, 60 seconds after launch.ready
#   appeared (DEFAULT_LAUNCH_TTL_MS), and when the host closes. So "the file
#   appeared and is gone" alone proves nothing. u3_session_wait tells the
#   three apart by time and by process: the file must be gone within 55
#   seconds of appearing (consumed, not expired: the 5 seconds cover the
#   one-second polling) and the GUI host process must still run (the shell
#   starts it as `-I -m mobe.cli gui --no-open --json --port 0 --stdin-stop`).
#   The seconds the file lived are printed as evidence with every verdict.
#   A slow machine that needs more than 55 seconds to open its session page
#   is reported as expired, which fails the case: that is the safe direction.
#   U3_GRANT_END names what ended the wait and is printed with every verdict:
#   consumed, expired, host-gone (the file was consumed but no GUI host
#   process is left), app-died (the application went away while the file was
#   there), app-died-before-handoff, app-never-started, app-wait-budget (the
#   file did not appear in time while the application ran) or none. The return
#   value is 0 for consumed and one distinct value per other end, so a case
#   never waits longer than the end of its application.
# - The staging and log paths come from the built bundles' CFBundleIdentifier,
#   which must match the checked-out desktop configuration before use. Validate
#   both copies before installing, staging, or opening either one. Appending
#   and removing a dot preserves trailing newlines for rejection; command
#   substitution alone would make those strings look like a valid ID.
# - This file is sourced by the case scripts. It uses only the bash 3.2 and
#   system tools of macOS.

U3_ROOT="${RUNNER_TEMP:?}/u3"
U3_INSTALLER="${U3_ROOT}/install.sh"
U3_EVIDENCE="${U3_ROOT}/evidence"
U3_HOME="${HOME:?}"
U3_APPS="${U3_HOME}/Applications"
U3_TARGET="${U3_APPS}/mobe.app"
U3_SUPPORT="${U3_HOME}/Library/Application Support"
U3_RECEIPT_DIR="${U3_HOME}/.config/mobe"
U3_RECEIPT="${U3_RECEIPT_DIR}/install.json"
U3_APP_HOME="${U3_HOME}/.mobe"
U3_LOCK_NAME=".mobe.app.install-lock"
U3_NEW_PREFIX=".mobe.app.new."
U3_OLD_PREFIX=".mobe.app.old."
U3_NOTE_NAME=".mobe.app.swapped.json"
U3_PREVIOUS_NOTE_NAME=".mobe.app.swapped.previous.json"
U3_GUI_DIR="${U3_APP_HOME}/state/gui/daemon"
U3_TRACK=internal
U3_TOOL_PYTHON=""
U3_START_BUDGET=540
U3_RESTART_BUDGET=200
U3_PAUSE_BUDGET=240
U3_STOP_BUDGET=40
U3_CASE_WINDOW=$(( 40 * 60 ))
U3_POINT_WORST=$(( U3_PAUSE_BUDGET + 60 + U3_START_BUDGET + 65 + U3_STOP_BUDGET + 60 + U3_RESTART_BUDGET + 65 + U3_STOP_BUDGET ))

u3_pass() { printf 'RESULT %s PASS %s\n' "$1" "$2"; return 0; }
u3_fail() { printf 'RESULT %s FAIL %s\n' "$1" "$2"; return 1; }
u3_unknown() { printf 'RESULT %s UNKNOWN %s\n' "$1" "$2"; return 1; }

u3_show_failure() {
    printf 'U3_DIAGNOSTIC %s last-30-lines\n' "$1" >&2
    LC_ALL=C /usr/bin/perl -pe '
        s/\Q$ENV{HOME}\E/~/g if $ENV{HOME};
        s/\Q$ENV{U3_HOME}\E/~/g if $ENV{U3_HOME};
        s/([A-Za-z0-9_]*(?:password|passwd|secret|credential|token|api[_-]?key|auth)[A-Za-z0-9_]*)([[:space:]]*[:=][[:space:]]*)(\S+)/$1$2<redacted>/ig;
        s/([?&][^&=[:space:]]*(?:token|key|sig|credential|auth)[^&=[:space:]]*=)[^&[:space:]]*/$1<redacted>/ig;
        s/([^[:space:]]+\@[^[:space:]]+)/<address-redacted>/g;
    ' "$2" | /usr/bin/tail -n 30 >&2
}

u3_target_is() { [ "$(u3_plist_key "$U3_TARGET" MobeReleaseVersion)" = "$1" ]; }

u3_json_value() {
    LC_ALL=C /usr/bin/sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" "$1" | /usr/bin/head -n 1
}

u3_tool_python() {
    local dir
    U3_TOOL_PYTHON=""
    [ -f "$U3_RECEIPT" ] || return 1
    dir=$(u3_json_value "$U3_RECEIPT" tool_dir)
    [ -n "$dir" ] && [ -x "$dir/mobe/bin/python" ] || return 1
    U3_TOOL_PYTHON="$dir/mobe/bin/python"
}

u3_cli() {
    u3_tool_python || return 1
    MOBE_HOME="$U3_APP_HOME" MOBE_NETWORK_ISOLATED=1 "$U3_TOOL_PYTHON" -I -B -m mobe.cli "$@" >/dev/null 2>&1
}

u3_receipt_matches() {
    local version=$1 track=$2
    [ "$(u3_json_value "$U3_RECEIPT" installed_version)" = "$version" ] &&
        [ "$(u3_json_value "$U3_RECEIPT" track)" = "$track" ]
}

u3_plist_key() {
    /usr/bin/plutil -extract "$2" raw -expect string -n -- "$1/Contents/Info.plist" 2>/dev/null
}

u3_read_bundle_id() {
    local id
    id=$(/usr/bin/plutil -extract "$2" raw -expect string -n -- "$1" 2>/dev/null && printf '.') || return 1
    id=${id%.}
    case "$id" in
        '' | *[!A-Za-z0-9.-]* | .* | *. | *..*) return 1 ;;
    esac
    printf '%s' "$id"
}

u3_config_bundle_id() {
    u3_read_bundle_id "${BASH_SOURCE[0]%/*}/../../../clients/native/src-tauri/tauri.conf.json" identifier
}

u3_bundle_paths() {
    local label=$1 expected actual app
    shift
    local problem='bundle ID missing, invalid, or different from desktop configuration'
    if [ "$#" -eq 0 ] || ! expected=$(u3_config_bundle_id); then
        u3_unknown "$label" "$problem"
        return 1
    fi
    for app in "$@"; do
        if ! actual=$(u3_read_bundle_id "$app/Contents/Info.plist" CFBundleIdentifier) || [ "$actual" != "$expected" ]; then
            u3_unknown "$label" "$problem"
            return 1
        fi
    done
    U3_STAGING_PARENT="$U3_SUPPORT/$actual"
    U3_STAGING="$U3_STAGING_PARENT/app-update"
    U3_LOG_DIR="$U3_HOME/Library/Logs/$actual"
    U3_LOG="$U3_LOG_DIR/launcher.log"
}

u3_fixture_paths() {
    u3_bundle_paths "$1" "$U3_ROOT/app-old/mobe.app" "$U3_ROOT/app-new/mobe.app"
}

u3_set_keys() {
    local app=$1 version=$2 commit=$3 track=$4
    /usr/bin/plutil -replace MobeReleaseVersion -string "$version" "$app/Contents/Info.plist" &&
        /usr/bin/plutil -replace MobeSourceCommit -string "$commit" "$app/Contents/Info.plist" &&
        /usr/bin/plutil -replace MobeTrack -string "$track" "$app/Contents/Info.plist"
}

u3_sign_adhoc() {
    local log="$U3_EVIDENCE/ad-hoc-sign.log"
    /bin/mkdir -p "$U3_EVIDENCE" || return 1
    /usr/bin/codesign --force --deep --sign - "$1" >"$log" 2>&1 &&
        /usr/bin/codesign --verify --deep --strict "$1" >>"$log" 2>&1 && return 0
    u3_show_failure ad-hoc-sign "$log"
    return 1
}

u3_write_pending() {
    local version=$1 commit=$2 track=$3 digest=$4
    /bin/mkdir -p "$U3_STAGING" &&
        /bin/chmod 700 "$U3_STAGING_PARENT" "$U3_STAGING" &&
        printf '{"schema":1,"version":"%s","sourceCommit":"%s","track":"%s","dmgSha256":"%s"}\n' \
            "$version" "$commit" "$track" "$digest" >"$U3_STAGING/pending.json"
}

u3_digest() { /usr/bin/shasum -a 256 "$1" | /usr/bin/awk '{print $1}'; }

u3_tree_digest() {
    [ -d "${1:?}" ] || { printf 'absent'; return 1; }
    /usr/bin/perl - "$1" <<'PL'
use strict;
use warnings;
use Digest::SHA;
my ($root) = @ARGV;
my @stack = ($root);
my @entries;
while (my $dir = pop @stack) {
    opendir(my $handle, $dir) or die "cannot read $dir";
    for my $name (sort readdir $handle) {
        next if $name eq '.' || $name eq '..';
        my $path = "$dir/$name";
        my $kind = !lstat($path) ? 'x' : -l _ ? 'l' : -f _ ? 'f' : -d _ ? 'd' : 'o';
        push @stack, $path if $kind eq 'd';
        push @entries, [$path, $kind] if $kind ne 'd';
    }
}
my $sha = Digest::SHA->new(256);
for my $entry (sort { $a->[0] cmp $b->[0] } @entries) {
    my ($path, $kind) = @$entry;
    $sha->add($kind . substr($path, length $root) . "\0");
    if ($kind eq 'f') {
        open(my $file, '<:raw', $path) or die "cannot read $path";
        $sha->addfile($file);
    } elsif ($kind eq 'l') {
        $sha->add(readlink $path);
    } else {
        die "unsupported entry";
    }
    $sha->add("\0");
}
print scalar(@entries), " ", $sha->hexdigest, "\n";
PL
}

u3_now() { LC_ALL=C /bin/date +%s; }

u3_clock() { LC_ALL=C /usr/bin/perl -MTime::HiRes=time -e 'printf "%s\n", time'; }

u3_wait_until() {
    local what=$1 timeout=$2 started now
    started=$(u3_now)
    while :; do
        if eval "$what"; then return 0; fi
        now=$(u3_now)
        [ "$((now - started))" -lt "$timeout" ] || return 1
        /bin/sleep 1
    done
}

u3_wait_until_fast() {
    local what=$1 timeout=$2 started
    started=$(u3_clock)
    while :; do
        if eval "$what"; then return 0; fi
        LC_ALL=C /usr/bin/awk -v now="$(u3_clock)" -v start="$started" -v limit="$timeout" \
            'BEGIN { exit !(now - start < limit) }' || return 1
        /bin/sleep 0.2
    done
}

u3_isolation_on() {
    local name value
    /bin/launchctl setenv MOBE_NETWORK_ISOLATED 1 || return 1
    /bin/launchctl setenv MOBE_USAGE_DISABLE 1 || return 1
    /bin/launchctl setenv MOBE_PEER_DISCOVERY 0 || return 1
    /bin/launchctl unsetenv MOBE_HOME || return 1
    /bin/launchctl unsetenv MOBE_SHELL_LAUNCHER || return 1
    /bin/launchctl unsetenv MOBE_SHELL_NO_SERVICE || return 1
    for name in MOBE_NETWORK_ISOLATED:1 MOBE_USAGE_DISABLE:1 MOBE_PEER_DISCOVERY:0 MOBE_HOME: MOBE_SHELL_LAUNCHER: MOBE_SHELL_NO_SERVICE:; do
        value="$(/bin/launchctl getenv "${name%%:*}")" || return 1
        [ "$value" = "${name#*:}" ] || return 1
    done
}

u3_isolation_off() {
    /bin/launchctl unsetenv MOBE_NETWORK_ISOLATED
    /bin/launchctl unsetenv MOBE_USAGE_DISABLE
    /bin/launchctl unsetenv MOBE_PEER_DISCOVERY
}

u3_list_dir() {
    local dir=$1
    [ -d "$dir" ] || { printf 'absent'; return; }
    ls -A "$dir" 2>/dev/null | tr '\n' ' ' | sed 's/ $//'
    [ -n "$(ls -A "$dir" 2>/dev/null)" ] || printf 'empty'
}

u3_app_pids() { /usr/bin/pgrep -f "^${U3_TARGET}/Contents/MacOS/" || true; }

u3_app_count() { u3_app_pids | /usr/bin/grep -c . || true; }

u3_hosted_only() {
    [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ] && [ -n "${RUNNER_TEMP:-}" ]
}

u3_gui_host_count() { /usr/bin/pgrep -f "mobe[.]cli gui --no-open" | /usr/bin/grep -c . || true; }

u3_session_wait() {
    local budget=$1 url="$U3_GUI_DIR/launch.url" seen
    U3_GRANT_SECONDS=""
    U3_GRANT_END=none
    u3_wait_until '[ "$(u3_app_count)" -ge 1 ]' 60 || { U3_GRANT_END=app-never-started; return 4; }
    u3_wait_until "[ -e '$url' ] || [ \"\$(u3_app_count)\" = 0 ]" "$budget" || { U3_GRANT_END=app-wait-budget; return 1; }
    [ -e "$url" ] || { U3_GRANT_END=app-died-before-handoff; return 1; }
    seen=$(u3_now)
    U3_GRANT_END=expired
    u3_wait_until "[ ! -e '$url' ] || [ \$(( \$(u3_now) - $seen )) -ge 55 ] || [ \"\$(u3_app_count)\" = 0 ]" 65 || return 2
    [ "$(u3_app_count)" -ge 1 ] || { U3_GRANT_END=app-died; return 5; }
    [ ! -e "$url" ] || return 2
    U3_GRANT_SECONDS=$(( $(u3_now) - seen ))
    U3_GRANT_END=consumed
    [ "$(u3_gui_host_count)" -ge 1 ] || { U3_GRANT_END=host-gone; return 3; }
    return 0
}

u3_grant_word() {
    if [ -n "$U3_GRANT_SECONDS" ]; then printf '%s-after-%ss' "$U3_GRANT_END" "$U3_GRANT_SECONDS"
    else printf '%s' "${U3_GRANT_END:-none}"; fi
}

u3_stop_app() {
    local pid
    for pid in $(u3_app_pids); do /bin/kill "$pid" 2>/dev/null || true; done
    u3_wait_until '[ "$(u3_app_count)" = 0 ]' 30
    for pid in $(u3_app_pids); do /bin/kill -9 "$pid" 2>/dev/null || true; done
    u3_wait_until '[ "$(u3_app_count)" = 0 ]' 10
}

u3_screenshot() {
    local out=$1
    /usr/sbin/screencapture -x -o "$out" 2>/dev/null || true
}
