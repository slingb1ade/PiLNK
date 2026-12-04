#!/usr/bin/env python3
"""#816 Task 1: card settings reader (image/card-settings/pilnk_card_settings.py).
Files on the boot partition -> Settings. Pure: no system calls, nothing applied."""
import importlib.util, os, shutil, sys, tempfile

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
except Exception as e:
    print("FAIL: module image/card-settings/pilnk_card_settings.py loads (%s)" % type(e).__name__)
    sys.exit(1)

sys.path.insert(0, FX)
import make_fixtures as MF  # noqa: E402  (the fake values the fixtures were written with)

SECRETS = [MF.HASH6, MF.HASHY, MF.KEY1, MF.KEY2, MF.PSK, MF.WIFI_PW, "FAKEHASH", "AAAAC3Nza"]
ZONES = tempfile.mkdtemp()
for z in ("Pacific/Auckland", "Europe/London"):
    os.makedirs(os.path.join(ZONES, os.path.dirname(z)), exist_ok=True)
    open(os.path.join(ZONES, z), "w").close()


def boot(case=None, files=None):
    d = tempfile.mkdtemp()
    if case:
        for f in os.listdir(os.path.join(FX, case)):
            shutil.copy(os.path.join(FX, case, f), d)
    for name, data in (files or {}).items():
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode())
    return d


def run(case=None, files=None, bootdir=None):
    d = bootdir or boot(case, files)
    docs, p1 = C.read_files(d)
    s, skipped, p2 = C.parse(docs, zoneinfo_dir=ZONES)
    return s, skipped, p1 + p2


def clean(texts):
    blob = "\n".join(texts)
    return not any(x in blob for x in SECRETS)


# ---------------- Inkpot fixtures ----------------
s, sk, pr = run("inkpot/wifi_key")
ok("inkpot wifi_key: wifi", s.wifi == C.Wifi(b"HomeNet", "hex", MF.PSK, False, "NZ"))
ok("inkpot wifi_key: hostname + tz", s.hostname == "mypi" and s.timezone == "Pacific/Auckland")
ok("inkpot wifi_key: user", s.user == C.User("aj", MF.HASH6, None, False, [MF.KEY1], "nopasswd"))
ok("inkpot wifi_key: ssh asked, pwauth false, not off", s.ssh_request and s.ssh_pwauth is False and not s.ssh_off)
ok("inkpot wifi_key: runcmd skipped, no problems", "runcmd" in sk and pr == [])
ok("inkpot wifi_key: manage_etc_hosts read past (not skipped)", "manage_etc_hosts" not in sk)

s, sk, pr = run("inkpot/ethernet_only")
ok("inkpot ethernet_only: no wifi, user kept", s.wifi is None and s.user and s.user.name == "aj" and pr == [])

s, sk, pr = run("inkpot/open")
ok("inkpot open: open network", s.wifi and s.wifi.kind == "open" and s.wifi.secret is None and s.wifi.ssid == b"HomeNet")

s, sk, pr = run("inkpot/hidden")
ok("inkpot hidden: hidden true", s.wifi and s.wifi.hidden is True and s.wifi.kind == "hex")

s, sk, pr = run("inkpot/hexpsk")
ok("inkpot hexpsk: UTF-8 SSID bytes", s.wifi and s.wifi.ssid == "Café Wi-Fi".encode())

s, sk, pr = run("inkpot/passphrase")
ok("inkpot passphrase: kind psk, secret verbatim (Review Focus 2)",
   s.wifi and s.wifi.kind == "psk" and s.wifi.secret == MF.WIFI_PW)

s, sk, pr = run("inkpot/ssh_password")
ok("inkpot ssh_password: ssh asked by pwauth, no keys",
   s.ssh_request and s.ssh_pwauth is True and s.user.keys == [])

s, sk, pr = run("inkpot/no_ssh")
ok("inkpot no_ssh: not asked, user still there", not s.ssh_request and s.ssh_pwauth is None and s.user.name == "aj")

# ---------------- Imager fixtures ----------------
s, sk, pr = run("imager/ssh_off")
ok("imager ssh_off: no ssh request, no keys", not s.ssh_request and s.user.keys == [] and s.ssh_pwauth is None)
ok("imager ssh_off: wifi + country GB", s.wifi == C.Wifi(b"HomeNet", "hex", MF.PSK, False, "GB"))
ok("imager ssh_off: packages/apt/keyboard skipped", {"packages", "apt", "keyboard"} <= set(sk))

s, sk, pr = run("imager/ssh_password")
ok("imager ssh_password: request + pwauth", s.ssh_request and s.ssh_pwauth is True)

s, sk, pr = run("imager/ssh_key_locked")
ok("imager ssh_key_locked: locked, no hash, two keys",
   s.user.locked is True and s.user.pw_hash is None and s.user.keys == [MF.KEY1, MF.KEY2])
ok("imager ssh_key_locked: pwauth false, request by keys", s.ssh_pwauth is False and s.ssh_request)
ok("imager ssh_key_locked: unquoted sudo nopasswd", s.user.sudo == "nopasswd")

s, sk, pr = run("imager/sudo_null")
ok("imager sudo_null: sudo password", s.user.sudo == "password")

s, sk, pr = run("imager/open")
ok("imager open: key-management none", s.wifi and s.wifi.kind == "open" and s.wifi.secret is None)

s, sk, pr = run("imager/hidden")
ok("imager hidden", s.wifi and s.wifi.hidden is True)

s, sk, pr = run("imager/ssid_utf8")
ok("imager ssid_utf8: literal café -> UTF-8 bytes (Review Focus 1)", s.wifi and s.wifi.ssid == b"caf\xc3\xa9")
s, sk, pr = run("imager/ssid_octets")
ok("imager ssid_octets: \\xe9 escape -> raw byte (Review Focus 1)", s.wifi and s.wifi.ssid == b"caf\xe9")
s, sk, pr = run("imager/ssid_c1")
ok("imager ssid_c1: C1 escape in a UTF-8 SSID -> UTF-8 bytes", s.wifi and s.wifi.ssid == b"a\xc2\x85b")

s, sk, pr = run("imager/yescrypt")
ok("imager yescrypt hash accepted", s.user.pw_hash == MF.HASHY)

s, sk, pr = run("imager/no_wifi")
ok("imager no_wifi: no wifi, no problems", s.wifi is None and pr == [])

# country from cmdline when network-config has none
d = boot("inkpot/wifi_key")
nc = open(os.path.join(d, "network-config")).read().replace('      regulatory-domain: "NZ"\n', "")
open(os.path.join(d, "network-config"), "w").write(nc)
open(os.path.join(d, "cmdline.txt"), "w").write("console=tty1 rootwait cfg80211.ieee80211_regdom=GB\n")
s, sk, pr = run(bootdir=d)
ok("country from cmdline.txt when network-config has none", s.wifi and s.wifi.country == "GB")

# ---------------- request rules ----------------
UD = "#cloud-config\n"
s, sk, pr = run(files={"user-data": UD + "enable_ssh: false\nusers:\n  - name: aj\n    passwd: \"%s\"\n    ssh_authorized_keys: [\"%s\"]\n" % (MF.HASH6, MF.KEY1)})
ok("enable_ssh: false wins over a key", s.ssh_off is True)
s, sk, pr = run(files={"user-data": UD + "ssh_pwauth: false\nuser:\n  name: aj\n  passwd: \"%s\"\n" % MF.HASH6})
ok("ssh_pwauth: false alone, no key -> not a request", s.ssh_request is False)
s, sk, pr = run("inkpot/wifi_key", files={"user-data": UD + "hostname: mypi\n"})
ok("Wi-Fi only, no user, no keys (Review Focus 5)", s.user is None and s.ssh_request is False and s.wifi is not None)
s, sk, pr = run(files={"user-data": UD + "user:\n  name: aj\n  plain_text_passwd: \"hunter2 two\"\n"})
ok("plain_text_passwd accepted", s.user.pw_plain == "hunter2 two" and s.user.pw_hash is None)

# ---------------- hostile ----------------
s, sk, pr = run(files={"user-data": UD + "runcmd:\n  - [rm, -rf, /]\nwrite_files:\n  - path: /x\nbootcmd: [reboot]\n"})
ok("runcmd/write_files/bootcmd only skipped", {"runcmd", "write_files", "bootcmd"} <= set(sk) and s.user is None)

d = boot()
os.symlink("/etc/passwd", os.path.join(d, "user-data"))
s, sk, pr = run(bootdir=d)
ok("symlinked user-data not read", s.user is None and any("user-data" in p and "symlink" in p for p in pr))

s, sk, pr = run(files={"user-data": UD + "#" * 65537})
ok("user-data over 64 KB not read", any("user-data" in p and "too big" in p for p in pr))
s, sk, pr = run(files={"user-data": UD.encode() + b"hostname: caf\xe9\n"})
ok("bad UTF-8 not read", s.hostname is None and any("UTF-8" in p for p in pr))
s, sk, pr = run(files={"user-data": "hostname: mypi\n"})
ok("missing #cloud-config not read", s.hostname is None and any("#cloud-config" in p for p in pr))
s, sk, pr = run(files={"user-data": UD + "- a\n- b\n"})
ok("top-level list not read", s.hostname is None and any("mapping" in p for p in pr))
s, sk, pr = run(files={"user-data": UD + "hostname: [unclosed\n"})
ok("broken YAML: problem, no crash", any("YAML" in p for p in pr))
for bad in ("root", "pilnk-svc"):
    s, sk, pr = run(files={"user-data": UD + "user:\n  name: %s\n  passwd: \"%s\"\n" % (bad, MF.HASH6)})
    ok("user %s refused" % bad, s.user is None and any(bad in p for p in pr))
s, sk, pr = run(files={"user-data": UD + 'hostname: "a\\nb"\n'})
ok("hostname with newline refused", s.hostname is None and pr)
s, sk, pr = run(files={"user-data": UD + 'user:\n  name: aj\n  passwd: "%s"\n  ssh_authorized_keys: ["%s\\nssh-rsa X"]\n' % (MF.HASH6, MF.KEY1)})
ok("key with a newline dropped", s.user.keys == [] and pr)
s, sk, pr = run(files={"user-data": UD + 'user:\n  name: aj\n  passwd: "%s"\n  ssh_authorized_keys: [%s]\n' % (MF.HASH6, ",".join(['"%s"' % MF.KEY1] * 17))})
ok("17 keys: 16 kept + problem", len(s.user.keys) == 16 and pr)
NC = "network:\n  version: 2\n  wifis:\n    wlan0:\n      access-points:\n        \"%s\":\n          password: \"%s\"\n"
s, sk, pr = run(files={"network-config": NC % ("x" * 33, "password1")})
ok("33-byte SSID refused", s.wifi is None and pr)
s, sk, pr = run(files={"network-config": NC % ("Home", "short77")})
ok("7-char password refused", s.wifi is None and pr)
s, sk, pr = run(files={"user-data": UD + 'user:\n  name: aj\n  passwd: "nothash"\n'})
ok("password that isn't a supported hash dropped", s.user is None or s.user.pw_hash is None)
s, sk, pr = run(files={"user-data": UD + 'timezone: "../../etc/shadow"\n'})
ok("bad time zone refused", s.timezone is None and pr)
s, sk, pr = run(files={"user-data": UD + 'timezone: "Mars/Olympus"\n'})
ok("unknown time zone refused", s.timezone is None and pr)

s, sk, pr = run(files={"network-config": "network:\n  wifis:\n    wlan0:\n      access-points:\n        Home:\n          password: 0123456701\n"})
ok("M-1: unquoted number as Wi-Fi password refused, not changed", s.wifi is None and pr)
s, sk, pr = run(files={"network-config": "network:\n  wifis:\n    wlan0:\n      access-points:\n        on:\n          password: \"password1\"\n"})
ok("M-1: unquoted SSID that YAML turns into true/false/number refused", s.wifi is None and pr)
s, sk, pr = run(files={"network-config": "network:\n  wifis:\n    wlan0:\n      access-points:\n        Home:\n          auth:\n            key-management: eap\n            password: \"password1\"\n"})
ok("M-2: enterprise (eap) network refused, not saved as WPA-PSK", s.wifi is None and pr)
s, sk, pr = run(files={"network-config": "network:\n  wifis:\n    wlan0:\n      access-points:\n        Home:\n          auth: \"wpa\"\n"})
ok("M-2: auth that is not a mapping refused, not saved as open", s.wifi is None and pr)
s, sk, pr = run(files={"network-config": "network:\n  wifis:\n    wlan0:\n      access-points:\n        Home:\n          auth:\n            key-management: psk\n            password: \"password1\"\n"})
ok("auth key-management psk with password accepted", s.wifi and s.wifi.kind == "psk")

# ---------------- secrets ----------------
allsk, allpr = [], []
for w in ("inkpot", "imager"):
    for case in sorted(os.listdir(os.path.join(FX, w))):
        s, sk, pr = run(w + "/" + case)
        allsk += sk
        allpr += pr
for f in ({"user-data": UD + 'user:\n  name: aj\n  passwd: "%s x"\n' % MF.HASH6},
          {"network-config": NC % ("Home", MF.WIFI_PW + "x" * 60)},
          {"user-data": UD + 'user:\n  name: root\n  passwd: "%s"\n' % MF.HASH6}):
    s, sk, pr = run(files=f)
    allsk += sk
    allpr += pr
ok("no secret text in any skipped/problem line", clean(allsk + allpr))

print("---- %d failed" % FAILS)
sys.exit(1 if FAILS else 0)
