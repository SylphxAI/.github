"""Build immutable experimental trees with the frozen runner + its three tests."""
import json, os, pathlib, subprocess as sp, tempfile
os.environ.update(GIT_AUTHOR_DATE='1798105383 +0000',GIT_COMMITTER_DATE='1798105383 +0000',GIT_AUTHOR_NAME='Kyle Tse',GIT_COMMITTER_NAME='Kyle Tse',GIT_AUTHOR_EMAIL='hi@kylet.se',GIT_COMMITTER_EMAIL='hi@kylet.se')
F='f47adf3961c40707932db47719b51d33e01901b4'
B='66bf913d3a5fac0e0e6543ecb3ed7a721049fa93'
sets={'policy':'071a959 3e26acd 5416bec 8d02936 8978b87','action':'66bf913 e8c4383 5485f4e fdc7ffc 956a4ce','workflow':'030193a 6346dab 343d209 fa55989 38d20cb','mixed':'92b83bc 947764e 57ab292 a4e7847 4e8e78c','historic':'57924b9 051e081 cad5aad','mutant':'66bf913 66bf913 66bf913'}
mutants=[('.github/actions/stack-conformance/storage_keys.py','SPIRON_PROFILES_KEY|',''),('.github/workflows/project-control.yml','contribution-scope: commits','contribution-scope: all'),('.github/workflows/pr-metadata.yml','reopened, edited, ready_for_review','reopened, ready_for_review')]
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
