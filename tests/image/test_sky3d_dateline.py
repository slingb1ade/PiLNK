#!/usr/bin/env python3
"""#709: the Signal Border outline in 3D Sky was cut flat at the date line.
signal-border.js keeps an outline's longitudes within 180 degrees of the
receiver (so an Auckland node's outline can reach 181+, one unbroken shape),
but sky3d.html's avClean2() dropped any footprint point outside -180..180.
The real avClean2() is lifted out of sky3d.html and run in node."""
import json, os, re, shutil, subprocess, tempfile

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PAGE = open(os.path.join(REPO, "static", "sky3d.html"), encoding="utf-8").read()

def ok(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)

def lift(src, name):
    i = src.find("function " + name + "(")
    if i < 0:
        return None
    j = src.index("{", i); depth = 0
    for k in range(j, len(src)):
        if src[k] == "{": depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    return None

names = ["avNum", "avInt", "avText", "avIdent", "aspLimit", "navKind", "avClean2"]
parts = [lift(PAGE, n) for n in names]
ok("sky3d.html has avClean2() and its helpers", all(parts))
skip = re.search(r"^const ASP_SKIP=[^\n]*$", PAGE, re.M)

node = shutil.which("node")
if all(parts) and not node:
    print("SKIP: node not found - avClean2() not run")
elif all(parts):
    cases = {
        # Auckland-ish receiver: east-side points run past 180 without wrapping
        "pts_east": {"footprint": {"mode": "range", "pts": [[-36.5, 174.8], [-37.0, 181.4], [-37.5, 174.7]]}},
        "rays_east": {"footprint": {"mode": "rays", "rays": [{"lat": -37.0, "lon": 182.0, "t": 1}, {"lat": -36.0, "lon": 175.0, "t": 0.5}]}},
        "pts_west": {"footprint": {"mode": "range", "pts": [[64.0, -170.0], [65.0, -181.5], [66.0, -172.0]]}},
        "pts_junk": {"footprint": {"mode": "range", "pts": [[-36.5, 174.8], [-37.0, 1e9], [-37.5, 174.7], [-38, 175]]}},
        "nav_east": {"navaids": [{"type": 3, "lat": -37, "lon": 181.0, "ident": "XX"}]},
    }
    js = (skip.group(0) if skip else "const ASP_SKIP=new Set();") + "\n" + "\n".join(parts) + r"""
const cases=%s, out={};
for(const k in cases){ const o={notams:[],airspaces:[],navaids:[],fixes:[]}; avClean2(cases[k],o); out[k]=o; }
console.log(JSON.stringify(out));
""" % json.dumps(cases)
    d = tempfile.mkdtemp(); p = os.path.join(d, "t.js"); open(p, "w").write(js)
    res = subprocess.run([node, p], capture_output=True, text=True, timeout=30)
    try:
        r = json.loads(res.stdout.strip().splitlines()[-1])
    except Exception:
        r = {}
        print("node said: " + (res.stderr or res.stdout)[:300].replace("\n", " "))
    fp = lambda k: (r.get(k) or {}).get("fp") or {}
    ok("outline point past +180 kept (east of Auckland)", len(fp("pts_east").get("pts", [])) == 3)
    ok("ray end past +180 kept", len(fp("rays_east").get("rays", [])) == 2)
    ok("outline point past -180 kept (west side)", len(fp("pts_west").get("pts", [])) == 3)
    ok("junk longitude still dropped", fp("pts_junk").get("pts") == [[-36.5, 174.8], [-37.5, 174.7], [-38, 175]])
    ok("NAVAIDs keep the -180..180 check (only the outline widens)", (r.get("nav_east") or {}).get("navaids") == [])
