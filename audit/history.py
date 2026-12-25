"""Map original failure log headers to unittest IDs. Confirm immutable profile hashes."""
import sys, tempfile, json, pathlib, re, subprocess as sp
from harvest import rows, history, put, sha

root=pathlib.Path('audit/raw')
def reference(q):
    row=next(x for x in rows if x['id']==q)
    record=json.loads((root/'historical'/(q+'.json')).read_text())
    assert record['job']['head_sha']==row['base'] and record['job']['id']==history[q] and record['job']['conclusion']=='failure'
    expected=[]; keys=set()
    for line in record['extract']:
        m=re.fullmatch(r'\S+Z (ERROR|FAIL): \w+ \(([^)]+)\)(.*)',line)
        if m:
            kind,case,extra=m.groups()
            expected.append([case,'addError' if kind=='ERROR' else 'addSubTest' if extra else 'addFailure',case+extra,'KeyError' if kind=='ERROR' else 'AssertionError'])
        match=re.fullmatch(r"\S+Z KeyError: '([0-9a-f]{64})'",line)
        if match: keys.add(match[1])
    assert len(expected)==(7 if q=='q20' else 3) and len(keys)==1
    profile=keys.pop()
    return dict(job=history[q],profile=profile,exception_digest=sha(repr(profile).encode()),expected=sorted(expected))

if __name__=='__main__':
    for q in history:
        rec=reference(q); row=next(x for x in rows if x['id']==q)
        with tempfile.TemporaryDirectory() as temp:
            path=temp+'/case'
            sp.run(['git','worktree','add','--quiet','--detach',path,row['base']],check=True)
            try:
                for ref in [row['base'],row['sha']]:
                    info=json.loads(sp.check_output([sys.executable,'-B','.github/actions/stack-conformance/adoption.py','register','--shared-repo','.','--rev',ref],cwd=path))
                    assert rec['profile']==info['profile']
            finally: sp.run(['git','worktree','remove',path],check=True)
        print(q,rec['job'],len(rec['expected']),'failure headers; capability profiles confirmed')
