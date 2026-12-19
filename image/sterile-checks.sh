#!/bin/bash
# Rule checks for a sterile PiLNK image. SOURCED by pilnk-sterilise.sh (live
# filesystem, last step) and pilnk-image-verify.sh (mounted image, read-only), so
# both apply exactly the same list (spec section 4 plus the arming rules).
#
#   sterile_check ROOT BOOT
#     ROOT  filesystem root ("" or "/" for the live system)
#     BOOT  the boot partition (/boot/firmware)
#   prints one "FAIL <check>: <path>" line per problem and returns the count
#   (capped at 255). The app folder is $ROOT/home/pilnk-svc/pilnk where it
#   exists (Part B phase 2 images), else $ROOT/home/pilnk/pilnk; env PILNK_DIR
#   overrides it. On a pilnk-svc image the build card's own clone stays at
#   $ROOT/home/pilnk/pilnk: it gets the same clone checks and no config.json.
#   Where root's signed copy exists ($ROOT/var/lib/pilnk/current) it must be
#   switched, held for first boot, free of sync scratch, and first boot must
#   run root's code from it. STERILE_TEMPLATE overrides the config template.
#
# Read-only, and it never prints file contents: saved-connection directories are
# only tested for being non-empty (the entries are never listed), the shadow file
# is reduced to one character, and nothing else is opened except the readsb
# default file and udev rules (grep -q, no output).

_SC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STERILE_TEMPLATE="${STERILE_TEMPLATE:-$_SC_DIR/config.template.json}"

_SC_N=0
_SC_R=""

_sc_fail() { # check path
  printf 'FAIL %s: %s\n' "$1" "${2#"$_SC_R"}"
  _SC_N=$((_SC_N + 1))
}

# fail once per existing path (file, dir or symlink, even a dangling one)
_sc_absent() { # check path...
  local id="$1" p; shift
  for p in "$@"; do
    if [ -e "$p" ] || [ -L "$p" ]; then _sc_fail "$id" "$p"; fi
  done
}

# fail once if DIR has any entry; the entries are not listed (they can be named
# after a Wi-Fi network)
_sc_dir_empty() { # check dir
  [ -d "$2" ] || return 0
  if [ -n "$(find "$2" -mindepth 1 -print -quit 2>/dev/null)" ]; then _sc_fail "$1" "$2"; fi
}

# fail for each entry of DIR matching the find args
_sc_none_matching() { # check dir find-args...
  local id="$1" dir="$2" f; shift 2
  [ -d "$dir" ] || return 0
  while IFS= read -r -d '' f; do
    _sc_fail "$id" "$f"
  done < <(find "$dir" "$@" -print0 2>/dev/null)
}

# every enable link for UNIT, under any *.wants dir of etc/systemd/system
_sc_wants() { # root unit -> prints the links
  local f
  for f in "$1"/etc/systemd/system/*.wants/"$2"; do
    if [ -e "$f" ] || [ -L "$f" ]; then printf '%s\n' "$f"; fi
  done
}
_sc_enabled() { [ -n "$(_sc_wants "$1" "$2")" ]; }

# fail for each enable link of UNIT whose target unit file is missing (a link
# made without the unit installed: systemd would skip it at boot). Absolute
# targets are read inside ROOT, relative ones from the link's directory.
_sc_unit_files() { # root unit
  local f t
  while IFS= read -r f; do
    t=$(readlink "$f" 2>/dev/null) || continue
    case "$t" in /*) t="$1$t" ;; *) t="$(dirname "$f")/$t" ;; esac
    [ -f "$t" ] || _sc_fail unit-file-missing "$t"
  done < <(_sc_wants "$1" "$2")
}

# the app folder for root R (see the header)
sterile_app_dir() { # root
  if [ -n "${PILNK_DIR:-}" ]; then printf '%s\n' "$PILNK_DIR"
  elif [ -d "$1/home/pilnk-svc/pilnk" ]; then printf '%s\n' "$1/home/pilnk-svc/pilnk"
  else printf '%s\n' "$1/home/pilnk/pilnk"; fi
}
# every PiLNK clone on root R: the app folder, then the build clone if separate
sterile_clones() { # root
  local d; d=$(sterile_app_dir "$1"); printf '%s\n' "$d"
  [ "$d" != "$1/home/pilnk/pilnk" ] && [ -d "$1/home/pilnk/pilnk" ] && printf '%s\n' "$1/home/pilnk/pilnk"
  return 0
}

# #823: is this card Raspberry Pi OS Lite? 4 Dec run 7 built an image from the
# desktop release (pi-gen stage4: lightdm, wayvnc with its private keys); only
# the laptop verifier caught it, after build, sterilise and save.
#   pilnk_desktop_base RPI_ISSUE DPKG_STATUS
#   0  Lite: pi-gen stage2 and no desktop package installed (prints nothing)
#   1  desktop: a later stage, or lightdm / wayvnc / rpd-* installed
#   2  cannot tell: no rpi-issue, no stage in it, or no readable status file
# Prints one line saying why for 1 and 2. Package names only, nothing else.
pilnk_desktop_base() { # rpi-issue dpkg-status
  local issue="$1" status="$2" stage="" pkgs="" why=""
  if [ -r "$issue" ]; then
    stage=$(grep -oE '(^|[^a-z])stage[0-9]+' "$issue" 2>/dev/null | grep -oE 'stage[0-9]+' | tail -n 1)
  fi
  if [ -f "$status" ] && [ -r "$status" ]; then
    pkgs=$(awk 'BEGIN { RS = ""; FS = "\n"; n = 0; out = "" }
      { p = ""; s = ""
        for (i = 1; i <= NF; i++) {
          if ($i ~ /^Package: /) p = substr($i, 10)
          else if ($i ~ /^Status: /) s = substr($i, 9)
        }
        if (s ~ / (installed|half-installed|unpacked|half-configured|triggers-awaited|triggers-pending)$/ &&
            (p == "lightdm" || p == "wayvnc" || p ~ /^rpd-/) && !(p in seen)) {
          seen[p] = 1; if (n < 5) out = out (n ? ", " : "") p; n++
        } }
      END { if (n) print out }' "$status" 2>/dev/null)
  fi
  if [ -n "$stage" ] && [ "$stage" != stage2 ]; then why="/etc/rpi-issue says $stage"; fi
  if [ -n "$pkgs" ]; then why="${why:+$why; }desktop packages installed: $pkgs"; fi
  if [ -n "$why" ]; then echo "$why"; return 1; fi
  if [ ! -r "$issue" ]; then echo "no readable /etc/rpi-issue"; return 2; fi
  if [ -z "$stage" ]; then echo "no pi-gen stage in /etc/rpi-issue"; return 2; fi
  if [ ! -f "$status" ] || [ ! -r "$status" ]; then echo "could not read dpkg's package list"; return 2; fi
  return 0
}

sterile_check() {
  local R="${1%/}" B="${2%/}" D home h f u st C BASE
  _SC_N=0; _SC_R="$R"
  D=$(sterile_app_dir "$R")

  # -- logins
  _sc_none_matching ssh-hostkeys "$R/etc/ssh" -maxdepth 1 -name 'ssh_host_*'
  for home in "$R"/home/* "$R/root"; do
    [ -d "$home" ] || continue
    _sc_none_matching authorized-keys "$home" -maxdepth 3 -name authorized_keys
  done
  for u in ssh.service sshd.service ssh.socket; do
    while IFS= read -r f; do _sc_fail ssh-enabled "$f"; done < <(_sc_wants "$R" "$u")
  done
  _sc_absent ssh-enabled "$R/etc/systemd/system/sshd.service" "$B/ssh" "$B/ssh.txt"
  if [ -f "$R/etc/shadow" ]; then
    st=$(awk -F: '$1=="pilnk"{print "E" substr($2,1,1)}' "$R/etc/shadow" 2>/dev/null)
    [ "$st" = "E!" ] || _sc_fail shadow-locked "$R/etc/shadow"
  else
    _sc_fail shadow-locked "$R/etc/shadow"
  fi

  # -- cloud-init
  _sc_absent cloud-init-seed "$B/user-data" "$B/network-config" "$B/meta-data"
  [ -e "$R/etc/cloud/cloud-init.disabled" ] || _sc_fail cloud-init-enabled "$R/etc/cloud/cloud-init.disabled"
  _sc_absent cloud-init-state "$R/var/lib/cloud"
  _sc_absent netplan-cloud-init "$R/etc/netplan/50-cloud-init.yaml"

  # -- network
  _sc_dir_empty nm-connections "$R/etc/NetworkManager/system-connections"
  _sc_dir_empty nm-connections "$R/run/NetworkManager/system-connections"
  _sc_none_matching netplan-nm "$R/etc/netplan" -maxdepth 1 -name '90-NM-*.yaml'
  _sc_none_matching wpa-supplicant "$R/etc/wpa_supplicant" -maxdepth 1 -name '*.conf'
  _sc_absent wpa-supplicant "$B/wpa_supplicant.conf"
  # Debian's example configs hold example passphrases (raw psk= false positives)
  _sc_absent wpa-examples "$R/usr/share/doc/wpasupplicant/examples"
  for f in "$R/var/lib/NetworkManager" "$R/var/lib/dhcp" "$R/var/lib/dhcpcd"; do
    _sc_none_matching dhcp-lease "$f" -maxdepth 2 -name '*.lease*'
  done
  # NetworkManager's own state (seen-bssids, timestamps, NetworkManager.state,
  # secret_key, ...) can name networks and access points; any file there fails
  # (leases are dhcp-lease above). Names only, never opened.
  _sc_none_matching nm-state "$R/var/lib/NetworkManager" -mindepth 1 -maxdepth 1 ! -type d ! -name '*.lease*'

  # -- identity
  [ ! -s "$R/etc/machine-id" ] || _sc_fail machine-id "$R/etc/machine-id"
  _sc_absent machine-id "$R/var/lib/dbus/machine-id"

  # -- traces
  _sc_dir_empty journal "$R/var/log/journal"
  for f in wtmp btmp lastlog; do
    [ ! -s "$R/var/log/$f" ] || _sc_fail logs "$R/var/log/$f"
  done
  _sc_dir_empty logs "$R/var/lib/lastlog"
  _sc_dir_empty logs "$R/var/lib/wtmpdb"
  _sc_absent tailscale-state "$R/var/lib/tailscale"
  _sc_absent zero-file "$R/.pilnk-zero" "$B/.pilnk-zero"
  # swap holds whatever RAM was paged out while the card was built (keys
  # included) and the zero-fill can't reach it; rpi-swap makes a fresh one at boot
  _sc_absent swap-file "$R/var/swap" "$R/swapfile"
  _sc_absent sterilise-failed "$B/pilnk-sterilise-failed.txt"
  for home in "$R"/home/* "$R/root"; do
    [ -d "$home" ] || continue
    for h in .bash_history .zsh_history .sh_history .python_history .lesshst .local/state/lesshst \
             .local/share/nano .viminfo .node_repl_history; do
      _sc_absent history "$home/$h"
    done
    for h in .cache .ssh .gitconfig .wget-hsts; do
      _sc_absent home-traces "$home/$h"
    done
    for h in sterile-patches build.log .sudo_as_admin_successful; do
      _sc_absent build-leftovers "$home/$h"
    done
  done

  # -- PiLNK
  if [ -f "$D/config.json" ] && [ -f "$STERILE_TEMPLATE" ]; then
    cmp -s "$D/config.json" "$STERILE_TEMPLATE" || _sc_fail config-json "$D/config.json"
  else
    _sc_fail config-json "$D/config.json"
  fi
  while IFS= read -r C; do
    _sc_absent secret-key "$C/.secret_key"
    _sc_absent git-reflog "$C/.git/logs"
    # a [user] section in the clone's config is a git identity (name/email); only
    # the section header is matched, the values are never read out
    if [ -f "$C/.git/config" ] && grep -qiE '^[[:space:]]*\[user([[:space:]]|\])' "$C/.git/config" 2>/dev/null; then
      _sc_fail git-identity "$C/.git/config"
    fi
    _sc_absent update-log "$C/update.log"
    _sc_absent ota-state "$C/ota_state.json"
    _sc_absent no-receiver "$C/.no_receiver"
    _sc_dir_empty capsules "$C/capsules"
    _sc_dir_empty history-data "$C/history"
    _sc_none_matching history-data "$C" -maxdepth 1 -name 'history_day.json*'
    [ "$C" != "$D" ] && _sc_absent build-clone-config "$C/config.json"
  done < <(sterile_clones "$R")

  # -- root's signed copy (Part B phase 2 images)
  BASE="$R/var/lib/pilnk"
  if [ -e "$BASE/current" ]; then
    [ -f "$BASE/state/image-hold" ] || _sc_fail root-not-held "$BASE/state/image-hold"
    python3 -I -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1])).get("switched") is True else 1)' \
      "$BASE/state/status.json" 2>/dev/null || _sc_fail root-not-switched "$BASE/state/status.json"
    _sc_none_matching root-temp "$BASE/state" -mindepth 1 -maxdepth 1 \( -name 'release.*' -o -name 'render.*' \)
    if [ -f "$R/usr/local/sbin/pilnk-firstboot" ] \
       && ! grep -qxF 'ROOT_CODE="${PILNK_ROOT_CODE:-/var/lib/pilnk/current}"' "$R/usr/local/sbin/pilnk-firstboot"; then
      _sc_fail firstboot-root-code "$R/usr/local/sbin/pilnk-firstboot"
    fi
  fi
  _sc_dir_empty transcripts "$R/home/pilnk/atc-stt"
  _sc_absent firstboot-markers "$R/var/lib/pilnk-firstboot"
  _sc_absent firstboot-log "$R/var/log/pilnk-firstboot.log"
  _sc_absent wifi-setup-log "$R/var/log/pilnk-wifi-setup.log"
  _sc_absent wifi-setup-log "$R/var/log/pilnk-wifi-setup.log.1"
  _sc_absent card-settings-leftovers "$R/var/lib/pilnk/card-hostname" "$R/var/log/pilnk-card-settings.log" \
    "$B/pilnk-card-settings.txt"

  # -- receiver
  # a pin is --device N / --device=N; wiedehopf's stock --device-type is not one
  if [ -f "$R/etc/default/readsb" ] && grep -qE -- '--device[ =]' "$R/etc/default/readsb" 2>/dev/null; then
    _sc_fail readsb-device "$R/etc/default/readsb"
  fi
  _sc_absent pilnkradio-config "$R/etc/pilnkradio/config.json"
  _sc_absent udev-rule "$R/etc/udev/rules.d/99-pilnk-v4.rules"
  if [ -d "$R/etc/udev/rules.d" ]; then
    while IFS= read -r -d '' f; do
      if grep -qE 'ATTRS?\{serial\}' "$f" 2>/dev/null; then _sc_fail udev-rule "$f"; fi
    done < <(find "$R/etc/udev/rules.d" -maxdepth 1 -name '*.rules' -print0 2>/dev/null)
  fi

  # -- armed for first boot
  local W="$R/etc/systemd/system/multi-user.target.wants"
  _sc_enabled "$R" pilnk-firstboot.service || _sc_fail firstboot-enabled "$W/pilnk-firstboot.service"
  _sc_enabled "$R" pilnk-wifi-setup.service || _sc_fail wifi-setup-enabled "$W/pilnk-wifi-setup.service"
  _sc_unit_files "$R" pilnk-firstboot.service
  _sc_enabled "$R" pilnk-card-settings.service || _sc_fail card-settings-enabled "$W/pilnk-card-settings.service"
  _sc_unit_files "$R" pilnk-wifi-setup.service
  _sc_unit_files "$R" pilnk-card-settings.service
  while IFS= read -r f; do _sc_fail pilnk-enabled "$f"; done < <(_sc_wants "$R" pilnk.service)
  while IFS= read -r f; do _sc_fail readsb-enabled "$f"; done < <(_sc_wants "$R" readsb.service)
  # the ATC engine has no config until first boot writes it; enabled it would crash-loop
  while IFS= read -r f; do _sc_fail pilnkradio-enabled "$f"; done < <(_sc_wants "$R" pilnkradio.service)
  # root's build area (sources, objects, the rtl-sdr-blog clone's reflog with
  # the build card's name) is rebuilt on demand; the image ships it empty
  _sc_none_matching root-build-leftovers "$R/var/lib/pilnk/build" -mindepth 1 -maxdepth 1

  local n=$_SC_N
  [ "$n" -gt 255 ] && n=255
  return "$n"
}
