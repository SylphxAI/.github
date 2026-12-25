import base64, json, yaml, pathlib, copy
from freeze import B,F,git
W='.github/workflows/project-control.yml'
jobs=yaml.safe_load(git('show',F+':'+W))['jobs']
rows=json.load(open('audit/inputs.json'))
items=[dict(q=r['id'],sha=r['sha'],arm=a) for r in rows for a in r['order']]
perm={'contents':'read'}
main=dict(name='T6113 isolated unit audit',permissions=perm,jobs={})
main['on']={'workflow_dispatch':{}}
main['concurrency']='t6113-evidence'
main['jobs']['sample']={'name':'${{ matrix.q }}-${{ matrix.arm }}','strategy':{'fail-fast':False,'max-parallel':1,'matrix':{'include':items}},'uses':'./.github/workflows/isolated-unit.yml','with':{k:'${{ matrix.'+k+' }}' for k in items[0]}}
sub={'name':'Isolated unit sample','on':{'workflow_call':{'inputs':{k:{'type':'string','required':True} for k in items[0]}}},'permissions':perm,'env':{'ARM':'${{ inputs.arm }}','Q':'${{ inputs.q }}','TARGET':'${{ inputs.sha }}'},'jobs':{}}
workers=['stack','project-control','tests','ci-range-consumer']
for j in workers+['ci-ok']:
    src=jobs[j]; s=src['steps']; ck=s[0];ck['with']['ref']='${{ inputs.sha }}'
    steps=[ck]; job={'runs-on':'ubuntu-latest','timeout-minutes':40,'steps':steps}
    sub['jobs'][j]=job
    if j=='ci-ok':
        job.update(needs=workers); job['if']="always() && !cancelled() && inputs.arm != 'B'"
        steps.append(dict(name='Save receipt inputs',env=copy.deepcopy(s[2]["env"]),run='mkdir -p "$RUNNER_TEMP/raw"; printf "%s" "$NEEDS" > "$RUNNER_TEMP/raw/needs.json"; git rev-parse HEAD'))
        steps.append(s[1])
        steps.append({'name':'Stock aggregator package','if':"inputs.arm != 'C'",'run':'python3 -m pip install --quiet --no-compile --disable-pip-version-check --target "$RUNNER_TEMP/discovery" unittest-parallel==1.9.0; echo '+base64.b64encode(pathlib.Path("audit/observe.py").read_bytes()).decode()+' | base64 -d > "$RUNNER_TEMP/observe.py"'})
        steps.append(dict(s[2],**{'if':"inputs.arm == 'C'"}))
        steps.append(dict(name='Verify stock',env=copy.deepcopy(s[2]["env"]),run='RAW="$RUNNER_TEMP/raw" PYTHONPATH="$RUNNER_TEMP/discovery" python3 "$RUNNER_TEMP/observe.py"',**{'if':"inputs.arm != 'C'"}))
    else:
        job['outputs']=src['outputs']
        if j!='tests':job['if']="inputs.arm != 'B'"
        for step in s[1:]:
            name=step.get('name','')
            if name in ['Set up Python for unit tests','Set up Python','Install test dependencies','Set up Rust for native consumer fixtures','Set up native report consumer','Set up Node for the Vitest consumer','Install native Vitest reporter'] or j=='project-control' and name=='Set up Node.js': steps.append(step)
            if name=="Install test dependencies" and j=="tests":
                step["if"]="inputs.arm != 'B'"
                b=next(x for x in yaml.safe_load(git("show",B+":"+W))["jobs"][j]["steps"] if x.get("name")==name)
                b["if"]="inputs.arm == 'B'";steps.append(b)
            if name=='Unit tests':break
        assert name=='Unit tests'
        steps.append({'name':'Stock package','if':"inputs.arm == 'M' || inputs.arm == 'F'",'run':'python -m pip install --quiet unittest-parallel==1.9.0'})
        steps.append(dict(name='Identify inputs',run='''mkdir "$RUNNER_TEMP/raw"
git show "$GITHUB_SHA:audit/observe.py" > "$RUNNER_TEMP/observe.py"
{
  git rev-parse HEAD HEAD^{tree}
  sha256sum "$RUNNER_TEMP/observe.py" scripts/project_unit.py "$(which python)"
  python -V
  python -m pip freeze
  nproc
  grep -m1 'model name' /proc/cpuinfo
  cat /sys/fs/cgroup/cpu.max || true
  git ls-files -s tests | sha256sum
} > "$RUNNER_TEMP/raw/environment"'''))
        if j=='tests':steps[-1]['run']+='''
{
  rustc -Vv; node -v
  sha256sum "$(rustup which rustc)" "$(which node)" "${{ steps.ci-test.outputs.script }}" "$RUNNER_TEMP/ci-test-runners/node_modules/.bin/vitest" "$RUNNER_TEMP/ci-test-runners/package-lock.json"
  python -c 'import pytest, yaml; print(pytest.__version__,yaml.__version__)'
} >> "$RUNNER_TEMP/raw/environment"'''
        step['run']='''export RAW="$RUNNER_TEMP/raw"
python "$RUNNER_TEMP/observe.py"'''
        steps.append(step)
    steps.append({'name':'Preserve observation','if':'always()','uses':'actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9','with':{'name':'${{ inputs.q }}-${{ inputs.arm }}-${{ github.job }}','path':'${{ runner.temp }}/raw','if-no-files-found':'error','retention-days':3}})
for file,data in [(W,main),('.github/workflows/isolated-unit.yml',sub)]:
    pathlib.Path(file).write_text(yaml.safe_dump(data,sort_keys=False,width=180))
