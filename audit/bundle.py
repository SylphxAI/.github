"""Package raw observations into immutable evidence chunks (extract into repo root)."""
from harvest import base_dir as root,first,sha,check_zip,put,run_id
import json,zipfile,pathlib
rows=json.loads((root/'archives.json').read_bytes()); assert len(rows)==416
for r in rows: check_zip((root/'zip'/(r['name']+'.zip')).read_bytes(),r)
files=sorted(p for p in root.rglob('*') if p.is_file()); groups=[[]]; n=0
for p in files:
    size=p.stat().st_size
    if n+size>15500000: groups.append([]);n=0
    groups[-1].append(p);n+=size
manifest=[]
for i,g in enumerate(groups,1):
    name=f'T4489-{run_id}-{i}.zip';f=pathlib.Path(name)
    with zipfile.ZipFile(f,'w') as z:
        for p in g: z.writestr(zipfile.ZipInfo(str(p)),p.read_bytes())
    entry=dict(name=name,bytes=f.stat().st_size,sha256=sha(f.read_bytes()),files=len(g));manifest.append(entry); print(entry)
put(pathlib.Path(f'audit/{run_id}.json'),manifest)
