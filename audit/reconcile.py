"""Explain raw residuals without altering compare.py or its reports."""
import ast, collections, json, pathlib, re, statistics
from harvest import put, rows
out = pathlib.Path('audit/results')
s = json.loads((out/'samples.json').read_bytes())
g = json.loads((out/'gaps.json').read_bytes())

def residuals(d):
    seen=collections.Counter(); counts=collections.Counter()
    for key,n in d.items():
        case,item,why=json.loads(key); assert not why and item.startswith(case)
        mod=case.split('.')[0]; text=item[len(case):]
        if mod in ('test_auth_surface_guard','test_stack_conformance'):
            text=re.sub(r'\b[a-f0-9]{40}\b','<rev>',text)
        elif mod in ('test_circuit_breaker_audit','test_keel_repin_source_root','test_publish_npm_cwd'):
            text=re.sub(r'/tmp/tmp[\w-]{8}\b','/tmp/<temp>',text)
        elif mod=='test_project_portability_gate':
            text=re.sub(r' at 0x[a-f0-9]+>', '>', text)
        elif mod=='test_image_lane_tools':
            claims=ast.literal_eval(text.strip()[8:-1]); claims['exp']-=claims.pop('iat'); text=str(claims)
        elif mod=='test_fail_fast_proof':
            raw=ast.literal_eval(text.strip()[6:-1]); assert raw.startswith(b'PK\x03\x04')
            text=(raw[:10]+raw[14:]).hex()
        else: raise ValueError(case)
        seen[case,text]+=n; counts[mod]+=n
    return seen,counts

assert len(s)==108 and len(g)==81 and not any(m['problems'] for m in s.values())
report={}
for k,v in g.items():
    assert list(v['events'])==['addSubTest'] and v['other']==['libtest digest/return codes']
    delta=v['events']['addSubTest']; missing,count=residuals(delta['missing']); extra,c2=residuals(delta['extra'])
    assert missing==extra and count==c2, (k,missing-extra,extra-missing)
    report[k]=dict(changed_labels=count.total(),by_module=count)
put(out/'residuals.json',report)
print('changed',collections.Counter(d['changed_labels'] for d in report.values()))
for a in 'BCFM':
    allrows=[s[r['id']+'-'+a] for r in rows]; primary=allrows[:20]
    print(a,sum(x['runner'] for x in allrows),sum(x['seconds']>900 for x in primary),sum(x['seconds']>900 for x in allrows),sum(x['unit_runner'] for x in primary),sorted(x['unit_span'] for x in primary)[-2])
for field in ('start','addSubTest','assert','unmarked','addSkip','native','red'):
    data=[s[r['id']+'-B']['counts'].get(field,0) for r in rows]
    print(field,min(data),max(data),sum(data[:20]),sum(data))
print('skips',len(set(m['digests']['addSkip'] for m in s.values())))
print('vms',collections.Counter(m['environment']['tests']['hardware'][-1] for m in s.values()))
print('images',collections.Counter(v[-1] for m in s.values() for v in m['identity'].values()))
for tool in ('libtest','vitest','junit'):
    print(tool,len({m['consumers'][tool][0][1] for m in s.values()}))
print([r[3] for r in s['q25-B']['reds']]);print(s['q05-C']['identity']['tests'])
