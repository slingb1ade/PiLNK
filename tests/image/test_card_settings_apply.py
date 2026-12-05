#!/usr/bin/env python3
"""#816 Task 2: card settings apply layer + main(). Every system tool is faked through
run=; files are written under a temp fake root and a temp boot dir."""
import configparser, datetime, importlib.util, os, shutil, stat, subprocess, sys, tempfile

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FX = os.path.join(REPO, "tests", "image", "fixtures", "card-settings")
FAILS = 0


def ok(name, cond):
    global FAILS
    if not cond:
        FAILS += 1
    print(("PASS: " if cond else "FAIL: ") + name)


try:
    spec = importlib.util.spec_from_file_location(
        "pilnk_card_settings", os.path.join(REPO, "image", "card-settings", "pilnk_card_settings.py"))
    C = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(C)
    for fn in ("apply", "apply_wifi", "apply_hostname", "apply_user", "apply_ssh", "apply_timezone",
               "cleanup", "report_text", "main"):
        getattr(C, fn)
except Exception as e:
    print("FAIL: apply layer present in pilnk_card_settings.py (%s)" % type(e).__name__)
    sys.exit(1)

sys.path.insert(0, FX)
import make_fixtures as MF  # noqa: E402

SECRETS = [MF.HASH6, MF.HASHY, MF.KEY1, MF.KEY2, MF.PSK, MF.WIFI_PW, "FAKEHASH", "AAAAC3Nza", "hunter2"]
NOW = datetime.datetime(2026, 12, 4, 10, 12, tzinfo=datetime.timezone.utc)
KF = "etc/NetworkManager/system-connections/pilnk-owner-wifi.nmconnection"


def cp(args, rc=0, out="", err=""):
    return subprocess.CompletedProcess(args, rc, out, err)


class Fake:
    """Records argv + kwargs. useradd adds a passwd line + home; rules(argv) may override."""
    def __init__(self, root, rules=None):
        self.root, self.calls, self.kw, self.rules = root, [], [], rules

    def __call__(self, argv, **kw):
        argv = list(argv)
        self.calls.append(argv)
        self.kw.append(kw)
        r = self.rules(argv) if self.rules else None
        if r is not None:
            return r
        if argv[0] == "useradd":
            name = argv[-1]
            with open(os.path.join(self.root, "etc/passwd"), "a") as f:
                f.write("%s:x:1001:1001::/home/%s:/bin/bash\n" % (name, name))
            os.makedirs(os.path.join(self.root, "home", name), exist_ok=True)
        return cp(argv)

    def has(self, *prefix):
        return any(c[:len(prefix)] == list(prefix) for c in self.calls)

    def idx(self, *prefix):
        for i, c in enumerate(self.calls):
            if c[:len(prefix)] == list(prefix):
                return i
        return -1

    def stdin_for(self, *prefix):
        i = self.idx(*prefix)
        return self.kw[i].get("input") if i >= 0 else None

    def argv_blob(self):
        return "\n".join(" ".join(str(a) for a in c) for c in self.calls)


def fakeroot(host_keys=False):
    r = tempfile.mkdtemp()
    for d in ("etc/ssh/sshd_config.d", "etc/sudoers.d", "etc/NetworkManager/system-connections",
              "var/lib/pilnk", "var/log", "home/pilnk"):
        os.makedirs(os.path.join(r, d), exist_ok=True)
    open(os.path.join(r, "etc/passwd"), "w").write(
        "root:x:0:0:root:/root:/bin/bash\n"
        "daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
        "pilnk:x:1000:1000::/home/pilnk:/bin/bash\n"
        "pilnk-svc:x:999:999::/var/lib/pilnk-svc:/usr/sbin/nologin\n"
        "olduser:x:500:500::/home/olduser:/bin/bash\n")
    open(os.path.join(r, "etc/group"), "w").write(
        "sudo:x:27:pilnk\nadm:x:4:\ndialout:x:20:\nvideo:x:44:\nusers:x:100:\nnetdev:x:106:\n")
    open(os.path.join(r, "etc/hosts"), "w").write("127.0.0.1\tlocalhost\n127.0.1.1\tpilnk-1a2b\n")
    if host_keys:
        open(os.path.join(r, "etc/ssh/ssh_host_ed25519_key"), "w").close()
    return r


def bootdir(case=None, files=None):
    d = tempfile.mkdtemp()
    if case:
        for f in os.listdir(os.path.join(FX, case)):
            shutil.copy(os.path.join(FX, case, f), d)
    for n, data in (files or {}).items():
        with open(os.path.join(d, n), "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode())
    return d


def go(case=None, files=None, host_keys=False, rules=None, root=None, boot=None):
    root = root or fakeroot(host_keys)
    boot = boot or bootdir(case, files)
    run = Fake(root, rules)
    rc = C.main(boot_dir=boot, root=root, run=run, now=NOW)
    return rc, root, boot, run


def rd(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def keyfile(root):
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    cfg.optionxform = str
    cfg.read(os.path.join(root, KF), encoding="utf-8")
    return cfg


def unesc(v):
    out, i = [], 0
    while i < len(v):
        if v[i] == "\\" and i + 1 < len(v):
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(v[i + 1], v[i + 1]))
            i += 2
        else:
            out.append(v[i])
            i += 1
    return "".join(out)


# ---------------- Wi-Fi ----------------
rc, root, boot, run = go("inkpot/wifi_key")
ok("main returns 0", rc == 0)
ok("country: rfkill unblock then raspi-config NZ (prepare_radio order)",
   0 <= run.idx("rfkill", "unblock", "wifi") < run.idx("raspi-config", "nonint", "do_wifi_country", "NZ"))
ok("keyfile written, 0600", os.path.isfile(os.path.join(root, KF))
   and stat.S_IMODE(os.stat(os.path.join(root, KF)).st_mode) == 0o600)
k = keyfile(root)
ok("keyfile: id, priority 10, autoconnect", k["connection"]["id"] == "pilnk-owner-wifi"
   and k["connection"]["autoconnect-priority"] == "10" and k["connection"]["autoconnect"] == "true")
ok("keyfile: ssid + wpa-psk + hex psk", k["wifi"]["ssid"] == "HomeNet"
   and k["wifi-security"]["key-mgmt"] == "wpa-psk" and k["wifi-security"]["psk"] == MF.PSK)
ok("nmcli connection load called after the keyfile", run.has("nmcli", "connection", "load"))
ok("no secret in any argv", not any(s in run.argv_blob() for s in SECRETS))
ok("keyfile load came after country", run.idx("nmcli", "connection", "load") > run.idx("raspi-config"))

rc, root, boot, run = go("inkpot/hidden")
ok("hidden=true in [wifi]", keyfile(root)["wifi"].get("hidden") == "true")
rc, root, boot, run = go("imager/open")
ok("open: no [wifi-security]", not keyfile(root).has_section("wifi-security"))

rc, root, boot, run = go("imager/ssid_utf8")
ok("Review Focus 1: café written as UTF-8 text", unesc(keyfile(root)["wifi"]["ssid"]) == "café")
rc, root, boot, run = go("imager/ssid_octets")
ok("Review Focus 1: non-UTF-8 SSID written as NM byte list", keyfile(root)["wifi"]["ssid"] == "99;97;102;233;")
w = C.Wifi(b"a;b", "open", None, False, None)
r2 = fakeroot()
C.apply_wifi(w, r2, Fake(r2))
ok("SSID with ';' -> byte list", keyfile(r2)["wifi"]["ssid"] == "97;59;98;")
w = C.Wifi(b" Home ", "open", None, False, None)
r2 = fakeroot()
C.apply_wifi(w, r2, Fake(r2))
ok("SSID with leading/trailing space -> byte list", keyfile(r2)["wifi"]["ssid"] == "32;72;111;109;101;32;")

rc, root, boot, run = go("inkpot/passphrase")
raw_psk = [l for l in rd(os.path.join(root, KF)).splitlines() if l.startswith("psk=")][0][4:]
ok("Review Focus 2: passphrase with \" \\ $ decodes back byte-identical", unesc(raw_psk) == MF.WIFI_PW)
w = C.Wifi(b"Home", "psk", ' a"b\\c$d ', False, "NZ")
r2 = fakeroot()
C.apply_wifi(w, r2, Fake(r2))
raw_psk = [l for l in rd(os.path.join(r2, KF)).splitlines() if l.startswith("psk=")][0][4:]
ok("Review Focus 2: leading + trailing space survive", unesc(raw_psk) == ' a"b\\c$d '
   and not raw_psk.startswith(" ") and not raw_psk.endswith(" "))

rf = lambda a: cp(a, 1) if a[:3] == ["nmcli", "connection", "load"] else None
rc, root, boot, run = go("inkpot/wifi_key", rules=rf)
rep = rd(os.path.join(root, "var/log/pilnk-card-settings.log"))
ok("nmcli load fails -> wifi failed row, others still applied", "failed: wifi" in rep and "hostname" in rep.split("failed:")[0])
ok("#831: load fails -> the Wi-Fi is not started", not run.has("nmcli", "-w", "0", "connection", "up"))

# ---------------- #831: start the card's Wi-Fi once everything is in place ----------------
# Loading a profile does not make NetworkManager try it. If an older saved copy (wrong
# password) was tried first, that try ends "no secrets" and NetworkManager stops trying
# the profile for the rest of the boot (seen on hardware, 5 Dec, runs A and B). So the
# card starts it itself, by its fixed UUID, without waiting for the join.
wlog = lambda r: rd(os.path.join(r, "var/log/pilnk-card-settings.log"))
UP = ("nmcli", "-w", "0", "connection", "up", "uuid", C.CON_UUID)
rc, root, boot, run = go("inkpot/wifi_key")
ok("#831: the card's Wi-Fi is started by its fixed UUID, without waiting", run.has(*UP))
later = [run.idx(*p) for p in (("nmcli", "connection", "load"), ("hostnamectl",), ("useradd",),
                               ("timedatectl",)) if run.idx(*p) >= 0]
ok("#831: started after the load and after hostname, user and time zone (DHCP sends the new name)",
   len(later) == 4 and run.idx(*UP) > max(later))
ok("#831: started once", sum(1 for c in run.calls if c[:5] == list(UP[:5])) == 1)
ok("#831: report unchanged: wifi applied", "applied: wifi (network saved, country NZ)" in wlog(root))
rup = lambda a: cp(a, 10) if a[:5] == list(UP[:5]) else None
rc, root, boot, run = go("inkpot/wifi_key", rules=rup)
ok("#831: start refused (network not in range) -> wifi still applied, nothing failed",
   "applied: wifi" in wlog(root) and "failed: wifi" not in wlog(root))


def rboom(a):
    if a[:5] == list(UP[:5]):
        raise FileNotFoundError("nmcli")
    return None


rc, root, boot, run = go("inkpot/wifi_key", rules=rboom)
ok("#831: start crashes -> wifi still applied, main returns 0", rc == 0 and "applied: wifi" in wlog(root))
rc, root, boot, run = go("imager/no_wifi")
ok("#831: no Wi-Fi on the card -> nothing started", not run.has("nmcli", "-w", "0", "connection", "up"))
rc, root, boot, run = go("inkpot/ethernet_only")
ok("#831: Ethernet-only card -> nothing started", not run.has("nmcli", "-w", "0", "connection", "up"))

# ---------------- hostname ----------------
rc, root, boot, run = go("inkpot/wifi_key")
ok("hostnamectl set-hostname mypi", run.has("hostnamectl", "set-hostname", "mypi"))
ok("/etc/hosts 127.0.1.1 -> mypi", "127.0.1.1\tmypi" in rd(os.path.join(root, "etc/hosts")))
ok("card-hostname recorded", rd(os.path.join(root, "var/lib/pilnk/card-hostname")) == "mypi\n")
ok("avahi try-restart", run.has("systemctl", "--no-block", "try-restart", "avahi-daemon"))

# ---------------- user ----------------
ok("new user aj: useradd -m -s /bin/bash aj", run.has("useradd", "-m", "-s", "/bin/bash", "aj"))
gi = run.idx("usermod", "-aG")
ok("groups: only ones that exist, includes sudo", gi >= 0 and set(run.calls[gi][2].split(",")) ==
   {"sudo", "adm", "dialout", "video", "users", "netdev"} and run.calls[gi][3] == "aj")
ok("chpasswd -e with the hash on stdin", run.stdin_for("chpasswd", "-e") == "aj:%s\n" % MF.HASH6)
ak = os.path.join(root, "home/aj/.ssh/authorized_keys")
ok("authorized_keys = the key, modes 700/600", rd(ak) == MF.KEY1 + "\n"
   and stat.S_IMODE(os.stat(os.path.dirname(ak)).st_mode) == 0o700 and stat.S_IMODE(os.stat(ak).st_mode) == 0o600)
ok("chown of .ssh to the user", any(c[0] == "chown" and c[-1].endswith("home/aj/.ssh") for c in run.calls))
sf = os.path.join(root, "etc/sudoers.d/010_aj-nopasswd")
ok("sudoers file checked with visudo -cf first, then 0440", run.has("visudo", "-cf")
   and os.path.isfile(sf) and stat.S_IMODE(os.stat(sf).st_mode) == 0o440
   and rd(sf) == "aj ALL=(ALL) NOPASSWD:ALL\n")

rc, root, boot, run = go(files={"user-data": "#cloud-config\nuser:\n  name: aj\n  plain_text_passwd: \"hunter2 two\"\n"})
ok("plain password: chpasswd (no -e), stdin", run.stdin_for("chpasswd") == "aj:hunter2 two\n" and not run.has("chpasswd", "-e"))

rc, root, boot, run = go(files={"user-data": "#cloud-config\nuser:\n  name: pilnk\n  passwd: \"%s\"\n" % MF.HASH6})
ok("pilnk: no useradd, password set (unlocks the image user)", not run.has("useradd")
   and run.stdin_for("chpasswd", "-e") == "pilnk:%s\n" % MF.HASH6)

rc, root, boot, run = go("imager/sudo_null")
ok("sudo: null -> no sudoers file, still sudo group", not os.path.exists(os.path.join(root, "etc/sudoers.d/010_aj-nopasswd"))
   and "sudo" in run.calls[run.idx("usermod", "-aG")][2])

rc, root, boot, run = go(files={"user-data": "#cloud-config\nuser:\n  name: daemon\n  passwd: \"%s\"\n" % MF.HASH6})
ok("existing UID<1000 account refused", not run.has("chpasswd", "-e") and not run.has("useradd"))
rc, root, boot, run = go(files={"user-data": "#cloud-config\nuser:\n  name: olduser\n  passwd: \"%s\"\n" % MF.HASH6})
ok("existing UID<1000 account with a login shell refused", not run.has("chpasswd", "-e"))
rh = lambda a: cp(a, 1) if a[:2] == ["hostnamectl", "set-hostname"] else None
rc, root, boot, run = go("inkpot/wifi_key", rules=rh)
ok("hostnamectl fails -> /etc/hostname written directly", rd(os.path.join(root, "etc/hostname")) == "mypi\n")
rc, root, boot, run = go(files={"user-data": "#cloud-config\nuser:\n  name: aj\n"})
ok("no password + no key: user not created", not run.has("useradd"))
rep = rd(os.path.join(root, "var/log/pilnk-card-settings.log"))
ok("... and the report says so", "user" in rep.split("skipped:")[1].split("\n")[0])

rv = lambda a: cp(a, 1) if a[:2] == ["visudo", "-cf"] else None
rc, root, boot, run = go("inkpot/wifi_key", rules=rv)
ok("visudo rejects -> no sudoers file left", os.listdir(os.path.join(root, "etc/sudoers.d")) == [])

# ---------------- SSH ----------------
rc, root, boot, run = go("inkpot/wifi_key")
ok("first boot: systemctl enable ssh only", run.has("systemctl", "enable", "ssh") and not run.has("systemctl", "enable", "--now", "ssh"))
dropin = os.path.join(root, "etc/ssh/sshd_config.d/10-pilnk-owner.conf")
ok("ssh_pwauth false -> drop-in with both lines off", "PasswordAuthentication no" in rd(dropin)
   and "KbdInteractiveAuthentication no" in rd(dropin))
rc, root, boot, run = go("inkpot/wifi_key", host_keys=True)
ok("later boot: enable --now ssh", run.has("systemctl", "enable", "--now", "ssh"))
rc, root, boot, run = go("inkpot/ssh_password")
ok("ssh_pwauth true -> PasswordAuthentication yes",
   "PasswordAuthentication yes" in rd(os.path.join(root, "etc/ssh/sshd_config.d/10-pilnk-owner.conf")))
rc, root, boot, run = go("inkpot/no_ssh")
ok("no ssh asked: no ssh calls, no drop-in", not run.has("systemctl", "enable", "ssh")
   and not os.path.exists(os.path.join(root, "etc/ssh/sshd_config.d/10-pilnk-owner.conf")))
rc, root, boot, run = go(files={"user-data": "#cloud-config\nenable_ssh: false\nuser:\n  name: aj\n  passwd: \"%s\"\n  ssh_authorized_keys: [\"%s\"]\n" % (MF.HASH6, MF.KEY1)})
ok("enable_ssh false: keys installed, ssh not enabled", os.path.isfile(os.path.join(root, "home/aj/.ssh/authorized_keys"))
   and not any(c[:2] == ["systemctl", "enable"] and "ssh" in c for c in run.calls))
rc, root, boot, run = go(files={"user-data": "#cloud-config\nenable_ssh: true\n"})
ok("ssh asked but no user who could log in -> not enabled", not any("ssh" in c for c in run.calls if c[:2] == ["systemctl", "enable"]))
ok("ssh is never disabled", not any(c[:2] in (["systemctl", "disable"], ["systemctl", "stop"]) for c in run.calls))

# ---------------- time zone ----------------
rc, root, boot, run = go("inkpot/wifi_key")
ok("timedatectl set-timezone", run.has("timedatectl", "set-timezone", "Pacific/Auckland") or
   not os.path.exists("/usr/share/zoneinfo/Pacific/Auckland"))

# ---------------- hostile ----------------
ud = "#cloud-config\nuser:\n  name: aj\n  passwd: \"%s\"\nruncmd:\n  - [touch, /tmp/pwned-xyz]\nbootcmd: [\"echo BOOTCMDX\"]\nwrite_files:\n  - path: /etc/evil\n" % MF.HASH6
rc, root, boot, run = go(files={"user-data": ud})
ok("runcmd/bootcmd/write_files never reach the runner", not any(x in run.argv_blob() for x in ("pwned-xyz", "BOOTCMDX", "/etc/evil")))

# ---------------- Review Focus 3: re-run ----------------
b1 = bootdir("inkpot/wifi_key")
b2 = tempfile.mkdtemp()
for f in os.listdir(b1):
    shutil.copy(os.path.join(b1, f), b2)
root = fakeroot()
C.main(boot_dir=b1, root=root, run=Fake(root), now=NOW)
snap = {p: rd(os.path.join(root, p)) for p in (KF, "home/aj/.ssh/authorized_keys", "etc/sudoers.d/010_aj-nopasswd")}
run2 = Fake(root)
C.main(boot_dir=b2, root=root, run=run2, now=NOW)
ok("Review Focus 3: re-run gives identical keyfile/keys/sudoers",
   all(rd(os.path.join(root, p)) == v for p, v in snap.items()))
ok("Review Focus 3: one connection file, one sudoers file",
   os.listdir(os.path.join(root, "etc/NetworkManager/system-connections")) == ["pilnk-owner-wifi.nmconnection"]
   and os.listdir(os.path.join(root, "etc/sudoers.d")) == ["010_aj-nopasswd"])
ok("Review Focus 3: second run does not useradd again", not run2.has("useradd"))

# ---------------- Review Focus 4: clean-up fails ----------------
boot = bootdir("inkpot/wifi_key")
os.chmod(boot, 0o555)
try:
    rc, root, _b, run = go(boot=boot)
    rep = rd(os.path.join(root, "var/log/pilnk-card-settings.log"))
    ok("Review Focus 4: read-only boot -> rc 0, log says NOT removed, settings applied",
       rc == 0 and "NOT removed" in rep and "wifi" in rep.split("skipped:")[0])
finally:
    os.chmod(boot, 0o755)

# ---------------- Review Focus 5 ----------------
rc, root, boot, run = go("inkpot/wifi_key", files={"user-data": "#cloud-config\nhostname: mypi\n"})
rep = rd(os.path.join(root, "var/log/pilnk-card-settings.log"))
ok("Review Focus 5: Wi-Fi only -> wifi applied, no user, ssh not enabled",
   os.path.isfile(os.path.join(root, KF)) and not run.has("useradd")
   and not any("ssh" in c for c in run.calls if c[:2] == ["systemctl", "enable"]))

# ---------------- clean-up + reports ----------------
rc, root, boot, run = go("imager/ssh_key_locked")
ok("seed files removed, cmdline.txt kept", not any(os.path.exists(os.path.join(boot, n)) for n in
   ("user-data", "network-config", "meta-data")) and os.path.exists(os.path.join(boot, "cmdline.txt")))
brep = rd(os.path.join(boot, "pilnk-card-settings.txt"))
ok("boot report: header, applied/skipped/failed lines, removed line",
   brep.startswith("PiLNK card settings — 2026-12-04 10:12 UTC\n") and "\napplied: " in brep
   and "\nskipped: " in brep and "\nfailed: " in brep and "settings files removed from this card" in brep)
ok("boot report names skipped keys (runcmd, packages)", "runcmd" in brep and "packages" in brep)

d = bootdir()
os.symlink("/etc/hostname", os.path.join(d, "user-data"))
rc, root, boot, run = go(boot=d)
ok("symlinked user-data: link removed, target untouched", not os.path.lexists(os.path.join(d, "user-data")))

rc, root, boot, run = go(boot=bootdir(files={"cmdline.txt": "x\n"}))
ok("no settings files: no runner calls, rc 0, no report", rc == 0 and run.calls == []
   and not os.path.exists(os.path.join(root, "var/log/pilnk-card-settings.log")))

blob = ""
for w in ("inkpot", "imager"):
    for case in sorted(os.listdir(os.path.join(FX, w))):
        rc, root, boot, run = go(w + "/" + case)
        blob += run.argv_blob() + rd(os.path.join(root, "var/log/pilnk-card-settings.log"))
        if os.path.exists(os.path.join(boot, "pilnk-card-settings.txt")):
            blob += rd(os.path.join(boot, "pilnk-card-settings.txt"))
ok("secrets: no password, hash, PSK or key in any argv or report (all fixtures)",
   not any(s in blob for s in SECRETS))

# ---------------- final review fixes ----------------
def log_of(root):
    p = os.path.join(root, "var/log/pilnk-card-settings.log")
    return rd(p) if os.path.exists(p) else ""

deep = "#cloud-config\nx: " + "[" * 5000 + "]" * 5000 + "\n"
rc, root, boot, run = go(files={"user-data": deep, "network-config": open(os.path.join(FX, "inkpot/wifi_key/network-config")).read()})
ok("I-1a: deeply nested YAML -> rc 0, report written, seed files removed, wifi still applied",
   rc == 0 and "settings files removed" in log_of(root) and not os.path.exists(os.path.join(boot, "user-data"))
   and os.path.isfile(os.path.join(root, KF)))
nc_bad = 'network:\n  version: 2\n  wifis:\n    wlan0:\n      access-points:\n        "a\\ud800b":\n          password: "password1"\n'
rc, root, boot, run = go(files={"network-config": nc_bad})
ok("I-1b: lone surrogate in an SSID -> rc 0, report written, files removed",
   rc == 0 and "settings files removed" in log_of(root) and not os.path.exists(os.path.join(boot, "network-config")))
rc, root, boot, run = go(files={"user-data": '#cloud-config\n"a\\ud800": 1\nhostname: mypi\n'})
ok("I-1c: lone surrogate in a key name -> full report in log and on the card",
   rc == 0 and "settings files removed" in log_of(root) and "settings files removed" in rd(os.path.join(boot, "pilnk-card-settings.txt")))
rc, root, boot, run = go(files={"user-data": '#cloud-config\n"x\\nFORGED line here": 1\n"y\\rFORGED2": 1\nhostname: mypi\n'})
lg = log_of(root)
ok("M-3: card key names cannot add lines to the report", not any(l.startswith("FORGED") for l in lg.splitlines())
   and lg.count("\n") == rd(os.path.join(boot, "pilnk-card-settings.txt")).count("\n"))
big = bootdir(files={"user-data": "#cloud-config\n" + "#" * (3 << 20)})
sizes = []
real_write = C.os.write
C.os.write = lambda fd, b: (sizes.append(len(b)), real_write(fd, b))[1]
try:
    C.cleanup(big)
finally:
    C.os.write = real_write
ok("I-1d: clean-up zeroes in chunks of at most 1 MiB", sizes and max(sizes) <= (1 << 20) and sum(sizes) >= (3 << 20)
   and not os.path.exists(os.path.join(big, "user-data")))
real_apply = C.apply
C.apply = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    rc, root, boot, run = go("inkpot/wifi_key")
finally:
    C.apply = real_apply
ok("I-1: an unexpected error in apply -> rc 0, files removed, report says it failed",
   rc == 0 and not os.path.exists(os.path.join(boot, "user-data")) and "failed:" in log_of(root)
   and "boom" not in log_of(root))

def with_cloudinit_rule(text):
    r = fakeroot()
    open(os.path.join(r, "etc/sudoers.d/90-cloud-init-users"), "w").write(text)
    return r
r = with_cloudinit_rule("# Created by cloud-init v. 25\n\n# User rules for pilnk\npilnk ALL=(ALL) NOPASSWD:ALL\n")
rc, root, boot, run = go(root=r, files={"user-data": '#cloud-config\nuser:\n  name: pilnk\n  passwd: "%s"\n  sudo: null\n' % MF.HASH6})
ok("I-2: sudo: null removes an old rule that gives this user sudo without a password",
   not os.path.exists(os.path.join(r, "etc/sudoers.d/90-cloud-init-users")) and "sudo with password" in log_of(r))
r = with_cloudinit_rule("pilnk ALL=(ALL) NOPASSWD:ALL\nother ALL=(ALL) ALL\n")
rc, root, boot, run = go(root=r, files={"user-data": '#cloud-config\nuser:\n  name: pilnk\n  passwd: "%s"\n  sudo: null\n' % MF.HASH6})
ok("I-2: a shared rule file is kept, and the report says sudo still needs no password",
   os.path.exists(os.path.join(r, "etc/sudoers.d/90-cloud-init-users")) and "failed: user" in log_of(r))

rch = lambda a: cp(a, 1) if a[0] == "chown" else None
rc, root, boot, run = go("imager/ssh_key_locked", rules=rch)
ok("M-5: chown of .ssh fails -> keys count as failed, SSH not turned on for a keys-only user",
   "failed: user" in log_of(root) and not any(c[:2] == ["systemctl", "enable"] and "ssh" in c for c in run.calls))

print("---- %d failed" % FAILS)
sys.exit(1 if FAILS else 0)
