"""Independent, standard-library discovery cross-check (does not run cases).

Use Python 3.15.2 with PyYAML and pytest. Run only on trusted input revisions.
"""
import collections, json, os, pathlib, subprocess as sp, sys, tempfile
from harvest import frozen, rows, put, sha

script='''import json,unittest,sys
suite=unittest.TestLoader().discover('tests')
def cases(node):
    if isinstance(node,unittest.TestSuite):
        for child in node: yield from cases(child)
    else: yield node.id()
ids=list(cases(suite))
assert not any('_FailedTest' in s for s in ids)
print(json.dumps(ids))'''

def collect(ref):
    with tempfile.TemporaryDirectory() as temp:
        path=temp+'/case'
        sp.run(['git','worktree','add','--quiet','--detach',path,ref],check=True)
        try:
            data=sp.check_output([sys.executable,'-B','-c',script],cwd=path,env={'PATH':os.environ['PATH'],'HOME':temp})
            return json.loads(data)
        finally: sp.run(['git','worktree','remove',path],check=True)

def fingerprint(ids):
    return sha(json.dumps(collections.Counter(ids),sort_keys=True,separators=(',',':')).encode())

def run():
    assert sys.version_info[:3]==(3,15,2)
    import concurrent.futures
    summaries={}
    refs=sorted({r[k] for r in rows for k in ("base","sha")})
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        seen=dict(zip(refs,pool.map(collect,refs)))
    for r in rows:
        q=r['id']; base=r['base']
        before=seen[base]; after=seen[r["sha"]]; delta=collections.Counter(after); delta.subtract(before)
        summaries[q]=dict(before=len(before),after=len(after),base=fingerprint(before),input=fingerprint(after),
            overlay={k:v for k,v in delta.items() if v},duplicates={k:v for k,v in collections.Counter(after).items() if v!=1})
        print(q,len(before),len(after),flush=True)
    put(pathlib.Path('audit/oracle.json'),summaries)

if __name__=='__main__': run()
