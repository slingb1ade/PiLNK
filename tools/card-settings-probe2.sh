#!/bin/bash
# Card settings (#816) Task 0 follow-up: does NetworkManager read the escaped psk exactly?
# probe 1 compared against nmcli's terse output, which escapes '\' itself. This reads it back
# both ways. The password here is a fake test value for a network that does not exist.
set -u
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
D=/etc/NetworkManager/system-connections; F="$D/pilnk-probe-psk.nmconnection"
umask 077
printf '[connection]\nid=pilnk-probe-psk\ntype=wifi\ninterface-name=wlan0\nautoconnect=false\n\n[wifi]\nmode=infrastructure\nssid=PiLNK Probe One\nhidden=true\n\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=%s\n\n[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n' '\sprobe"pass\\word$x' > "$F"
echo "INFO file line: $(grep '^psk=' "$F")"
nmcli connection load "$F" || echo "FAIL load"
raw=$(nmcli -s -e no -g 802-11-wireless-security.psk connection show pilnk-probe-psk)
esc=$(nmcli -s -g 802-11-wireless-security.psk connection show pilnk-probe-psk)
echo "INFO read back, no escaping: [$raw]"
echo "INFO read back, terse escaping: [$esc]"
[ "$raw" = ' probe"pass\word$x' ] && echo "PASS psk escapes read back exact" || echo "FAIL psk escapes differ"
nmcli connection delete pilnk-probe-psk >/dev/null 2>&1; rm -f "$F"
nmcli -t -f NAME connection show | grep -q pilnk-probe && echo "FAIL cleanup left a profile" || echo "PASS cleanup"
