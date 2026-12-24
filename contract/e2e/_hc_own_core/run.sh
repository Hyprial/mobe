#!/bin/bash
# Runs case.py in a sandbox without a network: mobe must leave the user's own hc alone. Linux x86_64 only.
#   bash contract/e2e/_hc_own_core/run.sh OLD_HC_ARCHIVE [RESULT_FOLDER]
# The checkout that holds this script is tested; it needs its own built .venv (native part included).
# OLD_HC_ARCHIVE is the released archive of hc 0.1.21, https://releases.herdr.dev/core/0.1.21/herdr-core-linux-x86_64.tar.gz
# It is not downloaded here. The pinned hc is taken from ~/.local/bin/hc and must be the version of hc-lock.json.
# The sandbox: loopback only, own process space (every process of the test ends with it), the real HOME, /run and /tmp
# are hidden, the checkout and Python are read-only. No model, no sign-in, no service, no download.
# Everything is written to a new folder below RESULT_FOLDER (default ~/wt/rr); its w/ part is deleted at the end,
# table.txt, gate.log and hc-calls.log stay. Its path must be short, because a socket path is limited to 107 bytes;
# inside the sandbox it is /p. Ends itself after 300 seconds. Exit code: the one of case.py, or 4 when nothing was started.
set -u
stop() { echo "STOPPED: $*"; exit 4; }
[ $# -ge 1 ] && [ $# -le 2 ] || stop "usage: bash run.sh OLD_HC_ARCHIVE [RESULT_FOLDER]"
OLD=$(readlink -f "$1"); BASE=${2:-$HOME/wt/rr}
OLDSUM=78424755c10a40dde38a0bdb55c20ac19706e9ae05ed68fc2acf1fcff0d941c1
HERE=$(cd "$(dirname "$0")" && pwd); TREE=$(cd "$HERE/../../.." && pwd)
[ "$(uname -sm)" = "Linux x86_64" ] || stop "Linux x86_64 only"
[ "$(id -u)" != 0 ] || stop "do not run as root"
[ -x "$TREE/.venv/bin/mobe" ] || stop "$TREE has no built .venv"
awk '{ exit !($1 > 20) }' /proc/loadavg && stop "load above 20"
[ "$(sha256sum "$OLD" | cut -d' ' -f1)" = "$OLDSUM" ] || stop "$OLD is not the archive of hc 0.1.21"
HC=$(readlink -f "$HOME/.local/bin/hc"); PY=$HOME/.local/share/uv/python
[ -x "$HC" ] && [ -x /usr/bin/bwrap ] && [ -x /usr/bin/python3 ] && [ -d "$PY" ] || stop "hc, bwrap or Python is missing"
WANT=$(sed -n 's/^  "version": "\(.*\)",$/\1/p' "$TREE/src/mobe/core/app/terminals/hc-lock.json")
[ "$(env -i PATH=/usr/bin:/bin "$HC" --version)" = "hc $WANT" ] || stop "hc on this machine is not the pinned version $WANT"

P=$BASE/hc-own-core-$(date +%m%d%H%M%S)
mkdir -p "$BASE" && mkdir -m 700 "$P" && mkdir -m 700 "$P/w" "$P/bin" "$P/old" "$P/new" || stop "folder $P"
cp "$HERE/case.py" "$HERE/gate.py" "$P/" && install -m 755 "$HERE/gate.py" "$P/bin/agy" || stop "copy"
install -m 700 "$HC" "$P/new/herdr-core" && tar -xzf "$OLD" -C "$P/old" herdr-core && chmod 700 "$P/old/herdr-core" || stop "hc"
printf '#!/bin/sh\nexec /usr/bin/sleep 3000\n' > "$P/agy-program" && chmod 700 "$P/agy-program" || stop "agy"
a=(--unshare-user --unshare-net --unshare-pid --unshare-ipc --die-with-parent --clearenv
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/sbin /sbin --symlink usr/lib /lib --symlink usr/lib64 /lib64
  --ro-bind /etc /etc --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run --tmpfs "$HOME")
for f in "$PY" "$TREE"; do a+=(--ro-bind "$f" "$f"); done
a+=(--bind "$P" /p --chdir /p --setenv HOME /p/w --setenv PATH /p/bin:/usr/bin:/bin --setenv LANG C.UTF-8
  --setenv TERM xterm-256color --setenv USER tester --setenv LOGNAME tester --setenv SHELL /bin/bash
  --setenv PYTHONDONTWRITEBYTECODE 1 --setenv MOBE_SERVICE_AUTOINSTALL 0 --setenv MOBE_NETWORK_ISOLATED 1)
{
  echo "== $(git -C "$TREE" rev-parse HEAD), hc 0.1.21 -> $WANT"
  t=$(date +%s)
  timeout -k 10 300 nice -n 10 /usr/bin/bwrap "${a[@]}" -- "$TREE/.venv/bin/python" -B /p/case.py \
    "$TREE" /p/old/herdr-core /p/new/herdr-core /p/w/r
  code=$?
  echo "== exit=$code (0 passed, 1 the user's hc was touched, 2 not measured, 3 refused, 124 time limit) $(( $(date +%s) - t )) s"
  echo "$code" > "$P/exit"
} 2>&1 | tee "$P/table.txt"
chmod -R u+w "${P:?}/w" && rm -rf "${P:?}/w"
echo "RESULTS IN $P"
exit "$(cat "$P/exit")"
