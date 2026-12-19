#!/bin/bash
# pilnk-image-build.sh -- run on the build Pi (as user pilnk, from ~/pilnk).
# Installs everything the sterile image needs WITHOUT running PiLNK:
#   1. PILNK_IMAGE=1 bash install.sh: the pilnk-svc account and its app clone,
#      packages, and root's signed copy (install-self + a sync, so the image
#      is switched from birth). Root's copy is held (state/image-hold): its
#      units are rendered but nothing starts on the build card. The engine is
#      built by root from the signed copy. PiLNK is not started.
#   2. first-boot script, Wi-Fi setup script + dnsmasq drop-in, both units,
#      all from root's signed copy (installed DISABLED; pilnk-sterilise.sh
#      arms them), then one more sync so first boot runs root's code from
#      /var/lib/pilnk/current.
# Then prints the next step. Refuses (exit 1, saying why) unless: user pilnk,
# Trixie, arm64, no RTL-SDR / Airspy plugged in, no Wi-Fi network saved or
# ever joined, growpart and dnsmasq-base present, and this script lives in
# $HOME/pilnk (the build clone). After
# step 1 it also refuses unless root's copy switched, is a complete signed
# release, and that release is exactly the build clone's commit: an image can
# only be built from a signed release. The app clone is put on that commit.
#
# Also refused (#823) unless the card is Raspberry Pi OS Lite: /etc/rpi-issue
# says pi-gen stage2 and no lightdm / wayvnc / rpd-* package is installed.
#
# Test hooks: PILNK_ROOT (prefix for installed files), PILNK_OS_RELEASE,
# PILNK_NM_STATE (NetworkManager's state folder), PILNK_RPI_ISSUE,
# PILNK_DPKG_STATUS.
set -u

die() { echo "pilnk-image-build: $*" >&2; exit 1; }

HERE="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLONE="$(dirname "$HERE")"
R="${PILNK_ROOT:-}"; R="${R%/}"
OSREL="${PILNK_OS_RELEASE:-/etc/os-release}"

[ "$(id -un)" = pilnk ] || die "run this as user pilnk (you are $(id -un)). The image's user must be pilnk."

# shellcheck disable=SC1090  # path is the OS release file (or a test fixture)
codename="$(. "$OSREL" 2>/dev/null; echo "${VERSION_CODENAME:-}")"
[ "$codename" = trixie ] || die "this must be Raspberry Pi OS Trixie (found '${codename:-unknown}'). Re-flash the build card with Trixie."

arch="$(dpkg --print-architecture 2>/dev/null)"
[ "$arch" = arm64 ] || die "this must be 64-bit (arm64); found '${arch:-unknown}'. Re-flash with Raspberry Pi OS Lite 64-bit."

# #823: Raspberry Pi OS with desktop adds a login screen and VNC server keys that
# must never reach an image.
# shellcheck source=sterile-checks.sh
. "$HERE/sterile-checks.sh" || die "cannot load $HERE/sterile-checks.sh"
base_why="$(pilnk_desktop_base "${PILNK_RPI_ISSUE:-/etc/rpi-issue}" "${PILNK_DPKG_STATUS:-/var/lib/dpkg/status}")"
case $? in
  0) ;;
  1) die "this build card was written from Raspberry Pi OS with desktop ($base_why). A build card must be Raspberry Pi OS Lite 64-bit. In Inkpot pick the image whose name ends in -lite, write the card again, and start from RUNBOOK section 1." ;;
  *) die "cannot show this card is Raspberry Pi OS Lite ($base_why). A build card must be written from Raspberry Pi OS Lite 64-bit (the image whose name ends in -lite). Nothing was built." ;;
esac

if command -v rtl_test >/dev/null 2>&1 && timeout 3 rtl_test 2>&1 | grep -qE 'SN: [0-9A-Za-z]+'; then
  die "an RTL-SDR dongle is plugged in. Unplug the Pi4's dongles first."
fi
if command -v lsusb >/dev/null 2>&1 && lsusb 2>/dev/null | grep -qi airspy; then
  die "an Airspy is plugged in. Unplug the Pi4's dongles first."
fi

# #832: a build card must never join Wi-Fi. NetworkManager records the access
# point, and sterilise can only delete what it knows to look for. Nothing about
# the network is printed.
NM_STATE="${PILNK_NM_STATE:-/var/lib/NetworkManager}"
WIFI_MSG="this build card has a Wi-Fi network saved, or has joined one. A build card must never join Wi-Fi: traces of your network could end up in the image. In Inkpot, edit the Build card setup to Ethernet only (untick Wi-Fi), write the card again, and start from RUNBOOK section 1."
if command -v nmcli >/dev/null 2>&1 && nmcli -t -f TYPE connection show 2>/dev/null | grep -qx '802-11-wireless'; then
  die "$WIFI_MSG"
fi
# the file is root's: without a working sudo the check below could not tell
# "never joined" from "could not look", so stop here rather than pass
sudo true || die "this script needs sudo, and sudo did not work. On a build card the first user (pilnk) has it without a password; log in as that user and run this again."
if sudo test -e "$NM_STATE/seen-bssids"; then
  sudo grep -q '=' "$NM_STATE/seen-bssids"
  case $? in
    0) die "$WIFI_MSG" ;;
    1) ;;
    *) die "could not read NetworkManager's state ($NM_STATE/seen-bssids), so this card cannot be shown to have stayed off Wi-Fi. Nothing was built." ;;
  esac
fi

command -v growpart >/dev/null 2>&1 || die "growpart is missing — run: sudo apt install cloud-guest-utils (first boot can't grow the card without it)"
# the Wi-Fi setup hotspot is NetworkManager shared mode, which runs dnsmasq
# (/usr/sbin, not on pilnk's PATH, so ask dpkg)
dpkg-query -W -f='${Status}' dnsmasq-base 2>/dev/null | grep -q 'install ok installed' \
  || die "dnsmasq-base is missing — run: sudo apt install dnsmasq-base (the Wi-Fi setup hotspot needs it)"

want="$(cd -P "$HOME/pilnk" 2>/dev/null && pwd)" || want=""
[ -n "$want" ] && [ "$CLONE" = "$want" ] || die "run this from the clone at \$HOME/pilnk (this one is $CLONE): bash ~/pilnk/image/pilnk-image-build.sh"
[ -f "$CLONE/install.sh" ] || die "$CLONE/install.sh not found"

# Only committed code goes on a card: uncommitted edits in the build clone
# would reach it through install.sh and sterilise (review I2).
[ -z "$(git -C "$CLONE" status --porcelain --untracked-files=no 2>/dev/null)" ] \
  || die "the build clone has uncommitted changes. Run: git -C ~/pilnk status, put them back (git -C ~/pilnk checkout -- .), then this script again."
HEAD_COMMIT="$(git -C "$CLONE" rev-parse HEAD 2>/dev/null)"
[[ $HEAD_COMMIT =~ ^[0-9a-f]{40}$ ]] || die "cannot read the build clone's commit"

BASE="$R/var/lib/pilnk"
APP="$R/home/pilnk-svc/pilnk"
ROOT_FB_LINE='ROOT_CODE="${PILNK_ROOT_CODE:-/var/lib/pilnk/current}"'

# Hold root's copy before anything installs it: the dashboard watchdog unit
# Wants=pilnk.service, so a switched build card would otherwise start PiLNK.
sudo install -d -m 0755 "$BASE" "$BASE/state" || die "could not create $BASE"
sudo install -m 0644 /dev/null "$BASE/state/image-hold" || die "could not hold root's copy ($BASE/state/image-hold)"

echo "== 1/2 install.sh (image mode: pilnk-svc, root's signed copy held; PiLNK is not started)"
# install.sh puts the app clone on this same commit before root runs anything
# from it (review I1); the gate below then proves it is the signed release.
PILNK_IMAGE=1 PILNK_IMAGE_REF="$HEAD_COMMIT" bash "$CLONE/install.sh" || die "install.sh failed (exit $?). Nothing else was installed."

python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get("switched") is True else 1)' \
  "$BASE/state/status.json" 2>/dev/null \
  || die "root's copy is not switched (no signed release reached the card). Check the build card can reach pilnk.io and GitHub, then run this again."
CUR="$BASE/current"
read -r SIGNED_VER SIGNED_COMMIT _ < "$CUR/.complete" 2>/dev/null
[[ ${SIGNED_COMMIT:-} =~ ^[0-9a-f]{40}$ ]] || die "root's signed copy is not complete ($CUR/.complete). Run this again."
[ "$HEAD_COMMIT" = "$SIGNED_COMMIT" ] \
  || die "the build clone is at ${HEAD_COMMIT:-?}, not the signed release $SIGNED_VER ($SIGNED_COMMIT). Run: git -C ~/pilnk checkout --detach $SIGNED_COMMIT, then this script again."
[ "$(sudo stat -c %U "$APP" 2>/dev/null)" = pilnk-svc ] || die "$APP is not owned by pilnk-svc"
if [ "$(sudo -u pilnk-svc git -C "$APP" rev-parse HEAD 2>/dev/null)" != "$SIGNED_COMMIT" ]; then
  sudo -u pilnk-svc git -C "$APP" reset -q --hard "$SIGNED_COMMIT" || die "could not put the app clone on $SIGNED_COMMIT"
fi
[ "$(sudo -u pilnk-svc git -C "$APP" rev-parse HEAD 2>/dev/null)" = "$SIGNED_COMMIT" ] || die "the app clone is not on the signed release $SIGNED_COMMIT"

echo "== 2/2 first-boot and Wi-Fi setup files, from root's signed copy (units stay disabled)"
sudo install -D -m 755 "$CUR/image/firstboot/pilnk-firstboot.sh" "$R/usr/local/sbin/pilnk-firstboot" || die "install failed: pilnk-firstboot"
sudo install -D -m 644 "$CUR/image/wifi-setup/pilnk_wifi_setup.py" "$R/usr/local/lib/pilnk/pilnk_wifi_setup.py" || die "install failed: pilnk_wifi_setup.py"
sudo install -D -m 644 "$CUR/image/wifi-setup/dnsmasq-captive.conf" "$R/usr/local/lib/pilnk/dnsmasq-captive.conf" || die "install failed: dnsmasq-captive.conf"
sudo install -D -m 644 "$CUR/image/card-settings/pilnk_card_settings.py" "$R/usr/local/lib/pilnk/pilnk_card_settings.py" || die "install failed: pilnk_card_settings.py"
for u in firstboot/pilnk-firstboot.service wifi-setup/pilnk-wifi-setup.service card-settings/pilnk-card-settings.service; do
  sudo install -D -m 644 "$CUR/image/$u" "$R/etc/systemd/system/$(basename "$u")" || die "install failed: $u"
done
sudo systemctl daemon-reload || die "systemctl daemon-reload failed"
# rootsync renders first boot's ROOT_CODE line to current only where the
# script is already installed, so sync once more now (still held).
sudo "$R/usr/local/lib/pilnk/rootsync" || die "root's sync after the first-boot files failed. Run this again."
grep -qxF "$ROOT_FB_LINE" "$R/usr/local/sbin/pilnk-firstboot" \
  || die "first boot does not run root's code from /var/lib/pilnk/current. Run this again."
read -r _ AFTER_COMMIT _ < "$CUR/.complete" 2>/dev/null
[ "${AFTER_COMMIT:-}" = "$SIGNED_COMMIT" ] \
  || die "root's signed release changed during the build (a new release came out). Check out the new release in ~/pilnk and start again on a fresh card."
[ -f "$BASE/state/image-hold" ] || die "root's copy is no longer held ($BASE/state/image-hold)"
# Root's own rootsync must be the signed one, and its fallback too: the
# fallback was the tree install-self ran from (review I1).
LIBR="$R/usr/local/lib/pilnk"
sudo cmp -s "$CUR/rootsync.sh" "$LIBR/rootsync" \
  || die "root's installed rootsync is not the signed release's. Run this again."
sudo install -m 0755 "$CUR/rootsync.sh" "$LIBR/rootsync.prev" || die "could not set root's fallback rootsync"

echo
echo "Build done from signed release $SIGNED_VER ($SIGNED_COMMIT). Root's copy is held until first boot."
echo "PiLNK was NOT started and the two image units are NOT enabled."
echo "Next step:  sudo bash image/pilnk-sterilise.sh"
