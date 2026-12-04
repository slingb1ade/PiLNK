#!/usr/bin/env python3
"""#816 Task 4: image/make-imager-list.py builds Raspberry Pi Imager's OS list entry."""
import copy, hashlib, importlib.util, json, lzma, os, sys, tempfile

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FX = os.path.join(REPO, "tests", "image", "fixtures", "imager-list")
FAILS = 0


def ok(name, cond):
    global FAILS
    if not cond:
        FAILS += 1
    print(("PASS: " if cond else "FAIL: ") + name)


try:
    spec = importlib.util.spec_from_file_location("mil", os.path.join(REPO, "image", "make-imager-list.py"))
    M = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(M)
except Exception as e:
    print("FAIL: image/make-imager-list.py loads (%s)" % type(e).__name__)
    sys.exit(1)
import jsonschema  # noqa: E402

OS = json.load(open(os.path.join(FX, "pilnk-os.json")))
SCHEMA = json.load(open(os.path.join(FX, "os-list-schema-subset.json")))

e = M.build_entry(OS, 123, "ab" * 32)
want = {"name", "description", "icon", "url", "extract_size", "extract_sha256", "image_download_size",
        "image_download_sha256", "release_date", "devices", "init_format", "capabilities", "website",
        "architecture"}
ok("entry has exactly the expected keys", set(e) == want)
ok("url / download size / sha from pilnk-os.json", e["url"] == OS["image"]["url"]
   and e["image_download_size"] == OS["image"]["size_bytes"] and e["image_download_sha256"] == OS["image"]["sha256"])
ok("extract size + sha passed through", e["extract_size"] == 123 and e["extract_sha256"] == "ab" * 32)
ok("init_format cloudinit-rpi (Imager shows its settings screen)", e["init_format"] == "cloudinit-rpi")
ok("release date + name + version in description", e["release_date"] == "2026-11-30" and e["name"] == "PiLNK OS"
   and "2026.11.30" in e["description"])
ok("boards Pi 4 only -> pi4-64bit only (never claim Pi 5 early)", e["devices"] == ["pi4-64bit"])
o2 = copy.deepcopy(OS)
o2["boards"] = ["Raspberry Pi 4", "Raspberry Pi 5"]
ok("boards Pi 4 + Pi 5 -> both tags", M.build_entry(o2, 1, "0" * 64)["devices"] == ["pi4-64bit", "pi5-64bit"])
ok("passwordless sudo offered", e["capabilities"] == ["passwordless_sudo"])
try:
    jsonschema.validate({"os_list": [e]}, SCHEMA)
    ok("validates against Imager's OS list schema", True)
except jsonschema.ValidationError:
    ok("validates against Imager's OS list schema", False)
ok("no NZ-only wording", "NZ" not in json.dumps(e) and "New Zealand" not in json.dumps(e))

# main(): real (tiny) .img.xz, size + sha computed while streaming
d = tempfile.mkdtemp()
raw = os.urandom(300000) + b"\0" * 700000
xz = lzma.compress(raw)
img = os.path.join(d, "PiLNK-OS-2026.11.30.img.xz")
open(img, "wb").write(xz)
o3 = copy.deepcopy(OS)
o3["image"]["size_bytes"] = len(xz)
o3["image"]["sha256"] = hashlib.sha256(xz).hexdigest()
pj = os.path.join(d, "pilnk-os.json")
json.dump(o3, open(pj, "w"))
out = os.path.join(d, "os_list.json")
rc = M.main([pj, img, out])
got = json.load(open(out)) if os.path.exists(out) else {}
ok("main: rc 0 and writes {os_list: [entry]}", rc == 0 and list(got) == ["os_list"] and len(got["os_list"]) == 1)
ok("main: extract_size / extract_sha256 of the decompressed image",
   got.get("os_list", [{}])[0].get("extract_size") == len(raw)
   and got["os_list"][0].get("extract_sha256") == hashlib.sha256(raw).hexdigest())

for label, mut in (("download sha differs", lambda o: o["image"].update(sha256="0" * 64)),
                   ("download size differs", lambda o: o["image"].update(size_bytes=1)),
                   ("not released", lambda o: o.update(released=False)),
                   ("unknown board", lambda o: o.update(boards=["Raspberry Pi 3"]))):
    o4 = copy.deepcopy(o3)
    mut(o4)
    json.dump(o4, open(pj, "w"))
    out2 = os.path.join(d, "x-%d.json" % abs(hash(label)))
    rc = M.main([pj, img, out2])
    ok("refuses when %s (no file written)" % label, rc != 0 and not os.path.exists(out2))

cut = xz[: len(xz) // 2]
open(img, "wb").write(cut)
o5 = copy.deepcopy(o3)
o5["image"]["size_bytes"] = len(cut)
o5["image"]["sha256"] = hashlib.sha256(cut).hexdigest()
json.dump(o5, open(pj, "w"))
out3 = os.path.join(d, "cut.json")
ok("refuses a .img.xz that is cut short (no file written)", M.main([pj, img, out3]) != 0 and not os.path.exists(out3))

raw2 = os.urandom(5000)
multi = lzma.compress(raw) + lzma.compress(raw2)
open(img, "wb").write(multi)
o6 = copy.deepcopy(OS)
o6["image"]["size_bytes"] = len(multi)
o6["image"]["sha256"] = hashlib.sha256(multi).hexdigest()
json.dump(o6, open(pj, "w"))
out4 = os.path.join(d, "multi.json")
rc = M.main([pj, img, out4])
g4 = json.load(open(out4)) if os.path.exists(out4) else {"os_list": [{}]}
ok("M-7: two xz streams -> extract size/sha of both", rc == 0 and g4["os_list"][0].get("extract_size") == len(raw) + len(raw2)
   and g4["os_list"][0].get("extract_sha256") == hashlib.sha256(raw + raw2).hexdigest())
M.CHUNK = 4096
cut2 = lzma.compress(raw) + lzma.compress(raw2)[:30]
open(img, "wb").write(cut2)
o7 = copy.deepcopy(OS)
o7["image"]["size_bytes"] = len(cut2)
o7["image"]["sha256"] = hashlib.sha256(cut2).hexdigest()
json.dump(o7, open(pj, "w"))
out5 = os.path.join(d, "cut2.json")
try:
    rc = M.main([pj, img, out5])
    ok("M-7: second stream cut short -> clean refusal", rc != 0 and not os.path.exists(out5))
except Exception:
    ok("M-7: second stream cut short -> clean refusal", False)

print("---- %d failed" % FAILS)
sys.exit(1 if FAILS else 0)
