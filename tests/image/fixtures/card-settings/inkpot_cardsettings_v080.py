# Pinned copy of Inkpot v0.8.0 cardsettings.py (Codeberg 297ea68) used only to write test fixtures.
"""
Card settings (v0.8.0): a saved setup turned into the first-boot files of a Raspberry Pi OS Trixie card.

A setup is a plain dict:
    name, hostname, user, password_hash ("$6$..." SHA-512 crypt, never the password itself),
    ssh_on, ssh_password_login, ssh_key ("" = none),
    wifi: None (Ethernet only) or {"ssid", "secret", "secret_kind": "psk"|"passphrase"|"open", "hidden", "country"},
    timezone ("" = leave as the image has it)

Nothing here prints or logs a password, hash or Wi-Fi secret.
"""
import hashlib
import json
import os
import re
import subprocess

# ── What the Task 0 hardware probe settles (see docs/card-settings-spec.md, "Hardware answers") ──
SSH_ENABLE_SSH_KEY = True       # also write Pi OS's `enable_ssh: true` (runcmd is always written)
PSK_ON_DISK = "hex"             # "hex": store/write the 64-hex PSK; "passphrase": the typed Wi-Fi password
REGDOM_ON_CMDLINE = True        # also put cfg80211.ieee80211_regdom=<country> on the cmdline.txt line
NETWORK_RENDERER = "NetworkManager"   # Raspberry Pi OS uses NetworkManager

GROUPS = "adm, dialout, sudo, audio, video, plugdev, users, netdev, input, gpio, spi, i2c, render"
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_TZ = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_KEY_STARTS = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-")
_HOOK_PREFIXES = ("systemd.run=", "systemd.run_success_action=", "systemd.run_failure_action=")
_HOOK_UNIT = "systemd.unit=kernel-command-line.target"
_REGDOM = "cfg80211.ieee80211_regdom="


class SettingsError(ValueError):
    pass


def yq(s):
    """A YAML double-quoted scalar. A JSON string is valid YAML, and escapes every awkward character."""
    q = json.dumps(s, ensure_ascii=False)
    # JSON leaves these raw, but YAML reads U+0085/U+2028/U+2029 as line breaks and refuses U+007F-U+009F.
    return re.sub("[\x7f-\x9f\u2028\u2029]", lambda m: "\\u%04x" % ord(m.group()), q)


def hash_password(pw, salt=None, run=subprocess.run):
    """SHA-512 crypt, the `openssl passwd -6` format. The password goes in on stdin, never in argv."""
    argv = ["openssl", "passwd", "-6"] + (["-salt", salt] if salt else []) + ["-stdin"]
    try:
        r = run(argv, input=pw + "\n", capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError:
        raise SettingsError("openssl is missing (sudo apt install openssl)") from None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out.startswith("$6$"):
        raise SettingsError("openssl couldn't hash the password")
    return out


def wifi_psk(passphrase, ssid):
    """The 64-hex WPA PSK, as wpa_passphrase makes it."""
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid.encode(), 4096, 32).hex()


def validate(setup):
    """Plain problems, each starting with the field's name. An empty list means the setup is usable."""
    p = []
    if not (setup.get("name") or "").strip():
        p.append("name: give the setup a name")
    if not _HOST.match(setup.get("hostname") or ""):
        p.append("hostname: 1 to 63 letters, digits or hyphens, not starting or ending with a hyphen")
    user = setup.get("user") or ""
    if not _USER.match(user) or user == "root":
        p.append("user name: lowercase letters, digits, - or _, starting with a letter (and not root)")
    if not (setup.get("password_hash") or "").startswith("$6$"):
        p.append("password: type a login password")
    key = setup.get("ssh_key") or ""
    if key and ("\n" in key or "\r" in key or not key.startswith(_KEY_STARTS)):
        p.append("SSH key: paste one public key on one line (it starts ssh-ed25519, ssh-rsa or ecdsa-sha2-)")
    if setup.get("ssh_on") and not (setup.get("ssh_password_login") or key):
        p.append("SSH: allow password login or add a public key, or there's no way in")
    tz = setup.get("timezone") or ""
    if tz and (not _TZ.match(tz) or ".." in tz):
        p.append("time zone: a name like Pacific/Auckland")
    w = setup.get("wifi")
    if w is not None:
        ssid = w.get("ssid") or ""
        if not 1 <= len(ssid.encode()) <= 32:
            p.append("Wi-Fi name: 1 to 32 bytes")
        kind, secret = w.get("secret_kind"), w.get("secret") or ""
        if kind == "psk":
            if not _HEX64.match(secret):
                p.append("Wi-Fi password: type it again")
        elif kind == "passphrase":
            if not 8 <= len(secret) <= 63:
                p.append("Wi-Fi password: 8 to 63 characters (or tick Open network)")
        elif kind != "open":
            p.append("Wi-Fi password: type it again")
        if not re.match(r"^[A-Za-z]{2}$", w.get("country") or ""):
            p.append("country: the two-letter code, like NZ")
    return p


def numbered_hostnames(base, n):
    """base, base-2, base-3 … always valid: the base is trimmed so the number still fits in 63."""
    out = []
    for i in range(n):
        suffix = "" if i == 0 else f"-{i + 1}"
        out.append(base[:63 - len(suffix)].rstrip("-") + suffix)
    return out


def render_user_data(setup, hostname):
    lines = [
        "#cloud-config",
        "# Written by Inkpot. Holds a password hash; it stays on the card, so keep the card private.",
        f"hostname: {yq(hostname)}",
        "manage_etc_hosts: true",
    ]
    if setup.get("timezone"):
        lines.append(f"timezone: {yq(setup['timezone'])}")
    lines += [
        "users:",
        f"  - name: {yq(setup['user'])}",
        f"    groups: [{GROUPS}]",
        "    shell: /bin/bash",
        "    lock_passwd: false",
        f"    passwd: {yq(setup['password_hash'])}",
        '    sudo: "ALL=(ALL) NOPASSWD:ALL"',
    ]
    if setup.get("ssh_on"):
        if setup.get("ssh_key"):
            lines.append(f"    ssh_authorized_keys: [{yq(setup['ssh_key'])}]")
        lines.append(f"ssh_pwauth: {'true' if setup.get('ssh_password_login') else 'false'}")
        if SSH_ENABLE_SSH_KEY:
            lines.append("enable_ssh: true")
        lines += ["runcmd:", "  - [systemctl, enable, --now, ssh]"]
    return ("\n".join(lines) + "\n").encode()


def render_network_config(setup):
    lines = ["network:", "  version: 2"]
    if NETWORK_RENDERER:
        lines.append(f"  renderer: {NETWORK_RENDERER}")
    lines += ["  ethernets:", "    eth0:", "      dhcp4: true", "      optional: true"]
    w = setup.get("wifi")
    if w is not None:
        lines += ["  wifis:", "    wlan0:", "      dhcp4: true", "      optional: true",
                  f"      regulatory-domain: {yq(w['country'].upper())}",
                  "      access-points:"]
        ap = []
        if w.get("secret_kind") != "open":
            ap.append(f"          password: {yq(w['secret'])}")
        if w.get("hidden"):
            ap.append("          hidden: true")
        if ap:
            lines.append(f"        {yq(w['ssid'])}:")
            lines += ap
        else:
            lines.append(f"        {yq(w['ssid'])}: {{}}")
    return ("\n".join(lines) + "\n").encode()


def edit_cmdline(text, country):
    """Take Imager's old first-boot hook off the cmdline.txt line and (if REGDOM_ON_CMDLINE) set the
    Wi-Fi country. Every other byte, the order of tokens and the line ending stay exactly as they were."""
    body = text.rstrip("\r\n")
    ending = text[len(body):]
    set_regdom = bool(REGDOM_ON_CMDLINE and country)

    def drop(t):
        return t.startswith(_HOOK_PREFIXES) or t == _HOOK_UNIT or (set_regdom and t.startswith(_REGDOM))

    # Splitting on single spaces keeps double spaces as empty tokens, so untouched spacing survives the join.
    tokens = [t for t in body.split(" ") if not drop(t)]
    if set_regdom:
        tokens.append(_REGDOM + country.upper())
    return " ".join(tokens) + ending


def card_files(setup, hostname):
    """{"user-data": bytes, "network-config": bytes} for one card, or SettingsError naming the first problem."""
    probs = validate(dict(setup, hostname=hostname))
    if probs:
        raise SettingsError(probs[0])
    return {"user-data": render_user_data(setup, hostname), "network-config": render_network_config(setup)}
