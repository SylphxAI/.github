"""Independent, per-process, outer unittest event recorder (CPython 3.15)."""
import types, ast, collections, functools, hashlib, json, os, pathlib, re, runpy, subprocess, sys, time, unittest

ROOT = pathlib.Path.cwd()
OUT = pathlib.Path(os.environ['RAW'])
if __name__=='__main__': sys.path[0] = str(ROOT)
active = None
files = {}

def emit(event, *args):
    pid = os.getpid()
    if pid not in files:
        files[pid] = open(OUT / f'{pid}.jsonl', 'a', buffering=1)
    files[pid].write(json.dumps([time.time_ns(),event,*args],separators=(',',':'))+'\n')

def sha(file):
    return hashlib.sha256(pathlib.Path(file).read_bytes()).hexdigest()

# Count dynamic assertion invocations (including helpers), not source occurrences.
# Index by bytecode source location and target. Also count executed bare assert lines.
@functools.cache
def bare(file):
    return {n.lineno for n in ast.walk(ast.parse(pathlib.Path(file).read_bytes())) if isinstance(n,ast.Assert)}

@functools.cache
def local(code):
    return code.co_filename.startswith(str(ROOT)+'/tests/')

def calls(code, offset, callee, first):
    if not local(code): return sys.monitoring.DISABLE
    if active is not None and type(callee) in (types.FunctionType,types.MethodType,types.BuiltinFunctionType):
        name=getattr(callee,'__name__','')
        if name.startswith(('assert','fail','require','guard')):
            marks[f'{os.path.basename(code.co_filename)}:{code.co_qualname}:{offset}:{name}']+=1

def lines(code, line):
    if not local(code) or line not in bare(code.co_filename): return sys.monitoring.DISABLE
    if active is not None: marks[f'{os.path.basename(code.co_filename)}:{line}:assert']+=1

# Observe native invocations without changing commands, environments or return codes.
run = subprocess.run
def native(*a, **k):
    result=run(*a, **k)
    if active and active.startswith('test_ci_test_runners.'):
        args=result.args
        if isinstance(args,list):
            args=[str(x) for x in args]
            binary=args[args.index('--')+1] if '--' in args else None
            emit('native',active,args,result.returncode,sha(binary) if binary and os.path.isfile(binary) else None)
    return result
subprocess.run=native

original = unittest.TestCase.run
def record(test, result=None):
    global active,marks
    if active is not None or result is None:
        return original(test,result)
    active=test.id(); marks=collections.Counter(); emit('start',active)
    instance={}
    for key in ('startTest','stopTest','addSubTest','addSkip','addError','addFailure','addExpectedFailure','addUnexpectedSuccess','addSuccess'):
        instance[key]=vars(result).get(key)
        fn=getattr(result,key)
        def watch(*a,_key=key,_fn=fn,**kw):
            item=a[1] if _key=='addSubTest' else a[0]
            err=a[-1] if _key in ('addSubTest','addError','addFailure','addExpectedFailure') else None
            why=None
            if err:
                tb=err[2]; frames=[]
                while tb:
                    frames.append([os.path.basename(tb.tb_frame.f_code.co_filename),tb.tb_lineno]); tb=tb.tb_next
                why=[err[0].__name__, frames, hashlib.sha256(str(err[1]).encode()).hexdigest()]
            emit(_key,active,item.id(),a[1] if _key=='addSkip' else why)
            return _fn(*a,**kw)
        setattr(result,key,watch)
    try:
        return original(test,result)
    finally:
        for key,old in instance.items():
            if old is None: delattr(result,key)
            else: setattr(result,key,old)
        emit('finish',active,marks); active=None
unittest.TestCase.run=record

# The stock command uses spawn. The wrapper is reimported under __mp_main__.
def monitor():
    m=sys.monitoring; mid=4
    m.use_tool_id(mid,'unit-audit')
    for event,cb in [(m.events.CALL,calls),(m.events.LINE,lines)]: m.register_callback(mid,event,cb)
    # No global monitoring. Instrument only imported test bytecode, before execution.
    from importlib.machinery import SourceFileLoader
    load=SourceFileLoader.get_code
    def register(code,has_assert):
        m.set_local_events(mid,code,m.events.CALL | (m.events.LINE if has_assert else 0))
        for c in code.co_consts:
            if isinstance(c,types.CodeType): register(c,has_assert)
    def inspect(loader,name):
        code=load(loader,name)
        if code and local(code):
            register(code,bool(re.search(rb"\bassert\b",pathlib.Path(code.co_filename).read_bytes())) and bool(bare(code.co_filename)))
            emit('instrument',name)
        return code
    SourceFileLoader.get_code=inspect

if hasattr(sys,'monitoring'): monitor()

def discover(verify=False):
    from unittest_parallel.main import _iter_fixture_suites, _iter_module_suites, _iter_test_cases
    full=unittest.TestLoader().discover('tests')
    groups=_iter_fixture_suites if os.environ['ARM']=='F' else _iter_module_suites
    slots=['tests','stack','ci-range-consumer','project-control']
    plan={s:[] for s in slots}; i=0
    for group in groups(full):
        ids=[t.id() for t in _iter_test_cases(group)]
        if any(t.startswith('test_ci_test_runners.') for t in ids): dest='tests'
        else: dest=slots[i%4]; i+=1
        plan[dest].extend(ids)
    digest=hashlib.sha256(json.dumps(plan).encode()).hexdigest()
    if verify: return digest
    emit('stock',digest,plan[os.environ['GITHUB_JOB']])
    # Exact unittest -k patterns. A leading * opts out of substring mode;
    # verify the actual selected multiset at discovery even on suffix collisions.
    loader=unittest.TestLoader; before=loader.discover
    want=plan[os.environ['GITHUB_JOB']]
    def checked(self,*a,**kw):
        suite=before(self,*a,**kw)
        if sorted(t.id() for t in _iter_test_cases(suite))!=sorted(want): raise RuntimeError('stock selector mismatch')
        return suite
    loader.discover=checked
    return digest,[x for case in want for x in ('-k','*'+case)]

if __name__=='__main__':
    arm=os.environ['ARM']; job=os.environ['GITHUB_JOB']
    emit('identity',arm,job,sys.version,os.cpu_count(),len(os.sched_getaffinity(0)),os.environ.get('ImageVersion'))
    if job=='ci-ok':
        from scripts.project_unit import prefix,JOBS
        expected=discover(True); needs=json.loads(os.environ['NEEDS'])
        for j in JOBS:
            r=needs.get(j,{})
            if r.get('result')!='success' or r.get('outputs',{}).get('unit')!=prefix(j)+expected: raise SystemExit('invalid stock '+j)
    elif arm in ('B','C'):
        mod='unittest' if arm=='B' else 'scripts.project_unit'
        sys.argv=[mod]+(['discover','-s','tests'] if arm=='B' else [job])
        runpy.run_module(mod,run_name='__main__',alter_sys=True)
    else:
        from unittest_parallel.main import main
        digest,patterns=discover()
        try: main(['-s','tests','--level','fixture' if arm=='F' else 'module','-j','8',*patterns])
        except SystemExit as exc:
            if exc.code: raise
        from scripts.project_unit import prefix
        with open(os.environ['GITHUB_OUTPUT'],'a') as f: print('unit='+prefix(job)+digest,file=f)
