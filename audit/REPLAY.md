## Collection window repair (frozen prior to second dispatch)

51560949682, first attempt, ran every sample; 22/26 serial measurements censored by the audit host timeout, including 17/20 primary. See e.g. GitHub check 159713405360: “The job has exceeded the maximum execution time of 15m0s”. Instrumented Python execution is not uninstrumented wall time. Neither time-to-cancel nor only the survivors estimates speedup for complete tests. Retain all attempts. No production/gate change. Repeat the **whole** 104-arm block once, now allowing the independent observer 40 minutes in every isolated job for uncensored evidence. Use the complete repeat for paired metrics and independently report the first block, including all resources spent. This does not change any threshold, limit on peak resources, scheduler, assertion, workload, ordering, receipt check, tool, observer or input. Do not select among repetitions; any unresolved omissions fail closed. Report would-exceed-original-window separately, not as evidence of meeting production deadlines.

## Offline replay (no dispatch or external services)

Clone the TaskFlow T-4489 git bundle with `git clone -b evidence/t4489 T4489.bundle review; cd review`. The bundle includes both endpoints and all audit inputs. Place infra-ci T-4489 raw evidence zips #89–92 and #720–723 at repository root; the first set restores audit/censored, the second audit/raw. Python 3.11.2 syntax/runtime used for analysis. Run in a disposable clone:

```sh
python3 - <<'PY'
import json, hashlib, zipfile, pathlib
for run in (51560949682,51675097508):
    for r in json.load(open(f'audit/{run}.json')):
        f=pathlib.Path(r['name'])
        assert hashlib.sha256(f.read_bytes()).hexdigest()==r['sha256']
        with zipfile.ZipFile(f) as z: z.extractall('.')
PY
CENSORED=1 python3 audit/compare.py
python3 audit/compare.py
python3 audit/reconcile.py
python3 audit/probe.py
git diff --exit-code -- audit/initial audit/results
```

Compare regenerates samples.json (every arm, verdict, failure, skip, event fingerprints, environments, job IDs) and gaps.json (literal deltas) locally; these are not pushed. Raw event bags are rebuilt from per-process JSONL inside original GitHub archives. Optional independent rediscovery in a trusted clone: run `audit/oracle.py` with CPython 3.15.2, pytest 9.2.0 and PyYAML 6.0.5, then `audit/history.py` using that interpreter and verify `git diff --exit-code -- audit/oracle.json`. For exact dispatch definitions inspect `git show d0a4505:.github/workflows/isolated-unit.yml` and sibling project-control.yml. No merge or dispatch needed.
