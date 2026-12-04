#!/usr/bin/env python3
"""Writes the card settings test fixtures. Run from anywhere: python3 make_fixtures.py

inkpot/<case>: written by Inkpot 0.8's own render code (pinned copy alongside).
imager/<case>: written by hand line-for-line from Raspberry Pi Imager's
src/customization_generator.cpp (generateCloudInitUserData / generateCloudInitNetworkConfig).
All values are fake. Re-run and commit the output when either writer changes.
"""
import os, shutil, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import inkpot_cardsettings_v080 as ink  # noqa: E402

HASH6 = "$6$fakesalt$FAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASHFAKEHASH0"
HASHY = "$y$j9T$fakesalt$FAKEYESCRYPTFAKEYESCRYPTFAKEYESCRYPT01"
KEY1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE aj@laptop"
KEY2 = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQFAKEFAKEFAKEFAKEFAKE second@box"
PSK = "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0"
WIFI_PW = 'pa"ss\\w$rd one'
CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=deadbeef-02 rootfstype=ext4 fsck.repair=yes rootwait\n"


def put(case, files):
    d = os.path.join(HERE, case)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for name, data in files.items():
        with open(os.path.join(d, name), "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())


def inkpot(case, *, ssh_on=True, key=KEY1, pwlogin=False, wifi="psk", hidden=False, tz="Pacific/Auckland",
           user="aj", host="mypi", country="NZ", ssid="HomeNet"):
    setup = {"name": case, "hostname": host, "user": user, "password_hash": HASH6, "ssh_on": ssh_on,
             "ssh_password_login": pwlogin, "ssh_key": key if ssh_on else "", "timezone": tz, "wifi": None}
    if wifi:
        secret = {"psk": PSK, "passphrase": WIFI_PW, "open": ""}[wifi]
        setup["wifi"] = {"ssid": ssid, "secret": secret, "secret_kind": wifi, "hidden": hidden, "country": country}
    files = ink.card_files(setup, host)
    files["meta-data"] = b"instance-id: inkpot\n"
    files["cmdline.txt"] = ink.edit_cmdline(CMDLINE, country if wifi else "")
    put("inkpot/" + case, files)


def q(s):  # Imager's yamlEscapeString for the plain ASCII values used here
    return s.replace("\\", "\\\\").replace('"', '\\"')


def imager(case, *, ssh=True, pwauth=True, keys=(), passwd=HASH6, sudo_nopw=True, ssid_raw="HomeNet",
           wifi="psk", hidden=False, country="GB", host="mypi", user="aj", tz="Europe/London"):
    u = ["#cloud-config", f'hostname: "{q(host)}"', "manage_etc_hosts: true", "packages:", "- avahi-daemon",
         "apt:", "  preserve_sources_list: true", "  conf: |", "    Acquire {", '      Check-Date "false";',
         "    };", f'timezone: "{q(tz)}"', "keyboard:", "  model: pc105", '  layout: "gb"']
    has_keys = ssh and bool(keys)
    if passwd or has_keys:
        u += ["user:", f'  name: "{q(user)}"', "  shell: /bin/bash"]
        if passwd:
            u += ["  lock_passwd: false", f'  passwd: "{q(passwd)}"']
        else:
            u += ["  lock_passwd: true"]
        if has_keys:
            u += ["  ssh_authorized_keys:"] + [f'    - "{q(k)}"' for k in keys]
        u += ["  sudo: ALL=(ALL) NOPASSWD:ALL" if sudo_nopw else "  sudo: null"]
    if ssh:
        if pwauth:
            u += ["ssh_pwauth: true"]
        elif keys:
            u += ["ssh_pwauth: false"]
    run = []
    if ssh:
        run.append("  - [ systemctl, enable, --now, ssh ]")
    if sudo_nopw and (passwd or has_keys):
        run.append(f'  - [ sh, -c, "echo \'{user} ALL=(ALL) NOPASSWD:ALL\' >\'/etc/sudoers.d/010_{user}-nopasswd\'" ]')
    if run:
        u += ["runcmd:"] + run
    files = {"user-data": "\n".join(u) + "\n", "meta-data": "instance-id: rpi-imager\n"}
    cmd = CMDLINE.rstrip("\n")
    if wifi:
        n = ["network:", "  version: 2", "  ethernets:", "    eth0:", "      dhcp4: true", "      dhcp6: true",
             "      optional: true", "  wifis:", "    wlan0:", "      dhcp4: true",
             f'      regulatory-domain: "{country}"', "      access-points:", f'        "{ssid_raw}":']
        if hidden:
            n.append("          hidden: true")
        if wifi == "open":
            n += ["          auth:", "            key-management: none"]
        else:
            n.append(f'          password: "{PSK}"')
        n.append("      optional: true")
        files["network-config"] = "\n".join(n) + "\n"
    else:
        cmd += f" cfg80211.ieee80211_regdom={country}"
    files["cmdline.txt"] = cmd + "\n"
    put("imager/" + case, files)


def main():
    inkpot("wifi_key")
    inkpot("ethernet_only", wifi=None)
    inkpot("open", wifi="open")
    inkpot("hidden", hidden=True)
    inkpot("hexpsk", wifi="psk", ssid="Café Wi-Fi")
    inkpot("passphrase", wifi="passphrase")
    inkpot("ssh_password", key="", pwlogin=True)
    inkpot("no_ssh", ssh_on=False)
    imager("ssh_off", ssh=False)
    imager("ssh_password", pwauth=True)
    imager("ssh_key_locked", passwd="", pwauth=False, keys=(KEY1, KEY2))
    imager("sudo_null", sudo_nopw=False)
    imager("open", wifi="open")
    imager("hidden", hidden=True)
    imager("ssid_utf8", ssid_raw="café")
    imager("ssid_octets", ssid_raw="caf\\xe9")
    imager("ssid_c1", ssid_raw="a\\x85b")
    imager("yescrypt", passwd=HASHY)
    imager("no_wifi", wifi=None, country="US")
    print("fixtures written")


if __name__ == "__main__":
    main()
