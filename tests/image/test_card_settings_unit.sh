#!/bin/bash
# #816 Task 3: the pilnk-card-settings unit file.
. "$(dirname "$0")/lib.sh"
U="$REPO/image/card-settings/pilnk-card-settings.service"
BUILD="$REPO/image/pilnk-image-build.sh"
ok "unit exists" "[ -f '$U' ]"
ok "Before= firstboot and wifi-setup" "grep -qE '^Before=.*pilnk-firstboot\.service' '$U' && grep -qE '^Before=.*pilnk-wifi-setup\.service' '$U'"
ok "After= + Wants= NetworkManager" "grep -qE '^After=.*NetworkManager\.service' '$U' && grep -qx 'Wants=NetworkManager.service' '$U'"
ok "runs only when a settings file is there (both | conditions)" \
   "grep -qx 'ConditionPathExists=|/boot/firmware/user-data' '$U' && grep -qx 'ConditionPathExists=|/boot/firmware/network-config' '$U'"
ok "oneshot, python3 on the installed path" "grep -qx 'Type=oneshot' '$U' && grep -qx 'ExecStart=/usr/bin/python3 /usr/local/lib/pilnk/pilnk_card_settings.py' '$U'"
ok "the build installs the module where ExecStart looks" "grep -q '/usr/local/lib/pilnk/pilnk_card_settings.py' '$BUILD'"
ok "WantedBy multi-user" "grep -qx 'WantedBy=multi-user.target' '$U'"
ok "no cycle: firstboot + wifi-setup do not order After= card settings the wrong way" \
   "! grep -q 'Before=.*pilnk-card-settings' '$REPO/image/firstboot/pilnk-firstboot.service' '$REPO/image/wifi-setup/pilnk-wifi-setup.service'"
ok "module compiles" "python3 -m py_compile '$REPO/image/card-settings/pilnk_card_settings.py'"
ok "module runs as a script (main guard)" "grep -q '^if __name__ == \"__main__\":' '$REPO/image/card-settings/pilnk_card_settings.py'"
