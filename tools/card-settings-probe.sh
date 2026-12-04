#!/bin/bash
# Card settings (#816) Task 0 probe. Run as root on a Raspberry Pi OS Trixie card
# (the RUNBOOK build card is fine). Adds four test Wi-Fi profiles for networks
# that do not exist, loads them, then deletes them. Prints no secrets.
set -u
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
ok(){ printf 'PASS %s\n' "$1"; }; no(){ printf 'FAIL %s\n' "$1"; }
D=/etc/NetworkManager/system-connections
python3 -c 'import yaml,configparser;print(yaml.__version__)' >/tmp/p.$$ 2>&1 && ok "yaml $(cat /tmp/p.$$)" || no "yaml: $(cat /tmp/p.$$)"
for t in nmcli raspi-config rfkill hostnamectl timedatectl chpasswd useradd usermod visudo ssh-keygen; do
  command -v "$t" >/dev/null && ok "have $t" || no "missing $t"; done
echo "INFO nmcli $(nmcli -v | head -1)"
echo "INFO wifi country now: $(raspi-config nonint get_wifi_country 2>&1)"
grep -q do_wifi_country "$(command -v raspi-config)" && ok "raspi-config has do_wifi_country" || no "no do_wifi_country"
mk(){ # name ssid-line extra-sections
  umask 077; printf '[connection]\nid=%s\ntype=wifi\ninterface-name=wlan0\nautoconnect=false\nautoconnect-priority=10\n\n[wifi]\nmode=infrastructure\n%s\n%b\n[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n' "$1" "$2" "$3" > "$D/$1.nmconnection"; }
mk pilnk-probe-psk  'ssid=PiLNK Probe One' 'hidden=true\n\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=\\sprobe"pass\\\\word$x\n'
mk pilnk-probe-hex  'ssid=café' '\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff\n'
mk pilnk-probe-open 'ssid=PiLNK Probe Open' ''
mk pilnk-probe-byte 'ssid=255;' ''
for n in psk hex open byte; do
  if nmcli connection load "$D/pilnk-probe-$n.nmconnection" && nmcli -t -f NAME connection show | grep -qx "pilnk-probe-$n"; then
    ok "keyfile load $n ($(nmcli -g 802-11-wireless.ssid,802-11-wireless.hidden connection show pilnk-probe-$n | tr '\n' ' '))"
  else no "keyfile load $n"; fi
done
[ "$(nmcli -s -e no -g 802-11-wireless-security.psk connection show pilnk-probe-psk)" = ' probe"pass\word$x' ] && ok "psk escapes read back exact" || no "psk escapes differ"
for n in psk hex open byte; do nmcli connection delete "pilnk-probe-$n" >/dev/null 2>&1; rm -f "$D/pilnk-probe-$n.nmconnection"; done
nmcli -t -f NAME connection show | grep -q pilnk-probe && no "cleanup left a profile" || ok "cleanup"
rm -f /tmp/p.$$
