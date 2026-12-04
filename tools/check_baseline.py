from pathlib import Path
import hashlib, json, sys
r=Path(__file__).resolve().parents[1]
m=json.loads((r/'manifest.json').read_text())
errors=[]
for p,h in m.items():
    f=r/p
    if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest()!=h: errors.append(p)
if (r/'AGENTS.md').read_bytes()!=(r/'CLAUDE.md').read_bytes(): errors.append('agent instructions mismatch')
print(f'Integrity: {len(m)} files; errors: {len(errors)}')
for e in errors: print(e)
print('Integrity is not G0. Semantic review and technical evidence remain required.')
sys.exit(bool(errors))
