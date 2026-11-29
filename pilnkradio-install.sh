#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
#  pilnkradio-install.sh — turn a PiLNK node into a radio node
#
#  Enables the v1.3.0 "New-Voices" radio: builds the pilnkradio
#  engine + the REQUIRED rtl-sdr-blog driver fork, generates a
#  per-node config, installs the systemd/udev units and verifies
#  the result. Idempotent — safe to re-run.
#
#  Needs: a PiLNK node on v1.3.0+, a spare RTL-SDR dongle
#  (RTL-SDR Blog V4 recommended) + VHF airband antenna. The
#  build & selftest work with no dongle plugged in; the engine
#  then waits for one.
#
#  Run:   bash ~/pilnk/pilnkradio-install.sh
#  (or the tester one-liner: curl -s https://raw.githubusercontent.com/slingb1ade/PiLNK/main/pilnkradio-install.sh | bash)
# ─────────────────────────────────────────────────────────────
set -euo pipefail

GREEN='\033[0;32m'; CYAN='\033[0;36m'; YELLOW='\033[1;33m'; RED='\033[0;31m'
BOLD='\033[1m'; BLUE='\033[0;34m'; RESET='\033[0m'
ok()   { printf "${GREEN}✓ %s${RESET}\n" "$1"; }
info() { printf "${CYAN}→ %s${RESET}\n" "$1"; }
warn() { printf "${YELLOW}⚠ %s${RESET}\n" "$1"; }
err()  { printf "${RED}✗ %s${RESET}\n" "$1"; }
step() { CURRENT_STEP="$1"; _state running; printf "\n${BOLD}${BLUE}[ %s ]${RESET}\n" "$1"; }
die()  { LAST_ERR="$1"; err "$1"; exit 1; }

# ── Part B one-time self-install (spec 5.4) ─────────────────────────────────
# Run as root with no rootsync yet, this hands root its own signed copy: the
# rootsync beside this script installs itself, pins the release keys and starts
# its timer. It never syncs inline. Once rootsync exists this does nothing.
if [ "$(id -u)" = "${PILNK_ROOTSYNC_UID:-0}" ] && [ ! -x "${PILNK_ROOTSYNC_PREFIX:-}/usr/local/lib/pilnk/rootsync" ] \
   && [ -f "$(dirname "$0")/rootsync.sh" ]; then
    timeout 30 bash "$(dirname "$0")/rootsync.sh" --install-self || true
fi

# ── Part B: the PiLNK user's files, read as data only ────────
# Root runs this script from its own signed copy. The task file and
# config.json belong to the PiLNK user, so each is read the same careful way:
# a regular file (never a symlink or FIFO), small, inside a timeout, and never
# sourced or run. Anything else means the safe default.
#
# read_task_word PATH: "denoise" only for a file whose first line is exactly
# that word; "full" for anything else (missing, symlink, FIFO, > 64 bytes).
read_task_word() {
    local f="$1" n w
    if [ ! -f "$f" ] || [ -L "$f" ]; then echo full; return 0; fi
    n="$(stat -c %s -- "$f" 2>/dev/null || echo 999)"
    if ! [ "$n" -le 64 ] 2>/dev/null; then echo full; return 0; fi
    w="$(timeout 2 head -c 64 -- "$f" 2>/dev/null | head -n 1)" || w=""
    if [ "$w" = denoise ]; then echo denoise; else echo full; fi
}
# read_dash_port PATH: dashboard_port from config.json (1-65535), else 5000.
read_dash_port() {
    timeout 5 python3 -I -c '
import json, os, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
        raise ValueError("not a small regular file")
    data = os.read(fd, 65537)
    if len(data) > 65536:
        raise ValueError("too big")
    p = json.loads(data.decode("utf-8")).get("dashboard_port", 5000)
    if isinstance(p, bool):
        raise ValueError("not a port")
    p = int(p)
    print(p if 1 <= p <= 65535 else 5000)
except Exception:
    print(5000)
' "$1" 2>/dev/null || echo 5000
}

# ── Build outcome, recorded where the fleet can see it ───────
# Three fleet-wide killers of this build — the root guard, the hardcoded
# FORK_LIB path, and the `ls … | head` exit status — each hid for WEEKS for
# the same reason: a build that failed and a build that never ran leave
# identical evidence, which is none. This script has always known which of
# its eight steps it died on. It printed it to a journal nobody reads.
# Recording it makes "what is blocking the audio build?" one fleet_query
# instead of a fourth node-by-node investigation.
#
# NEVER allowed to fail. A state file that cannot be written must not abort
# an otherwise good install, so every write ends in `|| true`.
AUDIO_BUILD_STATE="${PILNKRADIO_STATE_FILE:-$HOME/pilnk/audio_build_state.json}"
CURRENT_STEP="0/8 starting"
LAST_ERR=""
# 21 Sep 2026: the step alone was not enough. Two nodes reported failed:2/8 on
# every release and we still could not say WHY without opening the node — the
# very problem this file was added to end. `detail` carries die()'s own words,
# so the ping can name the cause as well as the location. Mirrors the existing
# ota_last_result / ota_fail pair: a low-cardinality state plus a free-text
# reason that is empty unless something actually broke.
_state() {
    # Sanitise for JSON by hand — there is no jq on a fresh node. Remove only
    # the three characters that can break the document, flatten whitespace, and
    # cap the length so a runaway compiler error cannot bloat every ping.
    local d
    d="$(printf '%s' "${2:-}" | tr -d '\\"' | tr '\n\r\t' '   ' | cut -c1-200)"
    printf '{"step":"%s","result":"%s","detail":"%s","ts":%s}\n' \
        "$CURRENT_STEP" "$1" "$d" "$(date +%s)" > "$AUDIO_BUILD_STATE" 2>/dev/null || true
    chmod 644 "$AUDIO_BUILD_STATE" 2>/dev/null || true
}
# ONE exit trap, rather than a line inside die(): `set -e` can kill this
# script without ever reaching die() — which is exactly how killer #3 stayed
# silent. Trapping EXIT catches die(), a set -e death, and success alike.
_on_exit() {
    local rc=$?
    # A set -e death reaches here without ever passing through die(), so
    # LAST_ERR is empty in that case — the step still gets recorded, and an
    # empty detail is itself a signal that the script died without saying why.
    if [ "$rc" -eq 0 ]; then _state ok; else _state failed "$LAST_ERR"; fi
    return "$rc"
}

# >>> stuck-pkgs (#586, 11 Nov 2026) — keep byte-identical in pilnkradio-install.sh and datalink-install.sh
# Names the package(s) dpkg could not finish, so a failed apt install says WHICH
# one. A package left half-installed by something else (an old tutorial, another
# feeder) makes every later `apt-get install` fail with only "dpkg returned an
# error code (1)" — JMK, 11 Nov 2026: dump1090-mutability. $1 = apt's output.
# Prints "pkg" or "pkg1, pkg2" (max 3), or nothing. Read-only, and never fails:
# it runs on the way to die(). apt's own "Errors were encountered while
# processing:" list first (English); if that names nothing and apt's error is
# about dpkg, `dpkg --audit` (any language: its package lines are indented).
# A held dpkg lock (another apt running) is NOT a stuck package: those lines
# name /var/lib/dpkg/lock* in every language, so they never trigger the audit.
# Every awk reads to EOF, so nothing upstream can SIGPIPE (killer #4).
_stuck_pkgs() {
    local out="${1:-}" names=""
    names="$(printf '%s\n' "$out" | awk '
        /^Errors were encountered while processing:/ { grab = 1; next }
        grab && /^ [^ ]/ { print $1; next }
        { grab = 0 }
        /^dpkg: error processing package / { print $5 }')" || names=""
    if [ -z "$names" ] && printf '%s\n' "$out" | awk '/^E:.*dpkg/ && !/dpkg\/lock/ { f = 1 } END { exit !f }'; then
        names="$(dpkg --audit 2>/dev/null | awk '/^ [a-z0-9]/ { print $1 }')" || true
    fi
    printf '%s\n' "$names" | awk '
        { sub(/:.*/, "", $1) }
        $1 ~ /^[a-z0-9][a-z0-9+.-]+$/ && !seen[$1]++ && n < 3 { sep = n++ ? ", " : ""; out = out sep $1 }
        END { print out }' || true
}
# <<< stuck-pkgs

# ── PiLNK OS build card (Task 13 review C1) ──────────────────
# Root's own copy is held on the build card (state/image-hold beside root's
# build area): a root build there is an image build. Build the engine and
# denoise only; no config, no udev rule, not enabled. First boot writes those.
if [ -n "${PILNK_ROOT_BUILD:-}" ] && [ -f "$(dirname "$PILNK_ROOT_BUILD")/state/image-hold" ]; then
    PILNKRADIO_SKIP_CONFIG=1
fi

# ── Denoise-only run (4 Oct 2026) ───────────────────────────
# update.sh asks for this when the engine is fine but the live-denoise files
# are missing or out of date: it writes "denoise" to the task file and starts
# pilnk-audio-build. Install those files and stop — no compile, and the engine
# build state above is left exactly as it was (hence BEFORE the EXIT trap).
AUDIO_TASK_FILE="${PILNK_AUDIO_TASK_FILE:-$HOME/pilnk/.audio_build_task}"
if [ -n "${PILNKRADIO_NONINTERACTIVE:-}" ] && [ "$(read_task_word "$AUDIO_TASK_FILE")" = denoise ]; then
    if [ -n "${PILNK_ROOT_BUILD:-}" ]; then
        # Part B: the task file is the user's, so root never deletes it. A
        # request is acted on once: its fingerprint is kept in root's own state.
        TASK_SEEN="$(dirname "$AUDIO_BUILD_STATE")/audio_task_seen"
        TASK_FP="$(stat -c '%d:%i:%y:%s' -- "$AUDIO_TASK_FILE" 2>/dev/null || true)"
        if [ -n "$TASK_FP" ] && [ "$TASK_FP" != "$(head -c 200 "$TASK_SEEN" 2>/dev/null || true)" ]; then
            printf '%s' "$TASK_FP" > "$TASK_SEEN" 2>/dev/null || true
            exec bash "$(dirname "$0")/denoise-install.sh"
        fi
    else
        rm -f "$AUDIO_TASK_FILE"
        exec bash "$(dirname "$0")/denoise-install.sh"
    fi
fi
# powerfloor v1 — aircraft-only boards never build the engine. Gated HERE as well as in update.sh
# because the OTA that delivers this gate runs the OLD update.sh, whose step 3.6 starts
# pilnk-audio-build — and that unit runs this file from the NEW tree. After the denoise-only
# branch (a Pi 3 that already has an engine keeps its denoise updates) and before the EXIT trap
# (the build state is left exactly as it was). No hwtier.sh beside us (curl | bash) = old behaviour.
if [ -f "$(dirname "$0")/hwtier.sh" ]; then
    PF_RC=0
    PF_LINE="$(bash "$(dirname "$0")/hwtier.sh" --audio-ok 2>/dev/null)" || PF_RC=$?
    if [ "$PF_RC" -eq 3 ]; then
        warn "$PF_LINE"
        info "Skipped: no ATC audio engine is built on this board."
        exit 0
    fi
fi
trap _on_exit EXIT

# prompts must survive `curl | bash` (stdin is the pipe) — read from the terminal
TTY=/dev/tty
[ -r "$TTY" ] || TTY=/dev/stdin

# Root guard — but NOT for the OTA path. pilnk-audio-build.service runs this
# script as root (deliberately: apt, make install, /etc writes) with
# PILNKRADIO_NONINTERACTIVE=1 set. From 1.3.4 to 1.3.8 this guard killed every
# OTA build in under a second, before step 1 — nine nodes reported
# engine_absent and the only "ready" nodes were hand-installed. The guard is
# for a HUMAN typing `sudo bash pilnkradio-install.sh`, where $HOME would be
# /root and the source lookup breaks; the service sets HOME explicitly, so
# root is safe there.
if [ "$(id -u)" -eq 0 ] && [ -z "${PILNKRADIO_NONINTERACTIVE:-}" ]; then
    die "Run as a normal user, not root (sudo is used where needed)."
fi
command -v sudo >/dev/null || die "sudo is required."

J=$(nproc 2>/dev/null || echo 2)

# ── PILNKRADIO_CONFIG_ONLY=1 (first-boot receiver binding) ──
# Skips steps 1-5 (source lookup, deps, rtl-sdr-blog fork, build, selftest,
# install): no compile, no network. Runs from the serial check on (config,
# udev, service). The engine binary must already be installed (the image
# bakes it); SRC is this checkout so step 7/8 can copy the unit + udev rule.
if [ -n "${PILNKRADIO_CONFIG_ONLY:-}" ]; then
    SRC="$(cd "$(dirname "$0")" && pwd)"
else
# ── [1/8] locate pilnkradio source ─────────────────────────
step "1/8 locate pilnkradio source"
if [ -n "${PILNK_ROOT_BUILD:-}" ]; then
    # Part B: root builds only what is in its own signed copy, which is this
    # script's folder. No other source, and no fallback clone of main.
    SRC="$(cd "$(dirname "$0")" && pwd)"
    if [ ! -f "$SRC/pilnkradio/main.cpp" ]; then
        CURRENT_STEP="source"
        die "pilnkradio source not found beside this script ($SRC)"
    fi
else
SRC="$HOME/pilnk"
if [ ! -f "$SRC/pilnkradio/main.cpp" ]; then
    warn "~/pilnk has no pilnkradio/ source (node not on v1.3.0+ yet?)"
    info "fetching it from GitHub main instead"
    SRC=$(mktemp -d /tmp/pilnk-src.XXXXXX)
    git clone --depth 1 --branch main https://github.com/slingb1ade/PiLNK "$SRC" \
        || die "clone failed — update the node to v1.3.0+ and re-run"
fi
fi
[ -f "$SRC/pilnkradio/main.cpp" ] || die "pilnkradio source not found in $SRC"
ok "source: $SRC/pilnkradio"

# ── [2/8] build dependencies ───────────────────────────────
step "2/8 build dependencies"
info "updating package lists (can take a minute or two on a fresh node)…"
# ⚠ `apt-get update` exits NON-ZERO if ANY configured source fails — one stale
# third-party repo, an expired signing key, a single unreachable mirror. Under
# `set -e` that aborted the entire install HERE, at step 2/8, before
# `apt-get install` was ever attempted — on nodes where every package needed
# was ALREADY INSTALLED and the install would have been a no-op.
# adsb-pi and SUFFOLK1 have failed at this step on every release; both are
# ADS-B boxes likely carrying a FlightAware/PiAware source alongside Debian's.
# Same class as killer #4 at [4/8]: a non-zero exit that does not mean what
# the script assumed. `update` is ADVISORY. `install` is the gate — let it
# decide, and if the packages really are unavailable it will say so itself.
sudo apt-get update -qq \
    || warn "apt-get update reported errors — continuing; a single bad repo must not block packages that are already present"
info "installing build tools…"
# Capture apt's own words. "failed at 2/8" is a LOCATION; this is a CAUSE.
# NOTE no `head`/`grep -q` in these pipelines — see killer #4. `tail` and a
# bare `grep` both read to EOF, so neither can SIGPIPE the producer.
if ! APT_OUT="$(sudo apt-get install -y build-essential cmake git pkg-config \
        libusb-1.0-0-dev libfftw3-dev curl 2>&1)"; then
    printf '%s\n' "$APT_OUT" | tail -8
    APT_ERR="$(printf '%s\n' "$APT_OUT" | grep -E '^E:' || true)"
    # #586: name the package dpkg is stuck on — FIRST in the detail, so it
    # survives the 200-char cap here and pilnk.io's 60-byte cut (node.php keeps
    # only the first 60 bytes of audio_build_err when a node's features JSON
    # passes 500 chars), however much apt says after it.
    STUCK="$(_stuck_pkgs "$APT_OUT")"
    if [ -n "$STUCK" ]; then
        case "$STUCK" in *,*) STUCK_LBL="stuck packages" ;; *) STUCK_LBL="stuck package" ;; esac
        warn "apt can't install anything until dpkg finishes setting up: $STUCK"
        warn "See it with: sudo dpkg --audit  (PiLNK won't remove another program's package for you)"
        die "$STUCK_LBL: $STUCK — build dependencies failed — apt: ${APT_ERR:-see journalctl -u pilnk-audio-build}"
    fi
    die "build dependencies failed — apt: ${APT_ERR:-see journalctl -u pilnk-audio-build}"
fi
ok "deps installed"

# ── [3/8] rtl-sdr-blog driver fork (THE deaf-V4 lesson) ────
# The RTL-SDR Blog V4 REQUIRES this fork. With stock librtlsdr the node
# "works" but is ~10 dB deaf with no error anywhere. Never skip this.
step "3/8 rtl-sdr-blog driver fork (~3-5 min on a Pi 4 — compile output below)"
# The fork is pinned (Part B): pilnkradio/rtl-sdr-blog.commit in this release
# names the one upstream commit we build, checked after the fetch, instead of
# whatever upstream has today. A bump is a one-line change in a release.
rtlsdr_pinned() {  # DIR
    local d="$1" pin head
    pin="$(head -c 64 "$SRC/pilnkradio/rtl-sdr-blog.commit" 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ ! $pin =~ ^[0-9a-f]{40}$ ]]; then
        CURRENT_STEP="rtlsdr"; die "rtl-sdr-blog pin missing or not a commit (pilnkradio/rtl-sdr-blog.commit)"
    fi
    _rg() { git -c core.hooksPath=/dev/null -c core.fsmonitor= -C "$d" "$@"; }
    [ -d "$d/.git" ] || git -c core.hooksPath=/dev/null init -q "$d" || die "git init $d failed"
    _rg remote remove origin >/dev/null 2>&1 || true
    _rg remote add origin https://github.com/rtlsdrblog/rtl-sdr-blog || die "git remote add failed in $d"
    _rg fetch -q --depth 1 origin "$pin" || { CURRENT_STEP="rtlsdr"; die "could not fetch rtl-sdr-blog $pin"; }
    _rg checkout -q --force --detach "$pin" || { CURRENT_STEP="rtlsdr"; die "could not check out rtl-sdr-blog $pin"; }
    head="$(_rg rev-parse HEAD 2>/dev/null || true)"
    if [ "$head" != "$pin" ]; then
        CURRENT_STEP="rtlsdr"; die "rtl-sdr-blog is at ${head:-nothing}, not the pinned $pin"
    fi
    ok "rtl-sdr-blog at the pinned commit ${pin:0:12}"
}
if [ -n "${PILNK_ROOT_BUILD:-}" ]; then
    # Part B: root's own build area. Nothing in the user's home.
    RTL_DIR="$PILNK_ROOT_BUILD/rtl-sdr-blog"
else
    RTL_DIR="$HOME/rtl-sdr-blog"
fi
mkdir -p "$RTL_DIR"
# When the OTA build (root) meets a checkout owned by the node's user, git
# 2.30.3+ refuses: "detected dubious ownership". The fork's CMakeLists runs
# `git describe` for its version, the refusal empties it, and cmake dies with
# the misleading "No VERSION specified for WRITE_BASIC_CONFIG_VERSION_FILE".
# That was the SECOND silent killer of the fleet audio build (the root guard
# above was the first — v1.3.9). Normalise ownership to the builder; the
# systemd unit chowns the tree back to the user afterwards whatever happens.
# chown (not `git config --global safe.directory`) because HOME here is the
# USER'S home — a global write as root would root-own their ~/.gitconfig.
# (Root-build mode needs none of this: root's build area is root's own.)
if [ -z "${PILNK_ROOT_BUILD:-}" ] && [ "$(id -u)" -eq 0 ]; then
    chown -R root:root "$RTL_DIR"
fi
rtlsdr_pinned "$RTL_DIR"
cmake -B "$RTL_DIR/build" "$RTL_DIR" \
    -DINSTALL_UDEV_RULES=ON -DDETACH_KERNEL_DRIVER=ON
make -C "$RTL_DIR/build" -j"$J"
sudo make -C "$RTL_DIR/build" install
sudo ldconfig
echo 'blacklist dvb_usb_rtl28xxu' | sudo tee /etc/modprobe.d/blacklist-rtl.conf >/dev/null
# WHERE under /usr/local the fork lands depends on the distro's multiarch
# layout, not on whether the install worked. 64-bit Raspberry Pi OS puts it in
# /usr/local/lib/. A 32-bit (armhf) image — which is what the PiAware SD-card
# image is — has cmake install to /usr/local/lib/arm-linux-gnueabihf/ instead.
# Hardcoding the flat path aborted a perfectly good install with
# "fork install missing /usr/local/lib/librtlsdr.so" while the library sat one
# directory deeper. What matters is the /usr/local PREFIX (fork) versus
# /lib or /usr/lib (stock, ~10 dB deaf) — never the exact subdirectory.
# NOT `ls pattern1 pattern2 | head`: when either glob has no match (64-bit has
# no multiarch subdir; 32-bit has no flat file — i.e. ALWAYS), ls exits 2 even
# while listing the one it found. Under set -euo pipefail that status survives
# head, becomes the assignment's status, and set -e kills the script right here
# — silently, before die() can even print. That was the THIRD killer of the
# fleet audio build (v1.3.13), introduced by the v1.3.3 rewrite of this very
# check. A [ -e ] test per candidate asks the real question with no exit-status
# side channel.
FORK_LIB=""
for _cand in /usr/local/lib/librtlsdr.so /usr/local/lib/*/librtlsdr.so; do
    if [ -e "$_cand" ]; then FORK_LIB="$_cand"; break; fi
done
[ -n "$FORK_LIB" ] || die "fork install missing — no librtlsdr.so found under /usr/local/lib"
ok "driver fork installed to $(dirname "$FORK_LIB")"

# ── [4/8] build pilnkradio ─────────────────────────────────
step "4/8 build pilnkradio (~1-2 min)"
if [ -n "${PILNK_ROOT_BUILD:-}" ]; then
    # Part B: out-of-source, in root's build area; the signed copy stays as signed.
    ENG_BUILD="$PILNK_ROOT_BUILD/pilnkradio"
    cmake -S "$SRC/pilnkradio" -B "$ENG_BUILD" -DRTLSDR_PREFIX=/usr/local
else
    ENG_BUILD="$SRC/pilnkradio/build"
    cmake -B "$ENG_BUILD" "$SRC/pilnkradio" -DRTLSDR_PREFIX=/usr/local
fi
make -C "$ENG_BUILD" -j"$J"
# hard gate: the binary must link the fork, not stock librtlsdr.
# Matches an optional multiarch subdirectory (see the note at [3/8]). The
# /usr/local prefix is what distinguishes fork from stock — stock lives at
# /lib/... or /usr/lib/..., neither of which can match this pattern.
# ⚠ KILLER #4, found 20 Sep 2026 on EpsomPi — DO NOT reintroduce the pipeline.
# This was `ldd ... | grep -qE ...`. `grep -q` exits the instant it matches;
# ldd is still writing, gets SIGPIPE, and exits 141. Under `set -o pipefail`
# the PIPELINE inherits 141, so `if !` turns a SUCCESSFUL MATCH into an abort:
#     "binary linked STOCK librtlsdr — Aborting"
# on a binary that was linked to the fork perfectly well.
# It is a RACE, so it is intermittent and machine-dependent — which is exactly
# why "some nodes build and some do not" resisted diagnosis for so long.
# Measured: reproduces reliably once the producer emits ~30 lines, which is
# ordinary ldd output. Five lines passes. That is the whole margin.
# This is the SAME trap as killer #3 (`ls … | head`) documented at [3/8], a few
# lines above. The lesson was written down and the shape survived anyway.
# So: capture ONCE, then test a variable. No pipeline, no exit status to lose.
LDD_OUT="$(ldd "$ENG_BUILD/pilnkradio" 2>/dev/null || true)"
if [[ ! "$LDD_OUT" =~ /usr/local/lib(/[^/]+)?/librtlsdr ]]; then
    printf '%s\n' "$LDD_OUT" | grep rtlsdr || true
    die "binary linked STOCK librtlsdr — node would be ~10 dB deaf. Aborting."
fi
ok "built and linked against the fork"

# ── [5/8] DSP selftest (no antenna needed) ─────────────────
step "5/8 DSP selftest"
"$ENG_BUILD/pilnkradio" --selftest || die "selftest FAILED — do not deploy this build"
ok "selftest PASS"
sudo make -C "$ENG_BUILD" install >/dev/null
ok "installed /usr/local/bin/pilnkradio"

fi  # PILNKRADIO_CONFIG_ONLY

# ── [6/8] dongle serial ────────────────────────────────────
step "6/8 radio dongle"
# every RTL2832/2838 on the bus: "serial<TAB>product"
mapfile -t ALL < <(
    for d in /sys/bus/usb/devices/*/idVendor; do
        dir=${d%/idVendor}
        [ "$(cat "$d" 2>/dev/null)" = "0bda" ] || continue
        case "$(cat "$dir/idProduct" 2>/dev/null)" in 2838|2832) ;; *) continue ;; esac
        printf '%s\t%s\n' "$(cat "$dir/serial" 2>/dev/null || echo '?')" \
                          "$(cat "$dir/product" 2>/dev/null || echo '?')"
    done)
# serials the ADS-B decoder side already claims (best effort)
CLAIMED=$(cat /etc/default/dump1090-fa /etc/default/readsb 2>/dev/null \
          | grep -oE '00[0-9]{6}' | sort -u || true)
CANDIDATES=()
for line in "${ALL[@]:-}"; do
    [ -n "$line" ] || continue
    s=${line%%$'\t'*}; p=${line#*$'\t'}
    if echo "$CLAIMED" | grep -qx "$s"; then
        info "dongle $s ($p) — claimed by the ADS-B decoder, skipping"
    else
        CANDIDATES+=("$s"); info "dongle $s ($p) — available"
    fi
done
DUPES=$(printf '%s\n' "${ALL[@]:-}" | cut -f1 | sort | uniq -d)
if [ -n "$DUPES" ]; then
    warn "TWO dongles share serial(s): $DUPES — the engine pins by serial and cannot tell them apart."
    warn "Fix: unplug the ADS-B dongle, then:  rtl_eeprom -s 00000002   (re-serialize the radio dongle), replug, re-run."
fi
# auto-pick is only safe when the decoder's dongle was positively excluded
# (or no decoder runs here) — otherwise the "available" one may be the
# decoder's own stick published via --device-index instead of a serial.
DECODER_ACTIVE=$(systemctl is-active dump1090-fa readsb 2>/dev/null | grep -cx active || true)

# #101: on the PiAware image (and any decoder whose serial is not in /etc/default),
# CLAIMED comes back EMPTY, so the decoder's OWN dongle appears "available" and a
# serial pinned to it can only crash-loop against the decoder. If a decoder is
# active but we could NOT read its serial, we cannot prove any present dongle is
# free — drop them all as candidates rather than risk picking the decoder's stick.
if [ "$DECODER_ACTIVE" -gt 0 ] && [ -z "$CLAIMED" ] && [ ${#CANDIDATES[@]} -gt 0 ]; then
    warn "a decoder is active but its dongle serial could not be read (PiAware-style image?) —"
    warn "not auto-picking a dongle on the bus; pinning the radio to the decoder's stick is the crash-loop MME1 hit."
    CANDIDATES=()
fi

# A placeholder serial the engine WAITS for — chosen NOT to match any dongle on the
# bus right now, so it can never collide with the decoder's stick. MME1's decoder
# held 00000002; writing that literal pinned the radio to it -> crash-loop. (#101)
_present_serials="$(printf '%s\n' "${ALL[@]:-}" | cut -f1 || true)"
WAIT_SERIAL=00000002
for _c in 00000002 00000009 00000042 00000077 00000099; do
    case $'\n'"$_present_serials"$'\n' in
        *$'\n'"$_c"$'\n'*) ;;
        *) WAIT_SERIAL="$_c"; break ;;
    esac
done

SERIAL=""
# PILNKRADIO_SERIAL / PILNKRADIO_NONINTERACTIVE let this run unattended, which
# is how the OTA and install.sh now call it. A human running it by hand gets
# exactly the prompts they always did.
# Part B (Task 13 review I3): root builds from its own unit, which cannot carry
# the serial install.sh chose. That choice is in the PiLNK config as vhf_serial;
# read it as data (a regular file, serial shape only), never sourced.
APP_SERIAL=""
if [ -z "${PILNKRADIO_SERIAL:-}" ] && [ -n "${PILNK_ROOT_BUILD:-}" ]; then
    APP_SERIAL="$(timeout 5 python3 -I -c '
import json, os, re, stat, sys
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode) and st.st_size <= 65536:
        v = json.loads(os.read(fd, 65537).decode("utf-8")).get("vhf_serial", "")
        if isinstance(v, str) and re.fullmatch(r"[0-9A-Za-z]{1,16}", v):
            print(v)
except Exception:
    pass
' "${PILNK_APP_DIR:-$HOME/pilnk}/config.json" 2>/dev/null)"
fi
if [ -n "${PILNKRADIO_SERIAL:-}" ]; then
    SERIAL="$PILNKRADIO_SERIAL"
    ok "radio dongle: $SERIAL (from environment)"
elif [ -n "$APP_SERIAL" ]; then
    SERIAL="$APP_SERIAL"
    ok "radio dongle: $SERIAL (from the PiLNK config)"
elif [ ${#CANDIDATES[@]} -eq 1 ] && [ -z "$DUPES" ] \
   && { [ "$DECODER_ACTIVE" -eq 0 ] || [ -n "$CLAIMED" ]; }; then
    SERIAL="${CANDIDATES[0]}"
    ok "radio dongle: $SERIAL"
elif [ -n "${PILNKRADIO_NONINTERACTIVE:-}" ]; then
    # Unattended with nothing to go on. Install anyway and let the engine wait:
    # it exits and retries every 5s until a matching dongle appears, and the
    # udev rule wakes it the moment one is plugged in. A node with no radio
    # dongle today should still be ready the day its owner buys one.
    SERIAL="${CANDIDATES[0]:-$WAIT_SERIAL}"
    info "unattended: engine will wait for serial $SERIAL (retries every 5s until it appears)"
else
    # How many RTL dongles are on the bus at all, whoever is holding them.
    TOTAL=0
    for line in "${ALL[@]:-}"; do [ -n "$line" ] && TOTAL=$((TOTAL+1)); done

    # MME1, 16 Sep 2026: one dongle VISIBLE on the bus with a decoder running on
    # it. The script had every fact it needed to explain that and instead asked
    # him to pick a serial, wrote a config that could only crash-loop, and left
    # the dashboard saying "Radio Off" with no reason given anywhere.
    #
    # Second lesson, same thread, and the more important one: he actually HAD a
    # second dongle plugged in. It was not enumerating because a Pi 5 on an
    # undersized supply cuts USB current. "Not on the bus" therefore has two
    # quite different causes — not owned, or not powered — and telling someone
    # to buy hardware they already own is its own kind of wrong. Cover both.
    if [ "$TOTAL" -le 1 ] && [ "$DECODER_ACTIVE" -gt 0 ]; then
        warn "Only $TOTAL RTL-SDR dongle(s) visible on the USB bus, and an ADS-B"
        warn "decoder is already using one of them."
        warn "ADS-B and ATC airband CANNOT share a dongle. An RTL-SDR has a single"
        warn "tuner: 1090 MHz for ADS-B, or 118-137 MHz for the airband, never both,"
        warn "and dump1090/readsb holds the device exclusively while it runs. The"
        warn "radio needs a second dongle of its own — an airband ANTENNA is not a"
        warn "second RECEIVER."
        warn "IF YOU HAVE ALREADY PLUGGED IN A SECOND DONGLE and it is not listed"
        warn "above, the cause is almost certainly POWER rather than a fault. A Pi 5"
        warn "on an undersized supply quietly cuts USB current and the second dongle"
        warn "never enumerates. Use the official 27W USB-C supply, and if you add a"
        warn "hub make sure it is externally powered, not bus-powered."
        warn "Either way you can finish this install now. The engine waits for its"
        warn "dongle and starts by itself the moment one appears — nothing to re-run."
    fi

    if [ ${#CANDIDATES[@]} -ge 1 ] && [ "$DECODER_ACTIVE" -gt 0 ] && [ -z "$CLAIMED" ] && [ "$TOTAL" -gt 1 ]; then
        warn "an ADS-B decoder is running but its dongle couldn't be identified —"
        warn "confirm which serial is the RADIO dongle (do NOT pick the decoder's)"
    fi
    [ ${#CANDIDATES[@]} -eq 0 ] && warn "no free RTL-SDR dongle found — you can finish now and plug it in later"

    # Offer a real free candidate as the default only when one plausibly exists:
    # more than one dongle present, or no decoder competing for it. Otherwise
    # 00000002, the placeholder meaning "wait for the dongle I have yet to buy",
    # which is the honest answer for a single-dongle node.
    if [ ${#CANDIDATES[@]} -ge 1 ] && { [ "$TOTAL" -gt 1 ] || [ "$DECODER_ACTIVE" -eq 0 ]; }; then
        DEFSER="${CANDIDATES[0]}"
    else
        DEFSER="$WAIT_SERIAL"
    fi
    printf "Radio dongle serial [default %s]: " "$DEFSER" > "$TTY"
    read -r SERIAL < "$TTY" || true
    SERIAL=${SERIAL:-$DEFSER}

    # Never write a serial without saying whether that dongle is actually here.
    # A config pinned to a dongle that is not on the bus can only crash-loop,
    # and "Radio Off" on the dashboard does not explain itself.
    # Same SIGPIPE-under-pipefail trap as the ldd gate at [4/8]: `cut` can be
    # killed the moment `grep -q` matches, and pipefail hands that 141 to the
    # `if`. A FALSE NEGATIVE here tells an operator their dongle is missing
    # when it is plugged in. Capture once, match on the variable.
    SERIALS_NOW="$(printf '%s\n' "${ALL[@]:-}" | cut -f1 || true)"
    if [[ $'\n'"$SERIALS_NOW"$'\n' == *$'\n'"$SERIAL"$'\n'* ]]; then
        ok "serial $SERIAL is plugged in now — the engine will use it"
    else
        warn "serial $SERIAL is NOT among the dongles currently plugged in:"
        if [ "$TOTAL" -eq 0 ]; then
            warn "    (none found)"
        else
            printf '%s\n' "${ALL[@]:-}" | while IFS=$'\t' read -r s p; do
                [ -n "$s" ] && warn "    $s  $p"
            done
        fi
        warn "The engine will exit and retry every 5 s until it appears. That is"
        warn "correct if the dongle is simply not plugged in yet, and a typo if it is."
    fi
    info "engine will wait for serial $SERIAL (exits+retries every 5 s until it appears)"
fi

# ── [7/8] per-node config ──────────────────────────────────
step "7/8 config"
CFG=/etc/pilnkradio/config.json
# PILNKRADIO_SKIP_CONFIG=1 (sterile image build): the engine and denoise are
# built but no per-node config is written; first boot writes it (CONFIG_ONLY).
if [ -n "${PILNKRADIO_SKIP_CONFIG:-}" ]; then
    info "image build: config step skipped (first boot writes $CFG)"
elif [ -f "$CFG" ]; then
    ok "existing $CFG kept (delete it and re-run to regenerate)"
else
    FREQ=""
    # PILNKRADIO_FREQ for unattended installs. The default here is deliberately
    # 121.500 — the international VHF emergency frequency, which is valid in
    # every country. The interactive default (124.300) is an Auckland tower
    # frequency: correct for the person who wrote this, wrong for a node in
    # France or Kansas. An unattended fleet-wide install must not tune twelve
    # countries to one city's tower. Owners retune in the SDR Audio tab.
    if [ -n "${PILNKRADIO_FREQ:-}" ]; then
        FREQ="$PILNKRADIO_FREQ"
        ok "frequency: ${FREQ} MHz (from environment)"
    elif [ -n "${PILNKRADIO_NONINTERACTIVE:-}" ]; then
        FREQ="121.500"
        info "unattended: defaulting to ${FREQ} MHz (international emergency) — retune in the dashboard"
    fi
    while [ -z "$FREQ" ]; do
        printf "Local airband frequency to monitor, MHz [default 124.300]: " > "$TTY"
        read -r FREQ < "$TTY" || true
        FREQ=${FREQ:-124.300}
        case "$FREQ" in
            11[89].*|12[0-9].*|13[0-6].*|118|119|12[0-9]|13[0-6]) ;;
            *) warn "airband is 118–137 MHz — got '$FREQ'"; FREQ="" ;;
        esac
    done
    HZ=$(awk -v m="$FREQ" 'BEGIN{printf "%.1f", m*1e6}')
    # dashboard origins allowed to control the radio (audit M3 gate);
    # no-Origin (curl) and localhost are always allowed by the daemon itself
    # #100: the dashboard port is NOT always 5000. It moved into config.json in
    # v1.3.2 (so the updater can't reset it), and a PiAware image pushes PiLNK to
    # 5001+. Hardcoding 5000 here installs a radio engine whose CORS allowlist
    # rejects its own dashboard's control requests. Read the real port (default 5000).
    # Read as data only (read_dash_port above); the app folder comes from the
    # unit (PILNK_APP_DIR) when root builds from its signed copy.
    DASH_PORT="$(read_dash_port "${PILNK_APP_DIR:-$HOME/pilnk}/config.json")"
    case "$DASH_PORT" in ''|*[!0-9]*) DASH_PORT=5000 ;; esac
    ORIGINS="\"http://localhost:$DASH_PORT\""
    for ip in $(hostname -I 2>/dev/null); do
        case "$ip" in
            *:*) ;;
            100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) ;;   # Tailscale (100.64/10) out: the radio is node-local (AJ, 1 Nov)
            *) ORIGINS="$ORIGINS, \"http://$ip:$DASH_PORT\"" ;;
        esac
    done
    HN=$(hostname 2>/dev/null || true)
    [ -n "$HN" ] && ORIGINS="$ORIGINS, \"http://$HN:$DASH_PORT\", \"http://$HN.local:$DASH_PORT\""
    sudo mkdir -p /etc/pilnkradio
    sudo tee "$CFG" >/dev/null <<EOF
{
    "serial": "$SERIAL",
    "ppm": 0,
    "vfoHz": $HZ,
    "mode": "AM",
    "bandwidthHz": 8000.0,
    "gainIndex": 21,
    "agc": false,
    "squelchEnabled": false,
    "squelchLevel": -50.0,
    "playing": false,
    "port": 5656,
    "allowedOrigins": [$ORIGINS],
    "token": ""
}
EOF
    ok "$CFG written ($FREQ MHz, serial $SERIAL, ppm 0 — calibrate later)"
fi

# ── [8/8] services + verify ────────────────────────────────
step "8/8 services + verify"
sudo cp "$SRC/pilnkradio/pilnkradio.service" /etc/systemd/system/
# Image build ships no udev wake rule: on the card it would restart the engine on
# every dongle add (boot coldplug) before first boot has written the config and
# pinned readsb. The first-boot CONFIG_ONLY run installs it.
if [ -z "${PILNKRADIO_SKIP_CONFIG:-}" ]; then
    sudo cp "$SRC/pilnkradio/99-pilnk-v4.rules" /etc/udev/rules.d/
    sudo udevadm control --reload
fi
sudo systemctl daemon-reload
# Image build: the engine has no config yet, so do not enable or start it (it
# would only crash-loop, and the :5656 check below would fail the build). Install
# the denoise files (denoise-install.sh restarts the engine only if enabled)
# and stop; first boot writes the config and enables the unit.
if [ -n "${PILNKRADIO_SKIP_CONFIG:-}" ]; then
    if [ -f "$SRC/denoise-install.sh" ]; then
        sudo bash "$SRC/denoise-install.sh" || warn "denoise files not installed (radio unaffected)"
    fi
    printf "\n${BOLD}${GREEN}════════ ENGINE BUILT (not enabled, no config) ════════${RESET}\n"
    exit 0
fi
# enable, THEN restart — not `enable --now`. On a unit that is already active,
# --now's start is a no-op, so a reinstall would leave the OLD binary running
# and report success. Restart is the only verb that swaps the process. (Found
# 20 Sep 2026 while shipping the first change to main.cpp since July.)
sudo systemctl enable pilnkradio >/dev/null 2>&1
sudo systemctl restart pilnkradio >/dev/null 2>&1
UP=""
for _ in 1 2 3 4 5 6 7 8; do
    sleep 1
    if curl -sf --max-time 2 http://localhost:5656/sdr/status >/dev/null; then UP=1; break; fi
done
if [ -n "$UP" ]; then
    ok "engine answering on :5656"
    DRV=$(sudo journalctl -u pilnkradio -n 50 --no-pager 2>/dev/null | grep -F 'driver: loaded' | tail -1 || true)
    if echo "$DRV" | grep -qE '/usr/local/lib(/[^/]+)?/librtlsdr'; then
        ok "driver check: fork confirmed (${DRV##*driver: })"
    else
        warn "could not confirm the driver journal line — check: journalctl -u pilnkradio | grep 'driver: loaded'"
        warn "it MUST show a /usr/local/lib/… path (a /lib/... or /usr/lib/... path = deaf node)"
    fi
else
    # journalctl is an external producer feeding `grep -q` — same SIGPIPE race.
    # A false negative here reports "engine not answering, inspect the journal"
    # to someone whose engine is simply waiting for a dongle. Capture first.
    JRNL_TAIL="$(sudo journalctl -u pilnkradio -n 10 --no-pager 2>/dev/null || true)"
    if [[ "${JRNL_TAIL,,}" == *"no device"* || "${JRNL_TAIL,,}" == *"not found"* || "${JRNL_TAIL,,}" == *absent* ]]; then
        warn "engine installed but waiting for dongle serial $SERIAL — it will start by itself when plugged in (udev rule active)"
    else
        # Use die(), NOT `err` + `exit 1`. This was the ONLY bare exit in the
        # whole script, and therefore the only fatal path that did not set
        # LAST_ERR — so _on_exit recorded `failed:8/8` with an EMPTY detail.
        # Found 2026-09-22 on adsb-pi, which had been reporting exactly that:
        # the step number we already knew, and the reason we built this
        # mechanism to capture, blank. The black box was fitted and this one
        # path was not wired to it.
        #
        # tail is safe here where `head`/`grep -q` would not be: it consumes
        # all of its input before writing, so there is no early-exit SIGPIPE
        # race (see KILLER #4). _state sanitises and caps at 200 chars.
        JRNL_LAST="$(printf '%s' "$JRNL_TAIL" | tail -2 | tr '\n' ' ')"
        die "engine not answering on :5656 — journal: ${JRNL_LAST:-<journal empty>}"
    fi
fi

# Live denoise files (4 Oct 2026). Never fatal: a radio without denoise is
# still a radio. Restarts the engine itself if it installed anything.
if [ -f "$SRC/denoise-install.sh" ]; then
    sudo bash "$SRC/denoise-install.sh" || warn "denoise files not installed (radio unaffected)"
fi

printf "\n${BOLD}${GREEN}════════ RADIO INSTALL COMPLETE ════════${RESET}\n"
echo "Next:"
echo "  1. Antenna on the RADIO dongle (V4 = the SILVER one), not the ADS-B stick."
echo "  2. Hard-refresh the dashboard — the SDR Audio tab appears by itself"
echo "     (within 5 min; instantly on a page reload)."
echo "  3. Press LISTEN. Playback stays off until you do (operator consent)."
echo "  4. Tune/squelch from the tab. Later: measure the dongle's ppm and set"
echo "     it in $CFG (each crystal differs; 0 is fine to start)."
