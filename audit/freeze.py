"""Build immutable experimental trees with the frozen runner + its three tests."""
import json, os, pathlib, subprocess as sp, tempfile
os.environ.update(GIT_AUTHOR_DATE='1798199400 +0000',GIT_COMMITTER_DATE='1798199400 +0000',GIT_AUTHOR_NAME='Kyle Tse',GIT_COMMITTER_NAME='Kyle Tse',GIT_AUTHOR_EMAIL='hi@kylet.se',GIT_COMMITTER_EMAIL='hi@kylet.se')
F='f631c1429fdd12536cc104b4dc2dbee27057fd2b'
B='66bf913d3a5fac0e0e6543ecb3ed7a721049fa93'
sets={'policy':'71b194b b6ef93c 4584202 2ed1623 58d5062','action':'8c8c2c7 f95c7ac 96c1845 410bd00 6428b0b','workflow':'389471e 3fe41a8 ba61a35 dcd366b 8a12a51','mixed':'47de04d 24017cb b6f3048 bcf0838 b4b086f','historic':'57924b9 051e081 cad5aad','mutant':'8c8c2c7 8c8c2c7 8c8c2c7 8c8c2c7'}
mutants=[('scripts/trunk_verify.py','71c696a4f520f912','71c696a4f520f913'),('.github/workflows/rust-ci.yml','default: 0','default: 1'),('templates/cargo-config-fast.toml','opt-level = 0','opt-level = 1'),('policy/delivery/solid-web-release.json','"filename": "release.yml"','"filename": "ship.yml"')]
orders=['BCMF','CFBM','FMCB','MBFC'] # Williams square

def git(*args,data=None):return sp.check_output(['git',*args],input=data).decode().strip()
def build():
    out=[]
    for i,(kind,short,n) in enumerate([(kind,sha,n) for kind,ss in sets.items() for n,sha in enumerate(ss.split())]):
        base=git('rev-parse',short);git('read-tree',base)
        for path in ('scripts/project_unit.py','tests/test_project_unit.py'):
            git('update-index','--add','--cacheinfo','100644',git('rev-parse',F+':'+path),path)
        if kind=='mutant':
            path,a,b=mutants[n]; raw=sp.check_output(['git','show',base+':'+path]); assert raw.count(a.encode())==1
            git('update-index','--cacheinfo','100644',git('hash-object','-w','--stdin',data=raw.replace(a.encode(),b.encode())),path)
        tree=git('write-tree'); sha=git('commit-tree',tree,'-p',base,'-m',f'Audit input {i:02} (not for merge)')
        out.append(dict(id=f'q{i:02}',kind=kind,base=base,tree=tree,sha=sha,order=orders[i%4]))
    return out
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as d:
        os.environ['GIT_INDEX_FILE']=d+'/index';rows=build()
        pathlib.Path('audit/inputs.json').write_text(json.dumps(rows,indent=2)+'\n')
