"""Release gate: the published files must be exactly the tested ones, and well-formed."""
import hashlib, json, py_compile, sys

def sha(p):
    with open(p, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()

ok = True
tested = json.load(open('tested.json'))['files']
for path, want in tested.items():
    got = sha(path)
    if got != want:
        print(f'FAIL {path}: does not match the tested build'); ok = False
    else:
        print(f'ok   {path}')

ips = open('patch/code.ips', 'rb').read()
p, records = 5, 0
if ips[:5] != b'PATCH':
    print('FAIL code.ips: not an IPS file'); ok = False
else:
    while ips[p:p + 3] != b'EOF':
        off = int.from_bytes(ips[p:p + 3], 'big'); n = int.from_bytes(ips[p + 3:p + 5], 'big')
        if n == 0 or off + n > 0x600000:
            print(f'FAIL code.ips: bad record at {off:#x}'); ok = False; break
        p += 5 + n; records += 1
    print(f'ok   code.ips: {records} records')

try:
    py_compile.compile('editor/fe14_editor.py', doraise=True); print('ok   editor compiles')
except py_compile.PyCompileError as e:
    print('FAIL editor:', e); ok = False

sys.exit(0 if ok else 1)
