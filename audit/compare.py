"""Independent replay. From repository root: python3 audit/compare.py [--partial]."""
import argparse, csv, gzip, json, math, pathlib, random, re, statistics, subprocess, zipfile
from collections import Counter, defaultdict
from datetime import datetime
from history import reference, history
from harvest import frozen, rows, put, sha, check_zip, run_id, first, base_dir

root = base_dir
out = pathlib.Path('audit/initial' if first else 'audit/results')
workers = ['ci-range-consumer','project-control','stack','tests']
agg = 'ci-ok'
arms = 'BCFM'
F = 'f47adf3961c40707932db47719b51d33e01901b4'
encode = lambda data: json.dumps(data,sort_keys=True,separators=(',',':'))
digest = lambda data: sha(encode(data).encode())

def git(*args): return subprocess.check_output(['git',*args])
def seconds(a,b): return int((datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds())
def elapsed(job): return seconds(job['started_at'],job['completed_at'])
def read(name): return json.loads((root/name).read_bytes())
def match(test,problems,reason):
    if not test: problems.append(reason)


def expected(row):
    ref=row['sha']
    assert git('rev-parse',ref+'^{tree}').decode().strip()==row['tree']
    assert git('rev-parse',ref+'^').decode().strip()==row['base']
    files=re.sub(rb' blob (\w+)\t',rb' \1 0\t',git('ls-tree','-r',ref,'tests'))
    return [ref,row['tree'],sha(git('show',frozen+':audit/observe.py')),sha(git('show',F+':scripts/project_unit.py')),sha(files),sha(git('show',ref+':.github/actions/setup-ci-test/ci_test.py'))]


def environment(raw,expect,slot,a,problems):
    lines=raw.decode().splitlines(); hashes=re.findall(r'^([0-9a-f]{64})  (.+)$',raw.decode(),re.M)
    code=[h for h,_ in hashes]
    native=slot=='tests'
    match(len(hashes)==(9 if native else 4),problems,slot+' identity fields')
    match(lines[:2]+code[:2]+code[3:4]==expect[:5],problems,slot+' HEAD/tree/observer/scheduler/tests')
    match('Python 3.15.2' in lines and ('unittest-parallel==1.9.0' in lines)==(a in 'FM'),problems,slot+' interpreter/stock')
    if native: match(code[6:7]==[expect[5]],problems,slot+' consumer')
    return dict(binary=code,packages=sorted(l for l in lines if '==' in l and not l.startswith(('coverage==','unittest-parallel=='))),
                hardware=[s for s in lines if s.startswith(('model name','max ')) or re.fullmatch(r'\d+( \d+)?',s)])


def footprint(jobs,planned,problems):
    match(sorted(jobs)==planned,problems,'allocated jobs')
    start=min(j['started_at'] for j in jobs.values()); end=max(j['completed_at'] for j in jobs.values())
    unit=[s for j in jobs.values() for s in j['steps'] if s['name']=='Unit tests' and s['started_at'] and s['completed_at'] and s['conclusion']!='skipped']
    match(len(unit)==len(set(planned)&set(workers)),problems,'unit step count')
    match(all(j['labels']==['ubuntu-latest'] and j['runner_group_name']=='GitHub Actions' for j in jobs.values()),problems,'runner class')
    lo=min((s['started_at'] for s in unit),default=start); hi=max((s['completed_at'] for s in unit),default=end)
    return dict(start=start,end=end,seconds=seconds(start,end),runner=sum(map(elapsed,jobs.values())),
        unit_span=seconds(lo,hi),unit_runner=sum(map(elapsed,unit)),pre=seconds(start,lo),post=seconds(hi,end),
        ids={k:j['id'] for k,j in jobs.items()},conclusions={k:j['conclusion'] for k,j in jobs.items()},
        status='pass' if all(j['conclusion']=='success' for j in jobs.values()) else 'reject')


def native_norm(x):
    return re.sub(r'/ci-test\.[A-Za-z0-9]{8}/ci-test','/ci-test.DIR/ci-test',re.sub(r'/ci-test-runners-[\w-]+/','/ci-test-runners-DIR/',x))


def stream(lines,bag,p,slot,meta):
    active=None
    for line in lines:
        ts,tag,case,*detail=json.loads(line)
        if tag=='identity': meta['identity'][slot]=[case,*detail]; continue
        if tag=="instrument": meta.setdefault("instrumented",{}).setdefault(slot,[]).append(case); continue
        if tag=='stock': meta['stock'][slot]=[case,digest(sorted(detail[0]))]; continue
        if tag=='start':
            match(active is None,p,slot+' nested start'); active=case
            bag['start'][case]+=1; bag['at:'+slot][case]+=1; continue
        match(active==case,p,slot+' inactive case '+case)
        if tag=='finish':
            marks,=detail; active=None; bag['finish'][case]+=1
            for site,count in marks.items(): bag['assert'][encode([case,site])]+=count
            if not marks: bag['unmarked'][case]+=1
        elif tag in ('startTest','stopTest'):
            match(detail==[case,None],p,slot+' result identity'); bag[tag][case]+=1
        elif tag=='native':
            argv,rc,binary=detail; cmd=[native_norm(s) for s in argv]
            bag['native'][encode([case,cmd,rc])]+=1
            if '--' in cmd:
                tool=cmd[cmd.index('--format')+1]
                meta['consumers'].setdefault(tool,[]).append([rc,binary])
                match(slot=='tests' and binary is not None,p,slot+' missing native binary')
        elif tag.startswith('add'):
            item,why=detail
            bag[tag][encode([case,item,why])]+=1
            if (tag in ('addError','addFailure','addUnexpectedSuccess') or tag=='addSubTest' and why):
                meta['reds'].append([slot,case,tag,item,why]); bag['red'][case]+=1
        else: raise ValueError(tag)
    match(active is None,p,slot+' unterminated')


def receipts(data,jobs,head,run,p):
    match(sorted(data)==workers,p,'receipt jobs'); plans=set(); failed=[]
    for key in workers:
        rec=data.get(key,{}); state=rec.get('result'); value=rec.get('outputs',{}).get('unit','')
        match(state==jobs.get(key,{}).get('conclusion'),p,key+' result')
        if state!='success': failed.append(key); continue
        identity=':'.join([key,str(run_id),str(run['run_attempt']),head,''])
        match(value.startswith(identity) and re.fullmatch('[a-f0-9]{64}',value[len(identity):]),p,key+' invalid receipt')
        plans.add(value[len(identity):])
    match(len(plans)<=1,p,'receipt divergence')
    match(jobs.get(agg,{}).get('conclusion')==('failure' if failed else 'success'),p,'aggregate outcome')
    return sorted(plans)


def sample(row,a,exp,jobs,archives,run):
    planned=['tests'] if a=='B' else sorted(workers+[agg]); key=row['id']+'-'+a
    bag=defaultdict(Counter); p=[]
    meta=dict(key=key,problems=p,environment={},identity={},stock={},consumers={},reds=[],**footprint(jobs,planned,p))
    for slot in planned:
        name=key+'-'+slot
        if name not in archives: p.append('missing '+name); continue
        path=root/'zip'/(name+'.zip'); check_zip(path.read_bytes(),archives[name])
        with zipfile.ZipFile(path) as z:
            if slot==agg:
                meta['plans']=receipts(json.loads(z.read('needs.json')),jobs,row['sha'],run,p); continue
            if 'environment' not in z.namelist(): p.append('missing environment '+slot); continue
            env=environment(z.read('environment'),exp,slot,a,p); meta['environment'][slot]=env
            for f in z.namelist():
                if f.endswith('.jsonl'):
                    with z.open(f) as lines: stream(lines,bag,p,slot,meta)
            ident=meta['identity'].get(slot,[])
            match(ident[:2]==[a,slot] and ident[3:5]==[4,4],p,slot+' identity/cpu')
            if a in 'FM':
                stock=meta['stock'].get(slot,[])
                match(stock[1:]==[digest(sorted(bag['at:'+slot].elements()))],p,slot+' stock coverage')
                if stock and meta.get('plans'): match(stock[0] in meta['plans'],p,slot+' stock digest')
    for tag in ('finish','startTest','stopTest'):
        match(bag['start'] and bag[tag]==bag['start'],p,tag+' coverage')
    match(bool(meta['reds'])==(meta['status']=='reject'),p,'case failure / workflow verdict disagreement')
    for slot in set(planned)&set(workers):
        match(jobs.get(slot,{}).get('conclusion')==('failure' if any(r[0]==slot for r in meta['reds']) else 'success'),p,slot+' outcome')
    for tool,codes in [('libtest',[0,0,1,1,1,101,0]),('junit',[0,1,5,1,2]),('vitest',[0,1,1,1,1])]:
        seen=meta['consumers'].get(tool,[])
        match([x[0] for x in seen]==codes and len({x[1] for x in seen})==1,p,tool+' executions')
    meta.update(counts={k:c.total() for k,c in bag.items()},digests={k:digest(c) for k,c in bag.items()},skips=sorted(bag['addSkip'].elements()))
    return meta,bag


def diff(ref,test):
    delta={}
    for tag in sorted(set(ref)|set(test)):
        if tag.startswith('at:') or ref[tag]==test[tag]: continue
        delta[tag]={'missing':ref[tag]-test[tag],'extra':test[tag]-ref[tag]}
    return delta


def compare(base,m):
    issues=[]; env=base['environment'].get('tests',{})
    for slot,other in m['environment'].items():
        match(env.get('packages')==other['packages'],issues,slot+' Python packages')
        match(env.get('binary',[])[:(9 if slot=='tests' else 4)]==other['binary'],issues,slot+' binary')
    match(base['status']==m['status'],issues,'verdict')
    for k in ('libtest','vitest','junit'):
        match(base['consumers'].get(k)==m['consumers'].get(k),issues,k+' digest/return codes')
    return issues


def p95(xs): return sorted(xs)[math.ceil(.95*len(xs))-1]
def statistics_for(data):
    x=lambda a,f='seconds':[r[a][f] for r in data]
    b=x('B'); c=x('C'); ratios=[i/j for i,j in zip(b,c)]
    values={f'p95_{a}':p95(x(a)) for a in arms}
    values.update({f'runner_{a}':sum(x(a,'runner')) for a in arms})
    values.update(median_BC=statistics.median(ratios),p95_BC=p95(b)/p95(c),p95_paired_CB=p95([1/v for v in ratios]),
                  runner_CB=values['runner_C']/values['runner_B'],p95_F_minus_C=values['p95_F']-values['p95_C'],p95_M_minus_C=values['p95_M']-values['p95_C'])
    return values


def summary(data):
    stats=statistics_for(data); rng=random.Random(6113); n=10000; dist=defaultdict(list)
    for i in range(n):
        for k,v in statistics_for(rng.choices(data,k=len(data))).items(): dist[k].append(v)
    ci={k:[sorted(v)[249],sorted(v)[9749]] for k,v in dist.items()}
    return {'values':stats,'bootstrap95':ci}


def main(partial):
    run=read('run.json'); assert run['id']==run_id and run['head_sha']==frozen and run['run_attempt']==1
    assert partial or run['status']=='completed'
    oracle=json.loads(pathlib.Path('audit/oracle.json').read_text())
    assert set(oracle)=={r['id'] for r in rows}
    jobs=json.loads(gzip.decompress((root/'jobs.json.gz').read_bytes()))
    grouped=defaultdict(dict); slots=[]; runners=[]
    for j in jobs:
        key,slot=j['name'].split(' / ')
        assert j['head_sha']==frozen and j['run_id']==run_id and j['run_attempt']==1
        if j['conclusion']=='skipped': continue
        assert slot not in grouped[key]; grouped[key][slot]=j
        if j['completed_at']:
            slots.extend([(j['started_at'],1),(j['completed_at'],-1)]); runners.append(j['runner_id'])
    archives={a['name']:a for a in read('archives.json')}
    assert len(archives)==len(read('archives.json'))
    meta={}; gaps={}; table=[]; order=[]; pairs=[]; overlap=[]; last=''
    for r in rows:
        byarm={}; exp=expected(r); q=r['id']
        for a in r['order']:
            key=q+'-'+a; js=grouped.get(key,{})
            if partial and (not js or not all(j['completed_at'] and key+'-'+k in archives for k,j in js.items()) or (a!='B' and agg not in js)): continue
            m,bag=sample(r,a,exp,js,archives,run); byarm[a]=bag
            o=oracle[q]
            match(o['input']==m['digests'].get('start') and o['after']==m['counts'].get('start'),m['problems'],'independent discovery mismatch')
            match(not o['duplicates'] and o['after']-o['before']==len(o['overlay']) and len(o['overlay']) in (0,3) and all(k.startswith('test_project_unit.ProjectUnitTests.') and v==1 for k,v in o['overlay'].items()),m['problems'],'baseline overlay mismatch')
            if q in history:
                rec=reference(q)
                match(sorted([case,tag,item,why[0]] for _,case,tag,item,why in m['reds'])==rec['expected'],m['problems'],'historical rejection reasons')
                match(all(why[-1]==rec['exception_digest'] for *_,why in m['reds'] if why[0]=='KeyError'),m['problems'],'historical profile fingerprint')
            meta[key]=m; order.append(key)
            if m['start']<last: overlap.append(key)
            last=m['end']
            print(key,m['seconds'],m['runner'],m['status'],m['counts'].get('start'),m['counts'].get('assert'),m['problems'])
        if 'B' not in byarm: continue
        for a,bag in byarm.items():
            key=q+'-'+a
            if a=='B': continue
            change=diff(byarm['B'],bag); mismatch=compare(meta[q+'-B'],meta[key])
            if change or mismatch:
                gaps[key]=dict(events=change,other=mismatch)
                print('delta',key,{tag:[v.total() for v in counts.values()] for tag,counts in change.items()},mismatch)
        if len(byarm)==4:
            ar={a:meta[q+'-'+a] for a in arms}
            if len(table)<20 and int(q[1:])<20: pairs.append(ar)
            basic=['seconds','runner','unit_span','unit_runner','pre','post','status']
            table.append(dict(q=q,kind=r['kind'],base=r['base'],order=r['order'],speedup=ar['B']['seconds']/ar['C']['seconds'],**{a+'_'+k:ar[a][k] for a in arms for k in basic}))
    peak=live=0
    for _,v in sorted(slots): live+=v; peak=max(peak,live)
    report=dict(jobs=len(jobs),charged_jobs=len(runners),unique_runners=len(set(runners)),peak=peak,overlap=overlap,
                order=sorted(meta,key=lambda k:meta[k]['start']),artifacts=len(archives),pairs=len(pairs))
    if first:
        report['censored']=[k for k,m in meta.items() if 'cancelled' in m['conclusions'].values()]
        report['runner_all']={a:sum(m['runner'] for k,m in meta.items() if k.endswith(a)) for a in arms}
        for entry in table:
            if entry['q']+'-B' in report['censored']: entry.update(speedup=None,B_status='timeout')
    elif len(pairs)==20: report.update(summary(pairs))
    if not partial:
        assert len(table)==27 and set(grouped)==set(meta) and len(meta)==108
        assert len(jobs)==540 and report['order']==order and not overlap and peak<=4
        assert len(runners)==432 and len(runners)==len(set(runners))
        assert len(archives)==432
    for name,value in [('samples',meta),('gaps',gaps),('summary',report)]: put(out/(name+'.json'),value)
    if table:
        with open(out/'pairs.csv','w') as f:
            w=csv.DictWriter(f,fieldnames=table[0],lineterminator='\n'); w.writeheader(); w.writerows(table)
    print('metrics',report.get('values'))

if __name__=='__main__':
    cli=argparse.ArgumentParser(); cli.add_argument('--partial',action='store_true'); main(cli.parse_args().partial)
