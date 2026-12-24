"""Read-only GitHub Actions collector. Run from checkout root using Python >=3.11."""
import os, argparse, concurrent.futures, gzip, hashlib, io, json, pathlib, re, subprocess, zipfile

repo = 'SylphxAI/.github'
frozen = '16c6cae50823dedd2de85364b4a3310322c58ff9'
run_id = 51560949682
first = bool(os.environ.get('CENSORED'))
if not first:
    frozen='d0a4505cc4eec143ff7c498f68926db2e2361be0'
    run_id=51675097508
base_dir=pathlib.Path('audit/censored' if first else 'audit/raw')
history = {'q20':159209277119, 'q21':159299297665, 'q22':159221541805}
rows = json.loads(pathlib.Path('audit/inputs.json').read_text())

def sha(data): return hashlib.sha256(data).hexdigest()

def api(path, pages=False):
    flags = ['--paginate','--slurp'] if pages else []
    return subprocess.check_output(['gh','api','--allow-escape-sequences',*flags,f'repos/{repo}/actions/{path}'])

def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data,bytes): path.write_bytes(data)
    else: path.write_text(json.dumps(data,sort_keys=True,indent=1)+'\n')

def check_zip(data, item):
    assert item['digest']=='sha256:'+sha(data), item['name']
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert len(z.namelist())==len(set(z.namelist())) and not z.testzip()
        for name in z.namelist():
            assert re.fullmatch(r'(?:[0-9]+\.jsonl|environment|needs\.json)',name), name

def diagnostics(job, target):
    if target.exists(): return
    data=api(f'jobs/{job["id"]}/logs')
    # Never publish whole Actions logs. Keep failure headers, source frames,
    # diagnostics & unittest totals only. SHA256 binds to the original log.
    lines=[]
    for line in data.decode(errors='replace').splitlines():
        s=re.sub(r'^\S+Z ','',line)
        if re.match(r'^(?:(?:ERROR|FAIL): |[\w.]+(?:Error|Exit|Exception|Expired):|FAILED \(|Ran \d+ tests|  File ".*?/tests/|Unit test discoveries disagree|Invalid unit receipt for |##\[error\]|\w+: \d+ of \d+ tests; plan )',s): lines.append(line)
    put(target,dict(job={k:job[k] for k in ('id','name','head_sha','run_id','conclusion','started_at','completed_at')},log_sha256=sha(data),extract=lines))

def fetch(root, run, attempt):
    base=f'runs/{run}'
    summary=json.loads(api(f'{base}/attempts/{attempt}'))
    assert summary['head_sha']==frozen and summary['event']=='workflow_dispatch'
    jobs=[j for p in json.loads(api(f'{base}/attempts/{attempt}/jobs?per_page=100',True)) for j in p['jobs']]
    artifacts=[a for p in json.loads(api(f'{base}/artifacts?per_page=100',True)) for a in p['artifacts']]
    assert len({j['id'] for j in jobs})==len(jobs)
    assert all(j['run_id']==run and j['head_sha']==frozen for j in jobs)
    assert all(a['workflow_run']['id']==run and a['workflow_run']['head_sha']==frozen for a in artifacts)
    assert len({a['name'] for a in artifacts})==len(artifacts)
    print(run,summary['status'],len(jobs),'jobs',len(artifacts),'archives',flush=True)
    put(root/'jobs.json.gz',gzip.compress(json.dumps(jobs,sort_keys=True).encode(),mtime=0))
    put(root/'archives.json',artifacts)
    put(root/'run.json',{k:summary[k] for k in ('id','head_sha','event','status','html_url','conclusion','created_at','run_started_at','updated_at','run_attempt')})
    def collect(item):
        assert re.fullmatch('q[0-9]{2}-[BCMF]-[a-z-]+',item['name'])
        file=root/'zip'/(item['name']+'.zip')
        data=file.read_bytes() if file.exists() else api(f'artifacts/{item["id"]}/zip')
        check_zip(data,item)
        if not file.exists(): put(file,data)
    def error(job):
        if job['conclusion'] not in (None,'skipped','success'):
            diagnostics(job,root/'diagnostics'/f'{job["id"]}.json')
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        list(ex.map(collect,artifacts)); list(ex.map(error,jobs))

if __name__=='__main__':
    cli=argparse.ArgumentParser(); cli.add_argument('--root',default=base_dir,type=pathlib.Path)
    args=cli.parse_args()
    for q,id in history.items():
        dest=pathlib.Path('audit/raw/historical')/(q+'.json')
        if not dest.exists():
            j=json.loads(api(f'jobs/{id}')); assert j['head_sha']==rows[int(q[1:])]['base']
            diagnostics(j,dest)
    fetch(args.root,run_id,1)
