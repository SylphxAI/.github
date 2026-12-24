import json,gzip,sys,pathlib,zipfile,subprocess,re
root=pathlib.Path(sys.argv[1]); fs=sorted(root.glob('zip/*.zip')); assert len(fs)==416
out=open('/tmp/scanraw','wb');n=0
for f in fs:
 with zipfile.ZipFile(f) as z:
  for name in z.namelist():
   for l in z.open(name):
    if name.endswith('.jsonl'):
     t=json.loads(l)
     if t[1] not in ('addSubTest','native','addError','addSkip','addFailure'):continue
    out.write(l);n+=1
for p in root.glob('diagnostics/*.json'):out.write(p.read_bytes())
out.write(gzip.decompress((root/'jobs.json.gz').read_bytes()));out.close();print(len(fs),n)
