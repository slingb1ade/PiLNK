#!/usr/bin/env python3
"""#838: the node's code must never ride in a pilnk.io URL (URLs get logged).
Badges + arrival paths send it in the X-PiLNK-Node-Code header instead."""
import ast, os, sys
SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'app.py')
tree = ast.parse(open(SRC, encoding='utf-8').read())
strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
fails = 0
def check(name, ok):
    global fails
    print(('PASS: ' if ok else 'FAIL: ') + name)
    fails += 0 if ok else 1
url_strs = [s for s in strings if 'pilnk.io/api/' in s]
check('no pilnk.io URL string carries verify_code=', not any('verify_code=' in s for s in url_strs))
check('no pilnk.io URL string carries pilnk_code=', not any('pilnk_code=' in s for s in url_strs))
check('badges URL is bare node_showcase', 'https://pilnk.io/api/achievements.php?action=node_showcase' in strings)
check('arrival paths URL is bare apt=NZAA', 'https://pilnk.io/api/arrival-paths.php?apt=NZAA' in strings)
hdr = sum(1 for n in ast.walk(tree) if isinstance(n, ast.Dict)
          and any(isinstance(k, ast.Constant) and k.value == 'X-PiLNK-Node-Code' for k in n.keys)
          and any(isinstance(v, ast.Name) and v.id == 'NODE_VERIFY_CODE' for v in n.values))
check('two requests send NODE_VERIFY_CODE in X-PiLNK-Node-Code (got %d)' % hdr, hdr >= 2)
sys.exit(1 if fails else 0)
