#!/usr/bin/env python3
"""#824: an unquoted heredoc (<< WORD) runs `...` as a command while the text is
being written. install.sh had one inside the pilnk.service heredoc, so every
install ran `systemctl set-environment ...` as the operator. Backticks in an
unquoted heredoc body must be escaped (\\`). Quoted heredocs (<<'WORD') are fine."""
import os, re, sys
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OPEN = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
fails = 0
def check(name, ok):
    global fails
    print(('PASS: ' if ok else 'FAIL: ') + name)
    fails += 0 if ok else 1

def unescaped_backticks(line):
    hits, i = 0, 0
    while i < len(line):
        if line[i] == '\\':
            i += 2; continue
        if line[i] == '`':
            hits += 1
        i += 1
    return hits

def scan(path):
    bad = []
    lines = open(path, encoding='utf-8', errors='replace').read().split('\n')
    i = 0
    while i < len(lines):
        m = OPEN.search(lines[i])
        if m and not lines[i].lstrip().startswith('#'):
            quoted, word = m.group(1) != '', m.group(2)
            j = i + 1
            while j < len(lines) and lines[j].strip() != word:
                if not quoted and unescaped_backticks(lines[j]):
                    bad.append(j + 1)
                j += 1
            i = j
        i += 1
    return bad

scripts = []
for d, dirs, files in os.walk(ROOT):
    dirs[:] = [x for x in dirs if x not in ('.git', 'tests', 'node_modules')]
    scripts += [os.path.join(d, f) for f in files if f.endswith('.sh')]
check('found shell scripts to scan (%d)' % len(scripts), len(scripts) > 5)
check('install.sh is among them', any(p.endswith('/install.sh') for p in scripts))
for p in sorted(scripts):
    bad = scan(p)
    if bad:
        check('%s: no unescaped backtick in an unquoted heredoc (lines %s)' % (os.path.relpath(p, ROOT), bad), False)
check('every unquoted heredoc is free of unescaped backticks', fails == 0)
# guard the scanner itself: a planted body must be caught, a quoted one must not
import tempfile
with tempfile.NamedTemporaryFile('w', suffix='.sh', delete=False) as t:
    t.write("cat > x << EOF\nrun `date`\nEOF\ncat > y <<'EOF'\nsafe `date`\nEOF\ncat > z << EOF\nok \\`date\\`\nEOF\n")
check('scanner catches a planted backtick (line 2 only)', scan(t.name) == [2])
os.unlink(t.name)
sys.exit(1 if fails else 0)
