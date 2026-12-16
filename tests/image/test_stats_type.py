#!/usr/bin/env python3
"""#579: node_stats top_types read UNKNOWN on nodes whose decoder sends no
't' field (dump1090-fa). The stats loop must fall back to AIRCRAFT_DB, the
same hex -> type table /flights already uses. app.py starts threads on
import, so the helper is lifted out of the source and run on its own."""
import ast, os, re

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
APP = open(os.path.join(REPO, "app.py"), encoding="utf-8").read()

def ok(name, cond):
    print(("PASS: " if cond else "FAIL: ") + name)

tree = ast.parse(APP)
fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_stats_type"), None)
ok("app.py has _stats_type()", fn is not None)
if fn is not None:
    ns = {"AIRCRAFT_DB": {"C81D93": {"t": "A320", "r": "ZK-OJR"}, "7C6DB8": {"t": "", "r": "VH-X"}}}
    exec(compile(ast.Module([fn], []), "app.py", "exec"), ns)
    t = ns["_stats_type"]
    ok("decoder type wins", t({"hex": "c81d93", "t": "b738"}) == "B738")
    ok("decoder 'type' key still read", t({"hex": "c81d93", "type": "a21n"}) == "A21N")
    ok("no decoder type: lowercase hex found in DB", t({"hex": "c81d93"}) == "A320")
    ok("blank decoder type falls back to DB", t({"hex": "c81d93", "t": "  "}) == "A320")
    ok("DB entry with blank type -> UNKNOWN", t({"hex": "7c6db8"}) == "UNKNOWN")
    ok("hex not in DB -> UNKNOWN", t({"hex": "abcdef"}) == "UNKNOWN")
    ok("no hex -> UNKNOWN", t({}) == "UNKNOWN")
    ns["AIRCRAFT_DB"] = {}
    ok("empty DB -> UNKNOWN", t({"hex": "c81d93"}) == "UNKNOWN")
    ns["AIRCRAFT_DB"] = None
    ok("DB not a dict -> UNKNOWN, no crash", t({"hex": "c81d93"}) == "UNKNOWN")

stats = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "compute_node_stats"), None)
src = ast.get_source_segment(APP, stats) if stats else ""
ok("compute_node_stats takes ac_type from _stats_type(ac)",
   re.search(r"^\s*ac_type = _stats_type\(ac\)\s*$", src, re.M) is not None)
ok("compute_node_stats no longer reads 't' directly for the type",
   "ac.get('t'" not in src)
