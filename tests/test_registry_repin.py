import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.github/actions/keel-repin'))
import registry
import land


class RegistryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / 'artifacts/craton-core/0.22.0/craton-core-0.22.0.crate'
        self.archive.parent.mkdir(parents=True)
        self.archive.write_bytes(b'crate')
        row = dict(name='craton-core', vers='0.22.0', deps=[], yanked=False,
                   cksum=hashlib.sha256(b'crate').hexdigest())
        self.row = self.root / 'cr/at/craton-core'
        self.row.parent.mkdir(parents=True)
        self.row.write_text(json.dumps(row))
        proof = dict(schema=1, version='0.22.0', source_repository='SylphxAI/craton', source_sha='1'*40,
                     registry='https://github.com/SylphxAI/cargo-index.git', tag='cargo-v0.22.0',
                     entries={'craton-core': row})
        (self.root / 'provenance').mkdir()
        (self.root / 'provenance/0.22.0.json').write_text(json.dumps(proof))
        self.proof = registry.train(self.root, 'craton')

    def test_digest_and_duplicate(self):
        self.archive.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, 'archive mismatch'):
            registry.train(self.root, 'craton')
        self.row.write_text(self.row.read_text() + chr(10) + self.row.read_text())
        with self.assertRaisesRegex(ValueError, 'invalid index row'):
            registry.train(self.root, 'craton')

    def test_exact_private_alias(self):
        text = 'alias = { package = "craton-core", version = "=0.21.0", registry = "sylphx-private" }'
        changed = registry.manifest(text, 'craton-', self.proof)
        self.assertEqual(changed, text.replace('0.21', '0.22'))
        self.assertEqual(registry.manifest(changed, 'craton-', self.proof), changed)
        for bad in (text.replace('=0.', '0.'), text.replace('0.21', '0.23'), text.replace('sylphx-private', 'other')):
            with self.assertRaises(ValueError):
                registry.manifest(bad, 'craton-', self.proof)

    def test_lock(self):
        lock = self.root / 'Cargo.lock'
        row = self.proof['entries']['craton-core']
        text = f'''[[package]]
name = "craton-core"
version = "0.22.0"
source = "{registry.INDEX}"
checksum = "{row['cksum']}"
'''
        lock.write_text(text)
        registry.check_lock(lock, 'craton-', self.proof)
        for bad in (text*2, text.replace('0.22', '0.21'), text.replace(registry.INDEX, 'wrong')):
            lock.write_text(bad)
            with self.assertRaises(ValueError):
                registry.check_lock(lock, 'craton-', self.proof)

    def test_full_ci_only(self):
        run = dict(id=19, head_sha='a', head_branch='candidate', head_repository={'full_name': 'a/b'},
                   event='workflow_dispatch', path='.github/workflows/verify.yml', run_attempt=1,
                   status='completed', conclusion='success')
        args = ('a/b', 'verify.yml', 'candidate', 'a', 19)
        self.assertTrue(land.validate(run, *args))
        for key in ('id', 'head_sha', 'head_branch', 'event', 'path', 'run_attempt', 'conclusion'):
            with self.assertRaises(ValueError):
                land.validate({**run, key: 'other'}, *args)
        job = dict(name='verified', conclusion='success', head_sha='a', labels=['sylphx-linux-control'])
        land.aggregate([job], 'verified', 'a')
        for bad in ([], [job, job], [dict(job, labels=['hosted'])], [dict(job, conclusion='skipped')],
                    [job, dict(job, name='test', conclusion='failure')]):
            with self.assertRaises(ValueError):
                land.aggregate(bad, 'verified', 'a')

    def test_dispatch_bound_to_receipt_and_all_pages(self):
        job = dict(name='build', conclusion='success', head_sha='a', labels=['sylphx-linux-standard'])
        pages = [dict(total_count=101, jobs=[job]*100), dict(total_count=101, jobs=[dict(job,name='verified')])]
        run = dict(id=19, head_sha='a', head_branch='candidate', head_repository={'full_name': 'a/b'},
                   event='workflow_dispatch', path='.github/workflows/verify.yml', run_attempt=1,
                   status='completed', conclusion='success')
        with patch.object(land, 'api', side_effect=[{'workflow_run_id':19}, run, *pages, run]) as api:
            land.verify('a/b', 'candidate', 'a', 'verify.yml', 'verified')
            self.assertEqual(api.call_count, 5)

    def test_no_main_write_on_drift(self):
        import os
        env = dict(GITHUB_REPOSITORY='a/b', GITHUB_SHA='base', GITHUB_REF='refs/heads/main')
        with patch.dict(os.environ, env), patch.object(land, 'git', side_effect=[
                'base', 'Cargo.toml', '', '', 'diff', '', 'sha', 'base']), \
                patch.object(land.Path, 'is_file', return_value=True), \
                patch.object(land, 'api', side_effect=[{'object': {'sha':'base'}}, {'object': {'sha':'other'}}]), \
                patch.object(land, 'push') as push, patch.object(land, 'verify') as verify:
            with self.assertRaisesRegex(ValueError, 'advanced during CI'):
                land.land(['verify.yml:verified'], False)
            push.assert_called_once_with('a/b', 'sha', 'refs/heads/sylphx-repin/sha')
            verify.assert_called_once()
