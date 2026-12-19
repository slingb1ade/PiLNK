#!/bin/bash
# #823: a build card written from Raspberry Pi OS with desktop is refused.
# 4 Dec run 7 built, sterilised and saved an image from the desktop release
# (rpi-issue stage4, lightdm, wayvnc made private keys); only the laptop
# verifier caught it. pilnk_desktop_base (image/sterile-checks.sh) reads
# /etc/rpi-issue and dpkg's status file:
#   0  Lite: pi-gen stage2 and no desktop package installed
#   1  desktop: a later stage, or lightdm / wayvnc / rpd-* installed
#   2  cannot tell: no rpi-issue, no stage in it, or no readable status file
# pilnk-image-build.sh refuses unless 0; pilnk-sterilise.sh refuses on 1, before
# it changes anything.
source "$(dirname "$0")/lib.sh"
mkroot

CHK="$REPO/image/sterile-checks.sh"
STER="$REPO/image/pilnk-sterilise.sh"
# shellcheck source=../../image/sterile-checks.sh
source "$CHK"
type pilnk_desktop_base >/dev/null 2>&1 || pilnk_desktop_base() { echo "pilnk_desktop_base missing"; return 99; }

ISSUE="$ROOT/rpi-issue"; STATUS="$ROOT/status"
lite_issue() { printf 'Raspberry Pi reference 2025-10-01\nGenerated using pi-gen, https://github.com/RPi-Distro/pi-gen, 0123abc, stage%s\n' "$1" > "$ISSUE"; }
pkg() { # name status
  printf 'Package: %s\nStatus: %s\nPriority: optional\nVersion: 1.0\n\n' "$1" "$2" >> "$STATUS"
}
lite_status() { : > "$STATUS"; pkg bash "install ok installed"; pkg dnsmasq-base "install ok installed"; pkg openssh-server "install ok installed"; }
check() { OUT=$(pilnk_desktop_base "$ISSUE" "$STATUS" 2>&1); RC=$?; }

lite_issue 2; lite_status; check
ok "lite: stage2 and no desktop package -> 0" "[ '$RC' = 0 ]"
ok "lite: prints nothing" "[ -z \"\$OUT\" ]"

lite_issue 4; lite_status; check
ok "stage4 (desktop) -> 1" "[ '$RC' = 1 ]"
ok "stage4: says stage4" "grep -q stage4 <<<\"\$OUT\""
lite_issue 5; lite_status; check
ok "stage5 (full) -> 1" "[ '$RC' = 1 ]"
lite_issue 3; lite_status; check
ok "stage3 -> 1" "[ '$RC' = 1 ]"

lite_issue 2; lite_status; pkg lightdm "install ok installed"; check
ok "lightdm installed -> 1" "[ '$RC' = 1 ]"
ok "lightdm: names the package" "grep -q lightdm <<<\"\$OUT\""
lite_issue 2; lite_status; pkg wayvnc "hold ok installed"; check
ok "wayvnc installed (held) -> 1" "[ '$RC' = 1 ]"
lite_issue 2; lite_status; pkg rpd-x-core "install ok installed"; check
ok "rpd-x-core installed -> 1" "[ '$RC' = 1 ] && grep -q rpd-x-core <<<\"\$OUT\""
lite_issue 2; lite_status; pkg rpd-wayland-core "install ok unpacked"; check
ok "rpd-* unpacked but not configured -> 1" "[ '$RC' = 1 ]"
lite_issue 2; lite_status; pkg lightdm "deinstall ok config-files"; check
ok "lightdm removed (config files only) -> 0" "[ '$RC' = 0 ]"
lite_issue 2; lite_status; pkg lightdm "unknown ok not-installed"; check
ok "lightdm not-installed -> 0" "[ '$RC' = 0 ]"
lite_issue 2; lite_status; pkg xrpd-tool "install ok installed"; pkg lightdm-common-doc "install ok installed"; check
ok "names that only contain rpd-/lightdm are not desktop -> 0" "[ '$RC' = 0 ]"
# the last stanza without a trailing blank line still counts
lite_issue 2; lite_status; printf 'Package: lightdm\nStatus: install ok installed' >> "$STATUS"; check
ok "last stanza with no blank line after it -> 1" "[ '$RC' = 1 ]"

rm -f "$ISSUE"; lite_status; check
ok "no rpi-issue -> 2" "[ '$RC' = 2 ]"
printf 'Raspberry Pi reference 2025-10-01\n' > "$ISSUE"; lite_status; check
ok "rpi-issue with no stage -> 2" "[ '$RC' = 2 ]"
lite_issue 2; rm -f "$STATUS"; check
ok "no dpkg status file -> 2" "[ '$RC' = 2 ]"
# desktop evidence wins over "cannot tell": a stage4 card with no status file is desktop
lite_issue 4; rm -f "$STATUS"; check
ok "stage4 and no status file -> 1" "[ '$RC' = 1 ]"
rm -f "$ISSUE"; lite_status; pkg lightdm "install ok installed"; check
ok "no rpi-issue but lightdm installed -> 1" "[ '$RC' = 1 ]"

# ---- sterilise refuses a desktop root before it changes anything ------------
for c in passwd journalctl cloud-init apt-get hostnamectl mount umount losetup udevadm nmcli poweroff \
         systemd-run loginctl swapoff; do fakebin "$c" 'true'; done
mkdesk() { # root stage pkg...
  local R="$1" s="$2"; shift 2
  rm -rf "$R"; mkdir -p "$R/etc/ssh" "$R/boot/firmware" "$R/var/lib/dpkg"
  : > "$R/etc/ssh/ssh_host_ed25519_key"
  printf 'Generated using pi-gen, https://github.com/RPi-Distro/pi-gen, 0123abc, stage%s\n' "$s" > "$R/etc/rpi-issue"
  : > "$R/var/lib/dpkg/status"
  for p in "$@"; do printf 'Package: %s\nStatus: install ok installed\n\n' "$p" >> "$R/var/lib/dpkg/status"; done
}
D="$ROOT/desk"; mkdesk "$D" 4 bash lightdm
OUTD=$(PILNK_ROOT="$D" PILNK_BOOT="$D/boot/firmware" bash "$STER" --no-poweroff --no-zero 2>&1); RCD=$?
ok "sterilise on a desktop root: exit 1" "[ '$RCD' = 1 ]"
ok "sterilise on a desktop root: says Lite" "grep -q 'Lite' <<<\"\$OUTD\""
ok "sterilise on a desktop root: changed nothing (host key still there)" "[ -e '$D/etc/ssh/ssh_host_ed25519_key' ]"
D2="$ROOT/lite"; mkdesk "$D2" 2 bash dnsmasq-base
OUTL=$(PILNK_ROOT="$D2" PILNK_BOOT="$D2/boot/firmware" bash "$STER" --no-poweroff --no-zero 2>&1)
ok "sterilise on a Lite root: not refused for desktop (host key removed)" "[ ! -e '$D2/etc/ssh/ssh_host_ed25519_key' ] && ! grep -q 'desktop' <<<\"\$OUTL\""
# fake roots with no rpi-issue (every older sterilise test) are not refused here
D3="$ROOT/bare"; mkdesk "$D3" 2 bash; rm -f "$D3/etc/rpi-issue" "$D3/var/lib/dpkg/status"
PILNK_ROOT="$D3" PILNK_BOOT="$D3/boot/firmware" bash "$STER" --no-poweroff --no-zero >/dev/null 2>&1
ok "sterilise on a root with no rpi-issue: runs (cannot-tell is the build script's refusal)" "[ ! -e '$D3/etc/ssh/ssh_host_ed25519_key' ]"
