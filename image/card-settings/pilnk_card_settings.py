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
    except Exception:  # noqa: BLE001 - e.g. RecursionError on very deep nesting
        problems.append("%s: not read (could not be parsed)" % name)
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
    except Exception:  # noqa: BLE001 - YAMLError, RecursionError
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
        problems.append("wifi: network name is not text (put it in quotes); not saved")
        return None
    raw, style = _raw_ssid_keys(nc_text).get(key, (None, None))
    try:
        ssid = ssid_bytes(key, raw, style)
    except UnicodeEncodeError:
        problems.append("wifi: network name is not valid text; not saved")
        return None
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
    if auth is not None:
        if not isinstance(auth, dict):
            problems.append("wifi: security settings are not a mapping; not saved")
            return None
        km = auth.get("key-management", "")
        km = km.lower() if isinstance(km, str) else None
        if pw is None:
            pw = auth.get("password")
        if km not in ("", "psk", "none") or (km == "none" and pw is not None):
            problems.append("wifi: security type not supported (WPA personal or open only); not saved")
            return None
    if pw is None:
        return Wifi(ssid, "open", None, hidden, country)
    if not isinstance(pw, str):
        problems.append("wifi: password is not text (put it in quotes); not saved")
        return None
    if HEX64_RE.match(pw):
        return Wifi(ssid, "hex", pw.lower(), hidden, country)
    if 8 <= len(pw) <= 63 and all(0x20 <= ord(c) <= 0x7E for c in pw):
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


# ---------------------------------------------------------------- applying
# Every apply_* returns a row (setting, "applied" | "skipped" | "failed", reason).
# Reasons are fixed text: never tool output, never a value from the card except the
# owner's own user name and the Wi-Fi country.
CON_NAME = "pilnk-owner-wifi"
CON_UUID = "6f0c6f1e-5a1c-5d3e-9b0a-8c1d2e3f4a5b"   # fixed, so a re-run replaces the same profile
OWNER_GROUPS = ("sudo", "adm", "dialout", "plugdev", "netdev", "video", "users", "input", "gpio")
SSHD_DROPIN = "etc/ssh/sshd_config.d/10-pilnk-owner.conf"
CARD_HOSTNAME = "var/lib/pilnk/card-hostname"
REPORT_BOOT = "pilnk-card-settings.txt"
REPORT_LOG = "var/log/pilnk-card-settings.log"
SEED_FILES = ("user-data", "network-config", "meta-data")
ZERO_CHUNK = 1 << 20


def _p(root, rel):
    return os.path.join(root or "/", rel)


def _call(run, argv, stdin=None):
    """One tool call; stdin carries any secret. Returns True when it exited 0."""
    kw = {"capture_output": True, "text": True, "timeout": 60}
    if stdin is not None:
        kw["input"] = stdin
    try:
        r = run(argv, **kw)
    except Exception:  # noqa: BLE001 - a missing tool is a failed step, not a crash
        return False
    return getattr(r, "returncode", 1) == 0


def _write(path, text, mode):
    """Write via a temp file in the same directory, created with its final mode, then rename."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".%s.tmp" % os.path.basename(path))
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _kf_escape(s):
    """GKeyFile string escape: backslash, every space (so leading/trailing ones survive), controls."""
    return (s.replace("\\", "\\\\").replace(" ", "\\s").replace("\n", "\\n")
            .replace("\t", "\\t").replace("\r", "\\r"))


def _kf_ssid(ssid):
    try:
        text = ssid.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if (text is None or ";" in text or text != text.strip() or "\\" in text
            or any(ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 for c in text)):
        return "".join("%d;" % b for b in ssid)
    return _kf_escape(text)


def keyfile_text(w):
    lines = ["[connection]", "id=" + CON_NAME, "uuid=" + CON_UUID, "type=wifi", "interface-name=wlan0",
             "autoconnect=true", "autoconnect-priority=10", "", "[wifi]", "mode=infrastructure",
             "ssid=" + _kf_ssid(w.ssid)]
    if w.hidden:
        lines.append("hidden=true")
    if w.kind != "open":
        lines += ["", "[wifi-security]", "key-mgmt=wpa-psk", "psk=" + _kf_escape(w.secret)]
    lines += ["", "[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
    return "\n".join(lines)


def apply_wifi(w, root, run):
    detail = []
    if w.country:
        _call(run, ["rfkill", "unblock", "wifi"])
        if _call(run, ["raspi-config", "nonint", "do_wifi_country", w.country]):
            detail.append("country " + w.country)
        else:
            detail.append("country not set")
    else:
        _call(run, ["rfkill", "unblock", "wifi"])
    path = _p(root, "etc/NetworkManager/system-connections/%s.nmconnection" % CON_NAME)
    try:
        _write(path, keyfile_text(w), 0o600)
    except OSError:
        return ("wifi", "failed", "could not save the network")
    if not _call(run, ["nmcli", "connection", "load", path]):
        return ("wifi", "failed", "NetworkManager did not load the network")
    return ("wifi", "applied", ", ".join(["network saved"] + detail))


def apply_hostname(h, root, run):
    if not HOST_RE.match(h or ""):
        return ("hostname", "skipped", "not a valid name")
    ok_set = _call(run, ["hostnamectl", "set-hostname", h])
    try:
        if not ok_set:
            _write(_p(root, "etc/hostname"), h + "\n", 0o644)
        hosts_path = _p(root, "etc/hosts")
        try:
            with open(hosts_path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            lines = []
        out, done = [], False
        for line in lines:
            if line.startswith("127.0.1.1"):
                if not done:
                    out.append("127.0.1.1\t" + h)
                    done = True
                continue
            out.append(line)
        if not done:
            out.append("127.0.1.1\t" + h)
        _write(hosts_path, "\n".join(out) + "\n", 0o644)
        _write(_p(root, CARD_HOSTNAME), h + "\n", 0o644)
    except OSError:
        return ("hostname", "failed", "could not write the name")
    _call(run, ["systemctl", "--no-block", "try-restart", "avahi-daemon"])
    return ("hostname", "applied", h)


def _passwd_entry(root, name):
    try:
        with open(_p(root, "etc/passwd"), encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split(":")
                if len(parts) >= 7 and parts[0] == name:
                    return parts
    except OSError:
        pass
    return None


def _groups(root):
    try:
        with open(_p(root, "etc/group"), encoding="utf-8") as f:
            have = {line.split(":", 1)[0] for line in f if ":" in line}
    except OSError:
        have = set()
    return [g for g in OWNER_GROUPS if g in have]


def apply_user(u, root, run):
    """(row, user_ok). user_ok: the user exists and has a password or a key to log in with."""
    name = u.name
    if name in REFUSED_USERS:
        return ("user", "skipped", "%s is a system account" % name), False
    has_pw = bool(u.pw_hash or u.pw_plain)
    if not has_pw and not u.keys:
        return ("user", "skipped", "%s has no password and no SSH key, so could never log in" % name), False
    ent = _passwd_entry(root, name)
    if ent is not None and name != "pilnk":
        try:
            uid = int(ent[2])
        except ValueError:
            uid = 0
        if uid < 1000 or ent[6].endswith("nologin") or ent[6].endswith("/false"):
            return ("user", "skipped", "%s is a system account" % name), False
    created = False
    if ent is None:
        if not _call(run, ["useradd", "-m", "-s", "/bin/bash", name]):
            return ("user", "failed", "could not create %s" % name), False
        created = True
        ent = _passwd_entry(root, name) or [name, "x", "", "", "", "/home/" + name, "/bin/bash"]
    groups = _groups(root)
    if groups:
        _call(run, ["usermod", "-aG", ",".join(groups), name])
    detail, failed = [], []
    if u.pw_hash:
        (detail if _call(run, ["chpasswd", "-e"], "%s:%s\n" % (name, u.pw_hash)) else failed).append("password")
    elif u.pw_plain:
        (detail if _call(run, ["chpasswd"], "%s:%s\n" % (name, u.pw_plain)) else failed).append("password")
    if u.keys:
        home = _p(root, ent[5].lstrip("/") or "home/" + name)
        sshdir = os.path.join(home, ".ssh")
        try:
            if os.path.islink(home) or os.path.islink(sshdir):
                raise OSError("link")
            os.makedirs(sshdir, mode=0o700, exist_ok=True)
            os.chmod(sshdir, 0o700)
            _write(os.path.join(sshdir, "authorized_keys"), "\n".join(u.keys) + "\n", 0o600)
            if not _call(run, ["chown", "-R", name + ":", sshdir]):
                raise OSError("chown")
            detail.append("%d key%s" % (len(u.keys), "" if len(u.keys) == 1 else "s"))
        except OSError:
            failed.append("SSH keys")
    sudo_file = _p(root, "etc/sudoers.d/010_%s-nopasswd" % name)
    if u.sudo == "nopasswd":
        d = os.path.dirname(sudo_file)
        tmp = os.path.join(d, ".010_%s.tmp" % name)
        try:
            _write(tmp, "%s ALL=(ALL) NOPASSWD:ALL\n" % name, 0o440)
            if _call(run, ["visudo", "-cf", tmp]):
                os.replace(tmp, sudo_file)
                detail.append("sudo without password")
            else:
                os.unlink(tmp)
                failed.append("sudo rule")
        except OSError:
            failed.append("sudo rule")
    elif u.sudo == "password":
        sd = _p(root, "etc/sudoers.d")
        for n in sorted(_listdir(sd)):
            p = os.path.join(sd, n)
            if p == sudo_file:
                continue
            verdict = _nopasswd_rule(p, name)
            if verdict == "only":
                try:
                    os.unlink(p)
                except OSError:
                    failed.append("sudo rule")
            elif verdict == "shared":
                failed.append("sudo rule (another file still gives %s sudo without a password)" % name)
        if os.path.lexists(sudo_file):
            try:
                os.unlink(sudo_file)
            except OSError:
                failed.append("sudo rule")
        if not any(f.startswith("sudo rule") for f in failed):
            detail.append("sudo with password")
    user_ok = (has_pw and "password" not in failed) or (bool(u.keys) and "SSH keys" not in failed)
    what = "%s%s" % (name, " (new)" if created else "")
    if detail:
        what += ": " + ", ".join(detail)
    if failed:
        return ("user", "failed", what + "; not set: " + ", ".join(failed)), user_ok
    return ("user", "applied", what), user_ok


def _nopasswd_rule(path, name):
    """None: no NOPASSWD rule for name. "only": every rule in the file is one. "shared": mixed."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [l.strip() for l in f]
    except OSError:
        return None
    rules = [l for l in lines if l and not l.startswith("#")]
    mine = [l for l in rules if l.split()[0] == name and "NOPASSWD" in l]
    if not mine:
        return None
    return "only" if len(mine) == len(rules) else "shared"


def apply_ssh(s, user_ok, root, run, first_boot):
    if s.ssh_off:
        return ("ssh", "skipped", "the card says enable_ssh: false")
    if not s.ssh_request:
        return ("ssh", "skipped", "not asked for")
    if not user_ok:
        return ("ssh", "skipped", "no user who could log in")
    detail = "keys and password" if s.ssh_pwauth is None else ("password allowed" if s.ssh_pwauth else "keys only")
    if s.ssh_pwauth is not None:
        text = ("PasswordAuthentication yes\n" if s.ssh_pwauth else
                "PasswordAuthentication no\nKbdInteractiveAuthentication no\n")
        try:
            _write(_p(root, SSHD_DROPIN), "# Written by pilnk-card-settings from the card.\n" + text, 0o644)
        except OSError:
            return ("ssh", "failed", "could not write the SSH setting")
    if first_boot:
        ok = _call(run, ["systemctl", "enable", "ssh"])
    else:
        ok = _call(run, ["systemctl", "enable", "--now", "ssh"])
        if ok:
            _call(run, ["systemctl", "try-reload-or-restart", "ssh"])
    if not ok:
        return ("ssh", "failed", "could not turn SSH on")
    return ("ssh", "applied", detail + (" (starts once first boot has made its keys)" if first_boot else ""))


def apply_timezone(tz, run):
    if _call(run, ["timedatectl", "set-timezone", tz]):
        return ("time zone", "applied", tz)
    return ("time zone", "failed", "timedatectl refused it")


def apply(s, root, run, first_boot):
    rows = []
    steps = [("wifi", lambda: apply_wifi(s.wifi, root, run) if s.wifi else None),
             ("hostname", lambda: apply_hostname(s.hostname, root, run) if s.hostname else None)]
    for name, fn in steps:
        try:
            r = fn()
        except Exception:  # noqa: BLE001
            r = (name, "failed", "unexpected error")
        if r:
            rows.append(r)
    user_ok = False
    if s.user is not None:
        try:
            r, user_ok = apply_user(s.user, root, run)
        except Exception:  # noqa: BLE001
            r = ("user", "failed", "unexpected error")
        rows.append(r)
    try:
        r = apply_ssh(s, user_ok, root, run, first_boot)
    except Exception:  # noqa: BLE001
        r = ("ssh", "failed", "unexpected error")
    if r[1] != "skipped" or s.ssh_request or s.ssh_off:
        rows.append(r)
    if s.timezone:
        try:
            rows.append(apply_timezone(s.timezone, run))
        except Exception:  # noqa: BLE001
            rows.append(("time zone", "failed", "unexpected error"))
    if any(r[0] == "wifi" and r[1] == "applied" for r in rows):
        start_wifi(run)
    return rows


def start_wifi(run):
    """Start the card's Wi-Fi now, last, so DHCP sends the new hostname (#831).

    Loading a profile does not make NetworkManager try it. If an older saved copy
    (say a wrong password) was tried first, that try ends "no secrets" and
    NetworkManager leaves the profile alone for the rest of the boot. A started
    activation replaces any try still running on the old settings. -w 0: do not
    wait for the join; the Wi-Fi setup hotspot still steps in if this one fails
    (network out of range). The outcome never changes the report row."""
    _call(run, ["nmcli", "-w", "0", "connection", "up", "uuid", CON_UUID])


def cleanup(boot_dir):
    """Zero, remove and sync the settings files. True when none is left."""
    gone = True
    for n in SEED_FILES:
        p = os.path.join(boot_dir, n)
        try:
            if os.path.islink(p):
                os.unlink(p)
                continue
            if not os.path.exists(p):
                continue
            size = os.path.getsize(p)
            fd = os.open(p, os.O_WRONLY | os.O_NOFOLLOW)
            try:
                zero = b"\0" * min(size, ZERO_CHUNK)
                left = size
                while left > 0:
                    left -= os.write(fd, zero[:min(left, ZERO_CHUNK)])
                os.fsync(fd)
            finally:
                os.close(fd)
            os.unlink(p)
        except OSError:
            gone = False
    try:
        os.sync()
    except OSError:
        pass
    return gone


def _safe(s, limit=80):
    """One printable line: control, line-break and surrogate characters become '?'."""
    s = str(s)
    out = "".join("?" if (ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or 0xD800 <= ord(c) <= 0xDFFF
                          or c in "\u2028\u2029") else c for c in s)
    return out if len(out) <= limit else out[:limit] + "…"


def report_text(rows, skipped, problems, removed, now):
    def fmt(status):
        items = ["%s (%s)" % (n, why) if why else n for n, st, why in rows if st == status]
        return ", ".join(items) if items else "—"
    skip = [x for x in [fmt("skipped")] if x != "—"] + ["%s (not supported)" % _safe(k) for k in skipped]
    out = ["PiLNK card settings — %s" % now.strftime("%Y-%m-%d %H:%M UTC"),
           "applied: " + fmt("applied"),
           "skipped: " + (", ".join(skip) if skip else "—"),
           "failed: " + fmt("failed")]
    for p in problems:
        out.append("note: " + p)
    out.append("settings files removed from this card" if removed
               else "settings files NOT removed from this card (remove user-data and network-config by hand)")
    return "\n".join(out) + "\n"


def _real_run(argv, **kw):
    import subprocess
    return subprocess.run(argv, **kw)


def main(boot_dir=BOOT, root="", run=None, now=None, zoneinfo_dir="/usr/share/zoneinfo"):
    import datetime
    run = run or _real_run
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if not any(os.path.lexists(os.path.join(boot_dir, n)) for n in ("user-data", "network-config")):
        return 0
    rows, skipped, problems = [], [], []
    try:
        docs, problems = read_files(boot_dir)
        s, skipped, p2 = parse(docs, zoneinfo_dir=zoneinfo_dir)
        problems += p2
        first_boot = not any(n.startswith("ssh_host_") for n in _listdir(_p(root, "etc/ssh")))
        rows = apply(s, root, run, first_boot)
    except Exception:  # noqa: BLE001 - never leave the card's settings files behind
        rows.append(("card settings", "failed", "unexpected error; the rest was not applied"))
    try:
        removed = cleanup(boot_dir)
    except Exception:  # noqa: BLE001
        removed = False
    try:
        text = report_text(rows, skipped, problems, removed, now)
    except Exception:  # noqa: BLE001
        text = "PiLNK card settings — report could not be written in full\n"
    for path, mode in ((os.path.join(boot_dir, REPORT_BOOT), "w"), (_p(root, REPORT_LOG), "a")):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, mode, encoding="utf-8", errors="replace") as f:
                f.write(text)
        except OSError:
            pass
    return 0


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


if __name__ == "__main__":
    raise SystemExit(main())
