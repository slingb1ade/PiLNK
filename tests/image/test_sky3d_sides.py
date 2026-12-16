#!/usr/bin/env python3
"""#657: the A400M model is built inside-out (most faces point inward). 3D
Approach draws it both sides via livery.js; 3D Sky (static/sky3d.html) does not
load livery.js, so there it showed see-through. The real template() from
sky3d.html is lifted out and run in node with a stub GLTF loader."""
import json, os, re, shutil, subprocess, tempfile

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PAGE = open(os.path.join(REPO, "static", "sky3d.html"), encoding="utf-8").read()

def ok(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)

def lift(src, name):
    """Return the source of a top-level 'function name(' block by brace matching."""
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

tpl = lift(PAGE, "template")
ok("sky3d.html has template()", tpl is not None)
consts = re.findall(r"^const (?:BOTH_SIDES|DOUBLE_SIDED)\b[^\n]*$", PAGE, re.M)

node = shutil.which("node")
if tpl and not node:
    print("SKIP: node not found - template() not run")
elif tpl:
    js = r"""
const FrontSide=0, DoubleSide=2;
function Box3(){ this.setFromObject=()=>this; this.getSize=v=>{v.x=10;v.y=3;v.z=12;return v;}; this.getCenter=v=>v; }
function Vector3(){ this.x=0;this.y=0;this.z=0; }
function Group(){ this.rotation={set(){}}; this.userData={}; }
Group.prototype.add=function(s){ this.__scene=s; };
function mesh(){ return { isMesh:true, material:{ side:FrontSide, needsUpdate:false } }; }
function scene(){ const ms=[mesh(),mesh()]; ms[1].material=[{side:FrontSide},{side:FrontSide}];
  return { meshes:ms, scale:{setScalar(){}}, position:{set(){}}, traverse(f){ ms.forEach(f); } }; }
function GLTFLoader(){ this.load=(url,ok)=>ok({scene:scene()}); }
const THREE={FrontSide,DoubleSide,Box3,Vector3,Group,GLTFLoader};
const TPL=new Map(); let _gltf=null; const MODEL_SPAN={}, MODEL_ORIENT={}, D2R=Math.PI/180;
function modelWingWidth(k,s){ return s.x; } function tintMaterial(){}
""" + "\n".join(consts) + "\n" + tpl + r"""
const sides=g=>{ const out=[]; g.__scene.meshes.forEach(m=>(Array.isArray(m.material)?m.material:[m.material]).forEach(x=>out.push(x.side))); return out; };
(async()=>{ const r={};
  for(const k of ['a400.glb','a320.glb','c130.glb']){ const g=await template(k); r[k]=sides(g); }
  console.log(JSON.stringify(r)); })();
"""
    d = tempfile.mkdtemp()
    p = os.path.join(d, "t.js"); open(p, "w").write(js)
    out = subprocess.run([node, p], capture_output=True, text=True, timeout=30)
    try:
        r = json.loads(out.stdout.strip().splitlines()[-1])
    except Exception:
        r = {}
        print("node said: " + (out.stderr or out.stdout)[:300].replace("\n", " "))
    a400 = r.get("a400.glb", [])
    ok("A400M: every material drawn both sides", bool(a400) and all(s == 2 for s in a400))
    ok("A320: left one-sided (no cost for normal models)", r.get("a320.glb") == [0, 0, 0])
    ok("C-130: left as its file asks (one-sided in this stub)", r.get("c130.glb") == [0, 0, 0])
