#!/bin/bash
# Task 6: image/pilnk-image-build.sh. Runs from a copy of the repo placed at
# $HOME/pilnk inside a fake root; id, dpkg, sudo, growpart, rtl_test, lsusb and
# systemctl are PATH fakes, install.sh is a logging stub, files land under
# PILNK_ROOT. Nothing real is installed.
source "$(dirname "$0")/lib.sh"
mkroot

BUILD="$REPO/image/pilnk-image-build.sh"
ok "exists: image/pilnk-image-build.sh" "[ -f '$BUILD' ]"

export HOME="$ROOT/home/pilnk"
export PILNK_ROOT="$ROOT/fs"
export PILNK_OS_RELEASE="$ROOT/os-release"
CLONE="$HOME/pilnk"
mkdir -p "$CLONE" "$PILNK_ROOT"
cp -r "$REPO/image" "$CLONE/image"
# Task 13: install.sh makes the pilnk-svc app and root's signed copy. The stub
# does what the real one leaves behind: the app clone, current/ (with
# .complete = "VERSION COMMIT"), status.json and an installed rootsync that,
# like the real reconcile, renders the first-boot ROOT_CODE line under the hold.
cat > "$CLONE/install.sh" <<'EOS'
#!/bin/bash
held=; [ -f "$PILNK_ROOT/var/lib/pilnk/state/image-hold" ] && held=" held"
echo "install.sh PILNK_IMAGE=${PILNK_IMAGE:-unset}$held" >> "$CALLS"
echo "install.sh ref=${PILNK_IMAGE_REF:-unset}" >> "$CALLS"
[ -n "${STUB_FAIL:-}" ] && exit 3
R="$PILNK_ROOT"; APP="$R/home/pilnk-svc/pilnk"; B="$R/var/lib/pilnk"
rm -rf "$APP"; git clone -q "$HOME/pilnk" "$APP"
[ -n "${STUB_APP_AHEAD:-}" ] && { echo x > "$APP/extra"; git -C "$APP" add extra; git -C "$APP" -c user.name=t -c user.email=t@t commit -qm ahead; }
C=$(git -C "$HOME/pilnk" rev-parse "${STUB_SIGNED_REF:-HEAD}")
rm -rf "$B/signed"; mkdir -p "$B/state" "$B/signed/x"
git -C "$HOME/pilnk" archive "$C" image | tar xf - -C "$B/signed/x"
echo "# from root's signed copy" >> "$B/signed/x/image/wifi-setup/dnsmasq-captive.conf"
ln -sfn signed/x "$B/current"
[ -n "${STUB_INCOMPLETE:-}" ] || printf '9.9.9 %s\n' "$C" > "$B/signed/x/.complete"
if [ -n "${STUB_NOT_SWITCHED:-}" ]; then sw=false; else sw=true; fi
printf '{"src": "signed", "switched": %s}\n' "$sw" > "$B/state/status.json"
mkdir -p "$R/usr/local/lib/pilnk"
cat > "$R/usr/local/lib/pilnk/rootsync" <<'RS'
#!/bin/bash
held=; [ -f "$PILNK_ROOT/var/lib/pilnk/state/image-hold" ] && held=" held"
echo "rootsync$held" >> "$CALLS"
[ -n "${STUB_MOVE:-}" ] && printf '9.9.10 %s\n' 1111111111111111111111111111111111111111 > "$PILNK_ROOT/var/lib/pilnk/current/.complete"
F="$PILNK_ROOT/usr/local/sbin/pilnk-firstboot"
if [ -z "${STUB_NO_RENDER:-}" ] && [ -f "$F" ]; then
  sed -i 's|^ROOT_CODE="${PILNK_ROOT_CODE:-$PILNK_DIR}"$|ROOT_CODE="${PILNK_ROOT_CODE:-/var/lib/pilnk/current}"|' "$F"
fi
RS
chmod +x "$R/usr/local/lib/pilnk/rootsync"
cp "$R/usr/local/lib/pilnk/rootsync" "$B/signed/x/rootsync.sh"
[ -n "${STUB_LIB_DIFF:-}" ] && echo "# unsigned" >> "$R/usr/local/lib/pilnk/rootsync"
echo "# rootsync from main HEAD" > "$R/usr/local/lib/pilnk/rootsync.prev"
EOS
( cd "$CLONE" && git init -q && git add -A && git -c user.name=t -c user.email=t@t commit -qm one \
  && echo two > two && git add two && git -c user.name=t -c user.email=t@t commit -qm two )

good_machine() {
  printf 'VERSION_CODENAME=trixie\nID=debian\n' > "$PILNK_OS_RELEASE"
  fakebin id 'case "$1" in -un) echo pilnk;; *) echo 1000;; esac'
  fakebin dpkg 'echo arm64'
  fakebin growpart 'true'
  fakebin dpkg-query 'case "$*" in *dnsmasq-base*) printf "install ok installed";; *) exit 1;; esac'
  fakebin sudo 'case "$1" in -u) shift 2; [ "$1" = -H ] && shift;; esac; exec "$@"'
  fakebin stat 'case "$*" in *%U*) echo "${STUB_OWNER:-pilnk-svc}";; *) exec /usr/bin/stat "$@";; esac'
  : > "$ROOT/.rtl_out"; : > "$ROOT/.lsusb"
  # #832: an Ethernet-only build card: no Wi-Fi connection, NetworkManager never saw an access point
  fakebin nmcli 'printf "802-3-ethernet\nloopback\n"'
  rm -rf "$ROOT/nm"; mkdir -p "$ROOT/nm"; export PILNK_NM_STATE="$ROOT/nm"
  # #823: written from Raspberry Pi OS Lite (pi-gen stage2, no desktop packages)
  export PILNK_RPI_ISSUE="$ROOT/rpi-issue" PILNK_DPKG_STATUS="$ROOT/dpkg-status"
  printf 'Raspberry Pi reference 2025-10-01\nGenerated using pi-gen, https://github.com/RPi-Distro/pi-gen, 0123abc, stage2\n' > "$PILNK_RPI_ISSUE"
  printf 'Package: bash\nStatus: install ok installed\n\nPackage: dnsmasq-base\nStatus: install ok installed\n\n' > "$PILNK_DPKG_STATUS"
}

# shellcheck disable=SC2034  # OUT is read by eval in ok()
run() { # run [script path]; sets OUT, RC
  : > "$CALLS"
  OUT=$(bash "${1:-$CLONE/image/pilnk-image-build.sh}" 2>&1); RC=$?
}
refused() { # name message-regex
  ok "$1: exit 1" "[ '$RC' = 1 ]"
  ok "$1: message" "grep -qiE '$2' <<<\"\$OUT\""
  ok "$1: install.sh not called" "! grep -q '^install.sh' '$CALLS'"
  ok "$1: nothing installed" "[ -z \"\$(find '$PILNK_ROOT' -type f)\" ]"
}

good_machine; fakebin id 'case "$1" in -un) echo aj;; *) echo 1001;; esac'
run; refused "other user" "pilnk"
good_machine; printf 'VERSION_CODENAME=bookworm\n' > "$PILNK_OS_RELEASE"
run; refused "bookworm" "trixie"
good_machine; fakebin dpkg 'echo armhf'
run; refused "armhf" "arm64"
good_machine; rtl 00000001
run; refused "rtl dongle present" "Unplug the Pi4.s dongles first"
good_machine; airspy
run; refused "airspy present" "Unplug the Pi4.s dongles first"
good_machine; HOME="$ROOT/home/other" run "$REPO/image/pilnk-image-build.sh"; refused "not run from \$HOME/pilnk" "pilnk"
# growpart missing: a PATH holding only the tools the script needs (no growpart)
good_machine; rm -f "$BIN/growpart"
TOOLS="$ROOT/.tools"; mkdir -p "$TOOLS"
for t in bash dirname grep timeout cat env find true test awk tail; do ln -sf "$(PATH="$ORIG_PATH" type -P $t)" "$TOOLS/$t"; done
SAVED_PATH="$PATH"; PATH="$BIN:$TOOLS"
run; refused "growpart missing" "growpart is missing — run: sudo apt install cloud-guest-utils"
PATH="$SAVED_PATH"
# M11: NetworkManager's shared mode (the hotspot) needs dnsmasq-base
good_machine; fakebin dpkg-query 'exit 1'
run; refused "dnsmasq-base missing" "dnsmasq-base is missing — run: sudo apt install dnsmasq-base"
good_machine; fakebin dpkg-query 'printf "deinstall ok config-files"'
run; refused "dnsmasq-base removed (config files only)" "dnsmasq-base is missing"

# #832: a build card that has a Wi-Fi network saved, or has ever joined one, is refused
WIFI_MSG="must never join Wi-Fi"
good_machine; fakebin nmcli 'printf "802-3-ethernet\n802-11-wireless\nloopback\n"'
run; refused "saved Wi-Fi network" "$WIFI_MSG"
ok "saved Wi-Fi network: says how to fix it" "grep -qi 'Ethernet only' <<<\"\$OUT\""
good_machine; printf '[seen-bssids]\n6f0c6f1e-5a1c=AA:BB:CC:DD:EE:FF,\n' > "$ROOT/nm/seen-bssids"
run; refused "has joined Wi-Fi before (seen-bssids)" "$WIFI_MSG"
ok "seen-bssids: the access point is not printed" "! grep -q 'AA:BB' <<<\"\$OUT\""
# review: the check must not pass just because sudo could not read the file
good_machine; printf '[seen-bssids]\n6f0c6f1e-5a1c=AA:BB:CC:DD:EE:FF,\n' > "$ROOT/nm/seen-bssids"; fakebin sudo 'exit 1'
run; refused "sudo does not work" "needs sudo"
good_machine; printf '[seen-bssids]\n6f0c6f1e-5a1c=AA:BB:CC:DD:EE:FF,\n' > "$ROOT/nm/seen-bssids"
fakebin sudo 'case "$1" in -u) shift 2; [ "$1" = -H ] && shift;; esac; [ "$1" = grep ] && exit 2; exec "$@"'
run; refused "NetworkManager's state cannot be read" "could not read"
good_machine; printf '[seen-bssids]\n' > "$ROOT/nm/seen-bssids"
run; ok "seen-bssids with no entries: not refused" "[ '$RC' = 0 ]"
good_machine; rm -f "$BIN/nmcli"; rm -rf "$ROOT/nm"
SAVED_PATH="$PATH"; PATH="$BIN:$TOOLS"   # no nmcli anywhere on the PATH, no state folder
run; ok "no nmcli and no state folder: not refused for Wi-Fi" "! grep -q '$WIFI_MSG' <<<\"\$OUT\""
PATH="$SAVED_PATH"

# #823: a card written from Raspberry Pi OS with desktop is refused before anything is installed
DESK_MSG="Raspberry Pi OS Lite"
rm -rf "$PILNK_ROOT"; mkdir -p "$PILNK_ROOT"   # the Wi-Fi test above ran a full build
good_machine; sed -i 's/stage2/stage4/' "$PILNK_RPI_ISSUE"
run; refused "desktop base (stage4)" "$DESK_MSG"
ok "desktop base: says how to fix it (-lite image)" "grep -q -- '-lite' <<<\"\$OUT\""
good_machine; printf 'Package: lightdm\nStatus: install ok installed\n\n' >> "$PILNK_DPKG_STATUS"
run; refused "desktop package installed (lightdm)" "$DESK_MSG"
ok "desktop package: names it" "grep -q lightdm <<<\"\$OUT\""
good_machine; rm -f "$PILNK_RPI_ISSUE"
run; refused "no rpi-issue: cannot show it is Lite" "cannot show"
good_machine; rm -f "$PILNK_DPKG_STATUS"
run; refused "no package list: cannot show it is Lite" "cannot show"
good_machine; printf 'Package: lightdm\nStatus: deinstall ok config-files\n\n' >> "$PILNK_DPKG_STATUS"
run; ok "lightdm removed (config files only): not refused" "[ '$RC' = 0 ]"

# ---- happy path ------------------------------------------------------------
good_machine
run
ok "happy: exit 0" "[ '$RC' = 0 ]"
ok "happy: install.sh called once with PILNK_IMAGE=1" "[ \"\$(grep -c '^install.sh PILNK_IMAGE' '$CALLS')\" = 1 ] && grep -qx 'install.sh PILNK_IMAGE=1 held' '$CALLS'"
CUR="$PILNK_ROOT/var/lib/pilnk/current"
F="$PILNK_ROOT/usr/local/sbin/pilnk-firstboot"
ok "fb_runs_from_current: installed first boot runs root's code from current" "grep -qxF 'ROOT_CODE=\"\${PILNK_ROOT_CODE:-/var/lib/pilnk/current}\"' '$F' && ! grep -qxF 'ROOT_CODE=\"\${PILNK_ROOT_CODE:-\$PILNK_DIR}\"' '$F'"
ok "firstboot script mode 755" "[ \"\$(/usr/bin/stat -c %a '$F')\" = 755 ]"
L="$PILNK_ROOT/usr/local/lib/pilnk"
ok "wifi setup py from root's signed copy" "cmp -s '$L/pilnk_wifi_setup.py' '$CUR/image/wifi-setup/pilnk_wifi_setup.py'"
ok "dnsmasq drop-in from root's signed copy (not the build clone)" "cmp -s '$L/dnsmasq-captive.conf' '$CUR/image/wifi-setup/dnsmasq-captive.conf' && ! cmp -s '$L/dnsmasq-captive.conf' '$CLONE/image/wifi-setup/dnsmasq-captive.conf'"
U="$PILNK_ROOT/etc/systemd/system"
ok "firstboot unit installed" "cmp -s '$U/pilnk-firstboot.service' '$CUR/image/firstboot/pilnk-firstboot.service'"
ok "wifi-setup unit installed" "cmp -s '$U/pilnk-wifi-setup.service' '$CUR/image/wifi-setup/pilnk-wifi-setup.service'"
ok "card settings module from root's signed copy" "cmp -s '$L/pilnk_card_settings.py' '$CUR/image/card-settings/pilnk_card_settings.py' && [ \"\$(/usr/bin/stat -c %a '$L/pilnk_card_settings.py')\" = 644 ]"
ok "card settings unit installed" "cmp -s '$U/pilnk-card-settings.service' '$CUR/image/card-settings/pilnk-card-settings.service'"
ok "img_hold: set before install.sh, kept after the build" "grep -qx 'install.sh PILNK_IMAGE=1 held' '$CALLS' && [ -f '$PILNK_ROOT/var/lib/pilnk/state/image-hold' ]"
ok "img_root_copy_prefilled: root re-syncs after the first-boot files land" "grep -qx 'rootsync held' '$CALLS'"
ok "img_root_copy_prefilled: app clone at the signed commit" "[ \"\$(git -C '$PILNK_ROOT/home/pilnk-svc/pilnk' rev-parse HEAD)\" = \"\$(git -C '$CLONE' rev-parse HEAD)\" ]"
ok "img_switched_from_birth: says which release" "grep -q 'signed release 9.9.9' <<<\"\$OUT\""
ok "daemon-reload called" "grep -q '^systemctl daemon-reload' '$CALLS'"
ok "systemctl enable never called" "! grep -q '^systemctl.* enable' '$CALLS'"
ok "no unit enable symlinks" "[ -z \"\$(find '$U' -type l)\" ]"
ok "pilnk never started/restarted" "! grep -E '^systemctl.* (start|restart|try-restart|reload-or-restart) ' '$CALLS' | grep -q pilnk"
ok "no systemctl start/restart at all" "! grep -qE '^systemctl.* (start|restart|--now)' '$CALLS'"
ok "next step printed" "grep -q 'sudo bash image/pilnk-sterilise.sh' <<<\"\$OUT\""

# idempotent re-run
run
ok "re-run exit 0" "[ '$RC' = 0 ]"

# install.sh failure stops the build before installing the units
rm -rf "$PILNK_ROOT"; mkdir -p "$PILNK_ROOT"
STUB_FAIL=1 run
ok "install.sh failure: exit non-zero" "[ '$RC' != 0 ]"
ok "install.sh failure: units not installed" "[ -z \"\$(find '$PILNK_ROOT' -type f ! -path '*/var/lib/pilnk/*')\" ]"
ok "install.sh failure: no next step" "! grep -q 'pilnk-sterilise.sh' <<<\"\$OUT\""

# ---- Task 13: only a signed, switched, matching root copy makes an image ----
built_refused() { # name message-regex
  ok "$1: exit 1" "[ '$RC' = 1 ]"
  ok "$1: says why" "grep -qiE '$2' <<<\"\$OUT\""
  ok "$1: no next step" "! grep -q 'pilnk-sterilise.sh' <<<\"\$OUT\""
}
fresh() { rm -rf "$PILNK_ROOT"; mkdir -p "$PILNK_ROOT"; good_machine; }
fresh; STUB_NOT_SWITCHED=1 run;            built_refused "not switched" "not switched"
fresh; STUB_INCOMPLETE=1 run;              built_refused "no complete signed copy" "signed copy"
fresh; STUB_SIGNED_REF=HEAD~1 run;         built_refused "build clone is not the signed release" "signed release"
fresh; STUB_NO_RENDER=1 run;               built_refused "first boot not on root's copy" "first boot"
fresh; STUB_OWNER=pilnk run;               built_refused "app not owned by pilnk-svc" "pilnk-svc"
fresh; STUB_APP_AHEAD=1 run
ok "app clone ahead of the release: reset to the signed commit" "[ '$RC' = 0 ] && [ \"\$(git -C '$PILNK_ROOT/home/pilnk-svc/pilnk' rev-parse HEAD)\" = \"\$(git -C '$CLONE' rev-parse HEAD)\" ]"

# ---- review I1/I2: nothing unsigned stays root's, and a dirty build clone is refused
fresh; echo edit >> "$CLONE/two"; run; refused "dirty build clone" "uncommitted"
git -C "$CLONE" checkout -q -- two
fresh; run
ok "img_ref: install.sh is told the build clone's commit" "grep -qx \"install.sh ref=\$(git -C '$CLONE' rev-parse HEAD)\" '$CALLS'"
ok "img_prev: rootsync's fallback is the signed copy's rootsync" "cmp -s '$PILNK_ROOT/usr/local/lib/pilnk/rootsync.prev' '$PILNK_ROOT/var/lib/pilnk/current/rootsync.sh'"
fresh; STUB_LIB_DIFF=1 run; built_refused "installed rootsync is not the signed one" "rootsync"
fresh; STUB_MOVE=1 run; built_refused "a newer release landed during the build (re-graded M2)" "changed during the build"
