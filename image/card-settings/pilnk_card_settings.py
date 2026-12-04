#!/usr/bin/env python3
"""PiLNK OS owner card settings (#816).

Reads the cloud-init style files that Inkpot or Raspberry Pi Imager put on the boot
partition (user-data, network-config) and applies a fixed list of settings: Wi-Fi,
hostname, the owner's user, SSH and time zone. cloud-init stays disabled on PiLNK OS;
nothing from the card is ever executed (runcmd, write_files, bootcmd, packages ... are
only named in the report as skipped).

Never logs, prints or passes on a command line: passwords, hashes, Wi-Fi passwords,
SSH keys. Secrets go to tools on stdin or into root-only files.
"""
import os
import re
import stat
from dataclasses import dataclass, field

try:
    import yaml
except ImportError:  # the report says so; nothing is applied
    yaml = None

BOOT = "/boot/firmware"
MAX_BYTES = 65536
MAX_KEYS = 16

HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
TZ_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
HASH_PREFIXES = ("$6$", "$y$", "$5$")
KEY_PREFIXES = ("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-", "sk-")
SUDO_NOPASSWD = "ALL=(ALL) NOPASSWD:ALL"
REFUSED_USERS = ("root", "pilnk-svc")
REGDOM = "cfg80211.ieee80211_regdom="

UD_READ = {"hostname", "users", "user", "timezone", "ssh_pwauth", "enable_ssh"}
UD_PAST = {"manage_etc_hosts"}
USER_READ = {"name", "passwd", "plain_text_passwd", "lock_passwd", "ssh_authorized_keys", "sudo"}
USER_PAST = {"groups", "shell", "gecos"}
NET_PAST = {"version", "renderer", "ethernets"}
IFACE_PAST = {"dhcp4", "dhcp6", "optional"}


@dataclass
class Wifi:
    ssid: bytes
    kind: str            # "psk" (8-63 chars), "hex" (64-hex key) or "open"
    secret: object       # str, or None when open
    hidden: bool
    country: object      # two upper-case letters or None


@dataclass
class User:
    name: str
    pw_hash: object = None
    pw_plain: object = None
    locked: bool = False
    keys: list = field(default_factory=list)
    sudo: object = None  # "nopasswd", "password" or None (absent)


@dataclass
class Settings:
    hostname: object = None
    user: object = None
    ssh_request: bool = False
    ssh_off: bool = False
    ssh_pwauth: object = None
    timezone: object = None
    wifi: object = None


# ---------------------------------------------------------------- reading
def _read_one(path, name, problems):
    """Text of a regular file at most MAX_BYTES, UTF-8; None (and a problem) otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError:
        problems.append("%s: not read (%s)" % (name, "symlink" if os.path.islink(path) else "cannot open"))
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            problems.append("%s: not read (not a regular file)" % name)
            return None
        if st.st_size > MAX_BYTES:
            problems.append("%s: not read (too big, over 64 KB)" % name)
            return None
        data = b""
        while len(data) <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_BYTES:
            problems.append("%s: not read (too big, over 64 KB)" % name)
            return None
    finally:
        os.close(fd)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        problems.append("%s: not read (not UTF-8 text)" % name)
        return None


def _load(text, name, problems):
    if text is None:
        return None
    if yaml is None:
        problems.append("%s: not read (PyYAML is missing)" % name)
        return None
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        problems.append("%s: not read (not valid YAML)" % name)
        return None
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        problems.append("%s: not read (not a mapping of settings)" % name)
        return None
    return doc


def read_files(boot_dir=BOOT):
    """({"user-data", "network-config", "network-config-text", "cmdline"}, problems). Names only in problems."""
    problems = []
    ud_text = _read_one(os.path.join(boot_dir, "user-data"), "user-data", problems)
    if ud_text is not None and not ud_text.startswith("#cloud-config"):
        problems.append("user-data: not read (first line is not #cloud-config)")
        ud_text = None
    nc_text = _read_one(os.path.join(boot_dir, "network-config"), "network-config", problems)
    cmd = _read_one(os.path.join(boot_dir, "cmdline.txt"), "cmdline.txt", []) or ""
    docs = {
        "user-data": _load(ud_text, "user-data", problems),
        "network-config": _load(nc_text, "network-config", problems),
        "network-config-text": nc_text,
        "cmdline": cmd,
    }
    return docs, problems


# ---------------------------------------------------------------- SSIDs
def _octet_mode(raw):
    """Imager writes an SSID that is not valid UTF-8 with one \\xHH per byte, so a \\x escape
    of A0 or above (and no literal non-ASCII) means the escapes are bytes, not code points.
    Known limit: an SSID whose only high bytes are 80-9F reads as UTF-8 code points."""
    if any(ord(c) > 0x7F for c in raw):
        return False
    i, high = 0, False
    while i < len(raw):
        if raw[i] == "\\" and i + 1 < len(raw):
            if raw[i + 1] == "x" and re.match(r"[0-9a-fA-F]{2}", raw[i + 2:i + 4]):
                if int(raw[i + 2:i + 4], 16) >= 0xA0:
                    high = True
                i += 4
                continue
            i += 2
            continue
        i += 1
    return high


def ssid_bytes(value, raw=None, style=None):
    """The exact SSID octets for a parsed YAML key (see _octet_mode)."""
    if style == '"' and raw is not None and _octet_mode(raw) and all(ord(c) <= 0xFF for c in value):
        return value.encode("latin-1")
    return value.encode("utf-8")


def _raw_ssid_keys(text):
    """{parsed key: (raw source text, style)} for every access-points key in network-config."""
    out = {}
    if not text or yaml is None:
        return out
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return out

    def child(node, key):
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if isinstance(k, yaml.ScalarNode) and k.value == key:
                    return v
        return None

    wifis = child(child(root, "network"), "wifis")
    if isinstance(wifis, yaml.MappingNode):
        for _k, iface in wifis.value:
            aps = child(iface, "access-points")
            if isinstance(aps, yaml.MappingNode):
                for k, _v in aps.value:
                    if isinstance(k, yaml.ScalarNode):
                        out.setdefault(k.value, (text[k.start_mark.index:k.end_mark.index], k.style))
    return out


# ---------------------------------------------------------------- parsing
def _str(v):
    return v if isinstance(v, str) else None


def _clean_line(s):
    return isinstance(s, str) and not any(c in s for c in "\n\r\0")


def _parse_user(raw, problems, skipped):
    if not isinstance(raw, dict):
        problems.append("user: not read (not a mapping)")
        return None
    for k in raw:
        if k not in USER_READ and k not in USER_PAST:
            skipped.append("user.%s" % k)
    name = _str(raw.get("name"))
    if not name or not USER_RE.match(name):
        problems.append("user: name is not a valid Linux user name")
        return None
    if name in REFUSED_USERS:
        problems.append("user: %s is refused (system account)" % name)
        return None
    u = User(name)
    u.locked = raw.get("lock_passwd") is True
    pw = raw.get("passwd")
    if pw is not None:
        if isinstance(pw, str) and pw.startswith(HASH_PREFIXES) and not any(c in pw for c in " \t\n\r\0:"):
            u.pw_hash = pw
        else:
            problems.append("user: password is not a supported hash ($6$, $y$ or $5$); not set")
    plain = raw.get("plain_text_passwd")
    if plain is not None:
        if isinstance(plain, str) and 0 < len(plain) <= 256 and _clean_line(plain):
            if u.pw_hash is None:
                u.pw_plain = plain
        else:
            problems.append("user: plain_text_passwd is not usable; not set")
    if u.locked and (u.pw_hash or u.pw_plain):
        problems.append("user: lock_passwd is true, so the password is not set")
        u.pw_hash = u.pw_plain = None
    keys = raw.get("ssh_authorized_keys")
    if keys is not None:
        if isinstance(keys, str):
            keys = [keys]
        if not isinstance(keys, list):
            problems.append("user: ssh_authorized_keys is not a list; no keys installed")
            keys = []
        for k in keys:
            if (isinstance(k, str) and _clean_line(k) and k.strip().startswith(KEY_PREFIXES)
                    and len(k) <= 16384):
                u.keys.append(k.strip())
            else:
                problems.append("user: one SSH key is not a single public key line; dropped")
        if len(u.keys) > MAX_KEYS:
            problems.append("user: more than %d SSH keys; the first %d kept" % (MAX_KEYS, MAX_KEYS))
            u.keys = u.keys[:MAX_KEYS]
    if "sudo" in raw:
        sv = raw.get("sudo")
        if sv is None or sv is False:
            u.sudo = "password"
        elif isinstance(sv, str) and sv.strip() == SUDO_NOPASSWD:
            u.sudo = "nopasswd"
        elif isinstance(sv, list) and [x for x in sv if isinstance(x, str)] == [SUDO_NOPASSWD]:
            u.sudo = "nopasswd"
        else:
            problems.append("user: sudo rule not supported; sudo asks for the password")
            u.sudo = "password"
    return u


def _parse_wifi(net, nc_text, cmdline, problems, skipped):
    if not isinstance(net, dict):
        return None
    for k in net:
        if k != "wifis" and k not in NET_PAST:
            skipped.append("network.%s" % k)
    wifis = net.get("wifis")
    if not wifis:
        return None
    if not isinstance(wifis, dict):
        problems.append("wifi: not read (wifis is not a mapping)")
        return None
    iface = wifis.get("wlan0") if "wlan0" in wifis else next(iter(wifis.values()))
    if len(wifis) > 1:
        problems.append("wifi: more than one Wi-Fi interface; only one is used")
    if not isinstance(iface, dict):
        problems.append("wifi: not read (interface is not a mapping)")
        return None
    for k in iface:
        if k not in ("access-points", "regulatory-domain") and k not in IFACE_PAST:
            skipped.append("wifi.%s" % k)
    country = None
    rd = iface.get("regulatory-domain")
    if rd is not None:
        if isinstance(rd, str) and re.match(r"^[A-Za-z]{2}$", rd):
            country = rd.upper()
        else:
            problems.append("wifi: country is not two letters; not set")
    if country is None:
        m = re.search(r"(?:^|\s)" + re.escape(REGDOM) + r"([A-Za-z]{2})(?=\s|$)", cmdline or "")
        if m:
            country = m.group(1).upper()
    aps = iface.get("access-points")
    if not isinstance(aps, dict) or not aps:
        problems.append("wifi: no network named")
        return None
    if len(aps) > 1:
        problems.append("wifi: more than one network; only the first is saved")
    key, ap = next(iter(aps.items()))
    if not isinstance(key, str):
        key = str(key)
    raw, style = _raw_ssid_keys(nc_text).get(key, (None, None))
    ssid = ssid_bytes(key, raw, style)
    if not 1 <= len(ssid) <= 32:
        problems.append("wifi: network name must be 1 to 32 bytes; not saved")
        return None
    if ap is None:
        ap = {}
    if not isinstance(ap, dict):
        problems.append("wifi: network settings are not a mapping; not saved")
        return None
    hidden = ap.get("hidden") is True
    pw = ap.get("password")
    auth = ap.get("auth")
    if pw is None and isinstance(auth, dict):
        pw = auth.get("password")
        if pw is None and str(auth.get("key-management", "")).lower() not in ("", "none"):
            problems.append("wifi: security type not supported; not saved")
            return None
    if pw is None:
        return Wifi(ssid, "open", None, hidden, country)
    if not isinstance(pw, str):
        pw = str(pw) if isinstance(pw, int) else None
    if pw is not None and HEX64_RE.match(pw):
        return Wifi(ssid, "hex", pw.lower(), hidden, country)
    if pw is not None and 8 <= len(pw) <= 63 and all(0x20 <= ord(c) <= 0x7E for c in pw):
        return Wifi(ssid, "psk", pw, hidden, country)
    problems.append("wifi: password must be 8 to 63 characters or a 64-hex key; not saved")
    return None


def parse(docs, zoneinfo_dir="/usr/share/zoneinfo"):
    """(Settings, skipped key names, problems). Nothing here touches the system."""
    s, skipped, problems = Settings(), [], []
    ud = docs.get("user-data") or {}
    for k in ud:
        if k not in UD_READ and k not in UD_PAST:
            skipped.append(str(k))

    h = ud.get("hostname")
    if h is not None:
        if isinstance(h, str) and HOST_RE.match(h):
            s.hostname = h
        else:
            problems.append("hostname: not a valid name (letters, digits, hyphens, 1-63); not set")

    raw_user = None
    if "user" in ud:
        raw_user = ud.get("user")
    elif "users" in ud:
        lst = ud.get("users")
        lst = [x for x in (lst if isinstance(lst, list) else []) if isinstance(x, dict)]
        if lst:
            raw_user = lst[0]
            if len(lst) > 1:
                problems.append("user: more than one user; only the first is set up")
    if raw_user is not None:
        s.user = _parse_user(raw_user, problems, skipped)

    pa = ud.get("ssh_pwauth")
    if pa is not None:
        if isinstance(pa, bool):
            s.ssh_pwauth = pa
        else:
            problems.append("ssh: ssh_pwauth is not true or false; ignored")
    es = ud.get("enable_ssh")
    s.ssh_off = es is False
    s.ssh_request = es is True or s.ssh_pwauth is True or bool(s.user and s.user.keys)

    tz = ud.get("timezone")
    if tz is not None:
        if (isinstance(tz, str) and TZ_RE.match(tz) and ".." not in tz.split("/")
                and os.path.isfile(os.path.join(zoneinfo_dir, tz))):
            s.timezone = tz
        else:
            problems.append("time zone: not a known zone name; not set")

    nc = docs.get("network-config") or {}
    for k in nc:
        if k != "network":
            skipped.append("network-config.%s" % k)
    s.wifi = _parse_wifi(nc.get("network"), docs.get("network-config-text"), docs.get("cmdline"),
                         problems, skipped)
    return s, skipped, problems
