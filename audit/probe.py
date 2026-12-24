"""Exercise the frozen verifier as a CLI with observed, then damaged, real inputs."""
import argparse, copy, json, os, pathlib, subprocess as sp, tempfile, zipfile
from harvest import rows, put, sha, frozen


def corruptions(needs, jobs):
    yield 'observed', needs
    for i,job in enumerate(jobs):
        def change(label, op):
            c=copy.deepcopy(needs); op(c)
            return f'{job}/{label}',c
        yield change('absent', lambda c:c.pop(job))
        yield change('no-outputs', lambda c:c[job].pop('outputs'))
        for status in ('failure','skipped','cancelled'):
            yield change(status,lambda c:c[job].update(result=status))
        receipt=needs[job]['outputs']['unit']
        fields=receipt.split(':'); assert len(fields)==5
        for label,invalid in [
            ('swapped', needs[jobs[i-1]]['outputs']['unit']),
            ('different-run',receipt.replace(':'+fields[1]+':',':'+str(int(fields[1])-1)+':')),
            ('different-attempt',':'.join([*fields[:2],str(int(fields[2])+1),*fields[3:]])),
            ('different-head',receipt.replace(fields[3],frozen)),
            ('empty',''),('short',receipt[:-1]),('malformed',receipt[:-1]+'!'),
            ('divergent',receipt[:-1]+('a' if receipt[-1]!='a' else 'b')),
        ]: yield change(label,lambda c:c[job]['outputs'].update(unit=invalid))
    # Scope probe: is consensus itself compared against independently expected discovery?
    c=copy.deepcopy(needs)
    for key in jobs:
        out=c[key]['outputs']; out['unit']=out['unit'][:-64]+'0'*64
    yield 'unanimous-unbound-plan',c


def probe(root,q):
    row=next(x for x in rows if x['id']==q)
    run=json.loads((root/'run.json').read_text()); assert run['head_sha']==frozen
    with zipfile.ZipFile(root/'zip'/f'{q}-C-ci-ok.zip') as archive:
        raw=archive.read('needs.json'); needs=json.loads(raw)
    jobs=sorted(needs); assert jobs==['ci-range-consumer','project-control','stack','tests']
    assert all(needs[j]['result']=='success' for j in jobs)
    results=[]
    with tempfile.TemporaryDirectory() as temp:
        path=temp+'/case'
        sp.run(['git','worktree','add','--quiet','--detach',path,row['sha']],check=True)
        try:
            source=pathlib.Path(path,'scripts/project_unit.py').read_bytes()
            assert source==sp.check_output(['git','show','f47adf3961c40707932db47719b51d33e01901b4:scripts/project_unit.py'])
            for label,data in corruptions(needs,jobs):
                env=dict(PATH=os.environ['PATH'],GITHUB_RUN_ID=str(run['id']),GITHUB_RUN_ATTEMPT=str(run['run_attempt']),NEEDS=json.dumps(data,sort_keys=True),PYTHONDONTWRITEBYTECODE='1')
                result=sp.run(['python3','-m','scripts.project_unit','verify'],env=env,cwd=path,capture_output=True,text=True)
                results.append(dict(label=label,rc=result.returncode,stderr=result.stderr,stdout=result.stdout,input_sha256=sha(env['NEEDS'].encode())))
        finally:
            sp.run(['git','worktree','remove',path],check=True)
    return dict(q=q,head=row['sha'],needs_sha256=sha(raw),verifier_sha256=sha(source),interpreter=sp.check_output(['python3','--version'],text=True).strip(),results=results)


if __name__=='__main__':
    args=argparse.ArgumentParser(); args.add_argument('q',nargs='?',default='q05'); ns=args.parse_args()
    root=pathlib.Path('audit/raw'); data=probe(root,ns.q)
    put(root/'probes.json',data)
    print(len(data['results']), 'probes; accepted:', [x['label'] for x in data['results'] if not x['rc']])
