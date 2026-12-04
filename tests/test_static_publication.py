import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / "tools/static-publication/publish.py"
SPEC = importlib.util.spec_from_file_location("static_publication", MODULE)
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)


class Crash(BaseException):
    pass


class StaticPublication(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.root = self.directory / "served"
        self.root.mkdir()
        self.state = self.directory / "state"
        (self.root / "Version.json").write_bytes(b'old manifest\n')
        (self.root / "unrelated-session-state").write_bytes(b'keep exactly')
        self.previous = (self.root / "Version.json").read_bytes()

    def package(self, name="one", parent=None):
        package = self.directory / name
        (package / "files").mkdir(parents=True)
        data = b'exact verified artifact ' + name.encode()
        (package / "files" / "asset.bundle").write_bytes(data)
        source = {"repository": "example/game", "sha": "a" * 40, "runId": "1", "runAttempt": 1}
        files = [{"path": "asset.bundle", "bytes": len(data), "sha256": p.digest(data)}]
        subject = p.digest(p.canonical({"source": source, "files": files}))
        proof = {"kind": "actual-runtime-load", "verdict": "pass", "source": source, "subjectSha256": subject}
        raw_proof = p.canonical(proof)
        (package / "proof.json").write_bytes(raw_proof)
        pointer = ("new manifest " + name).encode()
        (package / "pointer.json").write_bytes(pointer)
        release = {"schemaVersion": 1, "source": source, "files": files, "subjectSha256": subject,
                   "proofs": {"actual-runtime-load": {"path": "proof.json", "sha256": p.digest(raw_proof)}},
                   "pointerFile": "pointer.json", "pointerSha256": p.digest(pointer),
                   "targetPointer": "Version.json", "releaseDirectory": "releases/" + name,
                   "parentPointerSha256": p.digest(parent if parent is not None else self.previous)}
        (package / "release.json").write_bytes(p.canonical(release))
        return package

    def run_publish(self, package, candidate=lambda _: None, serving=lambda _: None, checkpoint=lambda _: None):
        release = json.loads((package / "release.json").read_bytes())
        return p.publish(package, self.root, self.state, p.digest((package / "release.json").read_bytes()),
                         {"actual-runtime-load": release["proofs"]["actual-runtime-load"]["sha256"]},
                         candidate, serving, checkpoint,
                         verify_rollback=lambda r, previous: self.assertEqual((self.root / r["targetPointer"]).read_bytes(), previous))

    def test_acceptance_binds_exact_artifact_and_pointer_without_touching_other_state(self):
        package = self.package()
        calls = []
        result = self.run_publish(package, lambda r: calls.append(("candidate", (self.root / "Version.json").read_bytes())),
                                  lambda r: calls.append(("serving", (self.root / "Version.json").read_bytes())))
        self.assertEqual(result["state"], "ACCEPTED")
        self.assertEqual(calls, [("candidate", self.previous), ("serving", b"new manifest one")])
        self.assertEqual((self.root / "unrelated-session-state").read_bytes(), b"keep exactly")
        self.assertEqual((self.root / "releases/one/asset.bundle").read_bytes(), (package / "files/asset.bundle").read_bytes())

    def test_corrupt_artifact_cannot_change_pointer(self):
        package = self.package()
        (package / "files/asset.bundle").write_bytes(b'corrupt')
        with self.assertRaisesRegex(p.Refused, "Artifact bytes"):
            self.run_publish(package)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)
        self.assertFalse((self.root / "releases").exists())

    def test_serving_files_and_directories_are_readable_under_a_private_umask(self):
        package = self.package()
        original_umask = os.umask(0o077)
        try:
            self.run_publish(package)
        finally:
            os.umask(original_umask)
        for directory in [self.root / "releases", self.root / "releases/one"]:
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((self.root / "releases/one/asset.bundle").stat().st_mode), 0o644)
        for receipt in self.state.joinpath("receipts").glob("*"):
            self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o600)

    def test_pointer_permissions_survive_activation_and_rollback(self):
        target = self.root / "Version.json"
        target.chmod(0o640)
        def serving(_):
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
            raise RuntimeError("serving failure")
        with self.assertRaisesRegex(RuntimeError, "serving failure"):
            self.run_publish(self.package(), serving=serving)
        self.assertEqual(target.read_bytes(), self.previous)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

    def test_missing_or_refused_load_proof_cannot_change_pointer(self):
        for verdict in ("fail", "missing"):
            package = self.package(verdict)
            if verdict == "missing":
                (package / "proof.json").unlink()
            else:
                (package / "proof.json").write_bytes(b'failed proof')
            with self.assertRaises((p.Refused, FileNotFoundError)):
                self.run_publish(package)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)

    def test_failed_candidate_proof_leaves_pointer_unchanged(self):
        def failure(_):
            raise RuntimeError("candidate load refused")
        with self.assertRaisesRegex(RuntimeError, "refused"):
            self.run_publish(self.package(), candidate=failure)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)

    def test_failed_serving_proof_restores_exact_previous_manifest(self):
        def failure(_):
            raise RuntimeError("public bytes differ")
        package = self.package()
        with self.assertRaisesRegex(RuntimeError, "differ"):
            self.run_publish(package, serving=failure)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)
        with self.assertRaisesRegex(p.Refused, "terminal"):
            self.run_publish(package)

    def test_stale_candidate_refuses_without_overwriting_newer_publication(self):
        first, stale = self.package("first"), self.package("stale")
        self.run_publish(first)
        with self.assertRaisesRegex(p.Refused, "Stale publication"):
            self.run_publish(stale)
        self.assertEqual((self.root / "Version.json").read_bytes(), b"new manifest first")

    def test_overtaken_candidate_refuses_after_prepublication_check(self):
        first, second = self.package("first"), self.package("second")
        with self.assertRaisesRegex(p.Refused, "changed while"):
            self.run_publish(first, candidate=lambda _: self.run_publish(second))
        self.assertEqual((self.root / "Version.json").read_bytes(), b"new manifest second")

    def test_old_failed_verification_cannot_rollback_newer_publication(self):
        first = self.package("first")
        def overtaken(_):
            second = self.package("second", parent=b"new manifest first")
            self.run_publish(second)
            raise RuntimeError("old check failed")
        with self.assertRaisesRegex(RuntimeError, "old check failed"):
            self.run_publish(first, serving=overtaken)
        self.assertEqual((self.root / "Version.json").read_bytes(), b"new manifest second")

    def test_crash_after_pointer_switch_reconciles_same_operation(self):
        package = self.package()
        def crash(state):
            if state == "POINTER_REPLACED":
                raise Crash()
        with self.assertRaises(Crash):
            self.run_publish(package, checkpoint=crash)
        self.assertEqual((self.root / "Version.json").read_bytes(), b"new manifest one")
        result = self.run_publish(package)
        self.assertEqual(result["state"], "ACCEPTED")
        self.assertEqual(len(list((self.state / "receipts").glob("*"))), 1)

    def test_crash_before_pointer_switch_resumes_without_duplicate_release(self):
        package = self.package()
        def crash(state):
            if state == "SWITCHING":
                raise Crash()
        with self.assertRaises(Crash):
            self.run_publish(package, checkpoint=crash)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)
        self.assertEqual(self.run_publish(package)["state"], "ACCEPTED")

    def test_changed_immutable_release_is_never_overwritten(self):
        package = self.package()
        self.run_publish(package)
        (self.root / "releases/one/asset.bundle").write_bytes(b"changed")
        with self.assertRaisesRegex(p.Refused, "immutable release differs"):
            self.run_publish(package)
        self.assertEqual((self.root / "releases/one/asset.bundle").read_bytes(), b"changed")

    def test_path_traversal_and_symlink_are_rejected(self):
        for name in ("../outside", "/absolute", "./relative", "a//b", "a\\b"):
            with self.assertRaises(p.Refused):
                p.relative(name)
        package = self.package()
        file = package / "files/asset.bundle"
        file.unlink()
        file.symlink_to(self.root / "unrelated-session-state")
        with self.assertRaisesRegex(p.Refused, "Symlink"):
            self.run_publish(package)

    def test_crash_after_rollback_switch_reconciles_rollback_without_republishing(self):
        package = self.package()
        def failure(_):
            raise RuntimeError("serving refused")
        def crash(state):
            if state == "ROLLBACK_SWITCHED":
                raise Crash()
        with self.assertRaises(Crash):
            self.run_publish(package, serving=failure, checkpoint=crash)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)
        with self.assertRaisesRegex(p.Refused, "rollback reconciled"):
            self.run_publish(package)
        self.assertEqual((self.root / "Version.json").read_bytes(), self.previous)


class PointerOnly(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "served"
        self.root.mkdir()
        self.state = Path(temp.name) / "state"
        self.pointer = self.root / "manifest.json"
        self.pointer.write_bytes(b"before")
        self.change = {"targetPointer": "manifest.json", "parentPointerSha256": p.digest(b"before"),
                       "pointerSha256": p.digest(b"after"), "source": {"operation": "sample"}}
        self.key = p.digest(p.canonical(self.change))

    def publish(self, *, expected=None, pointer=b"after", serving=lambda _: None, local=lambda: None):
        return p.publish_pointer(self.root, self.state, self.change, expected or self.key, pointer,
                                 lambda _: None, serving, verify_local=local,
                                 verify_rollback=lambda _, previous: self.assertEqual(previous, self.pointer.read_bytes()))

    def test_pointer_only_success_creates_no_artifact_files_and_reconciles(self):
        accepted = self.publish()
        self.assertEqual(accepted["state"], "ACCEPTED")
        self.assertEqual(self.publish(), accepted)
        self.assertEqual(self.pointer.read_bytes(), b"after")
        self.assertEqual(list(self.root.iterdir()), [self.pointer])
        self.assertEqual((self.state / "previous" / self.key).read_bytes(), b"before")

    def test_bound_bytes_and_under_lock_precondition_refuse(self):
        for kwargs in ({"expected": "a" * 64}, {"pointer": b"wrong"}):
            with self.assertRaisesRegex(p.Refused, "sealed identity"):
                self.publish(**kwargs)
        def failed():
            raise ValueError("local precondition")
        with self.assertRaisesRegex(ValueError, "local precondition"):
            self.publish(local=failed)
        self.assertEqual(self.pointer.read_bytes(), b"before")

    def test_public_failure_rolls_back_only_unaccepted_change(self):
        def failed(_):
            raise ValueError("readback failed")
        with self.assertRaisesRegex(ValueError, "readback failed"):
            self.publish(serving=failed)
        self.assertEqual(self.pointer.read_bytes(), b"before")
        journal = self.state / "receipts" / (self.key + ".json")
        self.assertEqual(json.loads(journal.read_bytes())["state"], "ROLLED_BACK")

    def test_later_readback_failure_does_not_revert_accepted_change(self):
        self.publish()
        def failed(_):
            raise ValueError("readback failed")
        with self.assertRaisesRegex(ValueError, "readback failed"):
            self.publish(serving=failed)
        self.assertEqual(self.pointer.read_bytes(), b"after")


if __name__ == "__main__":
    unittest.main()


class StoragePublication(unittest.TestCase):
    class Bucket(p.Storage):
        def __init__(self):
            super().__init__('https://api.example.test', 'releases', 'test-fixture', prefix='assets')
            self.objects = {'assets/Version.json': self.record('assets/Version.json', b'parent', 1, 'public')}
            self.effects = {}
            self.reads = []
            self.next_version = 2
            self.drop_after_write = False

        def record(self, key, body, version, visibility):
            return body, {'bucketId': self.bucket, 'key': key, 'sha256': 'sha256:' + p.digest(body),
                          'size': str(len(body)), 'version': str(version), 'visibility': visibility}

        def _call(self, method, path, body=None, effect=None, missing=False):
            if method == 'GET':
                key = path.removeprefix('/v1/objects/releases/')
                self.reads.append(key)
                if key not in self.objects:
                    return None
                blob, record = self.objects[key]
                return {'body': p.base64.b64encode(blob).decode(), 'object': dict(record)}
            if effect in self.effects:
                previous, response = self.effects[effect]
                if previous != (method, path, body):
                    raise AssertionError('effect ID reused with another request')
                return response
            if method == 'PUT':
                key = path.removeprefix('/v1/objects/releases/')
                current = self.objects.get(key)
                actual = current[1]['version'] if current else '0'
                if actual != body['expected_version']:
                    raise p.Refused('CAS refused')
                record = self.record(key, p.base64.b64decode(body['body']), self.next_version,
                                     current[1]['visibility'] if current else 'private')
                self.next_version += 1
                self.objects[key] = record
            else:
                if path != '/v1/object-visibilities':
                    raise AssertionError(path)
                key = body['key']
                blob, meta = self.objects[key]
                if meta['version'] != body['expected_version']:
                    raise p.Refused('CAS refused')
                record = self.record(key, blob, meta['version'], body['visibility'])
                self.objects[key] = record
            response = {'object': dict(record[1])}
            self.effects[effect] = ((method, path, body), response)
            if self.drop_after_write and key.endswith('Version.json'):
                self.drop_after_write = False
                raise ConnectionError('response lost after CAS')
            return response

    def setUp(self):
        fixture = StaticPublication()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.state = fixture.state
        self.package = fixture.package(parent=b'parent')
        self.release = json.loads((self.package / 'release.json').read_bytes())
        self.bucket = self.Bucket()

    def publish(self, serving=lambda _: None):
        return p.publish(self.package, self.bucket, None, p.digest((self.package / 'release.json').read_bytes()),
                         {'actual-runtime-load': self.release['proofs']['actual-runtime-load']['sha256']},
                         lambda _: self.assertEqual(self.bucket.objects['assets/releases/one/asset.bundle'][1]['visibility'], 'public'),
                         serving, verify_rollback=lambda _, before: self.assertEqual(before, self.bucket.pointer('Version.json')[0]))

    def test_publishes_exact_assets_then_reconciles_lost_pointer_receipt(self):
        self.bucket.drop_after_write = True
        with self.assertRaises(ConnectionError):
            self.publish()
        installed = self.bucket.pointer('Version.json')
        self.assertEqual(installed[0], b'new manifest one')
        self.assertEqual(self.publish()['state'], 'ACCEPTED')
        self.assertEqual(self.bucket.pointer('Version.json'), installed)
        self.assertEqual(self.publish()['state'], 'ACCEPTED')
        self.assertEqual(self.bucket.pointer('Version.json'), installed)
        self.assertFalse(self.state.exists())
        journals = [entry for key, entry in self.bucket.objects.items() if key.startswith('assets/.publication/') and '/fence-v1.json' not in key]
        self.assertEqual(len(journals), 1)
        self.assertEqual(journals[0][1]['visibility'], 'private')
        self.assertEqual(json.loads(journals[0][0])['state'], 'ACCEPTED')

    def test_other_runner_acceptance_fences_failed_runner_rollback(self):
        def another_runner(_):
            self.assertEqual(self.publish()['state'], 'ACCEPTED')
            raise RuntimeError('first runner lost its readback')

        with self.assertRaises((RuntimeError, p.Refused)):
            self.publish(another_runner)
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'new manifest one')
        self.assertEqual(self.publish()['state'], 'ACCEPTED')
        self.assertFalse(self.state.exists())

    def test_rolls_back_only_the_version_this_attempt_installed(self):
        def fail(_):
            raise RuntimeError('serving readback failed')
        with self.assertRaisesRegex(RuntimeError, 'readback'):
            self.publish(fail)
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'parent')
        with self.assertRaisesRegex(p.Refused, 'terminal'):
            self.publish()

    def test_same_bytes_at_a_newer_version_cannot_be_rolled_back(self):
        def newer(_):
            body, version = self.bucket.pointer('Version.json')
            self.bucket.write_pointer('Version.json', body, version, 'newer')
            raise RuntimeError('serving readback failed')
        with self.assertRaisesRegex(RuntimeError, 'readback'):
            self.publish(newer)
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'new manifest one')
        with self.assertRaisesRegex(p.Refused, 'terminal'):
            self.publish()


    def pointer_change(self, target, before, after, *, siblings=None, phase='fixture'):
        change = {'targetPointer': target, 'parentPointerSha256': p.digest(before),
                  'pointerSha256': p.digest(after), 'source': {'phase': phase}}
        if siblings:
            change['protectedPointers'] = {name: p.digest(value) for name, value in siblings.items()}
        return change, p.digest(p.canonical(change))

    def run_change(self, change, key, after, *, before=lambda _: None, serving=lambda _: None):
        target = change['targetPointer']
        return p.publish_pointer(self.bucket, None, change, key, after, before, serving,
                                 verify_local=lambda: None,
                                 verify_rollback=lambda _, original: self.assertEqual(self.bucket.pointer(target)[0], original))

    def test_scope_fences_sibling_writes_through_both_proof_callbacks(self):
        self.bucket.objects['assets/sibling.json'] = self.bucket.record('assets/sibling.json', b'sibling', 2, 'public')
        primary, key = self.pointer_change('Version.json', b'parent', b'candidate', siblings={'sibling.json': b'sibling'})
        secondary, secondary_key = self.pointer_change('sibling.json', b'sibling', b'next')
        def competing_writer(_):
            with self.assertRaisesRegex(p.Refused, 'owns this scope'):
                self.run_change(secondary, secondary_key, b'next')
            self.assertEqual(self.bucket.pointer('sibling.json'), (b'sibling', '2'))

        self.assertEqual(self.run_change(primary, key, b'candidate', before=competing_writer, serving=competing_writer)['state'], 'ACCEPTED')
        self.assertEqual(self.run_change(secondary, secondary_key, b'next')['state'], 'ACCEPTED')
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'candidate')

    def test_same_sibling_bytes_at_new_version_rolls_target_back(self):
        path = 'assets/sibling.json'
        self.bucket.objects[path] = self.bucket.record(path, b'sibling', 99, 'public')
        primary, key = self.pointer_change('Version.json', b'parent', b'candidate', siblings={'sibling.json': b'sibling'})
        def changed(_):
            self.bucket.write_pointer('sibling.json', b'sibling', '99', 'outside-writer')
        with self.assertRaisesRegex(p.Refused, 'Protected pointer version changed'):
            self.run_change(primary, key, b'candidate', serving=changed)
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'parent')
        self.assertEqual(self.bucket.pointer('sibling.json')[0], b'sibling')

    def test_two_phase_resume_reads_private_receipt_and_does_not_expose_parent_bytes(self):
        change, key = self.pointer_change('Version.json', b'parent', b'rehearsal', phase='rehearsal')
        self.bucket.drop_after_write = True
        with self.assertRaises(ConnectionError):
            self.run_change(change, key, b'rehearsal')
        query = {'parent_sha256': p.digest(b'parent'), 'pointer_sha256': p.digest(b'rehearsal')}
        with self.assertRaisesRegex(p.Refused, 'Missing exact'):
            p.read_publication_journal(self.bucket, 'Version.json', key, **query)
        partial, original = p.read_publication_journal(self.bucket, 'Version.json', key, require_accepted=False, **query)
        self.assertEqual((partial['state'], original), ('SWITCHING', b'parent'))
        self.assertNotIn('parentBytes', self.run_change(change, key, b'rehearsal'))
        accepted, original = p.read_publication_journal(self.bucket, 'Version.json', key, **query)
        self.assertEqual((accepted['state'], original), ('ACCEPTED', b'parent'))
        later, later_key = self.pointer_change('Version.json', b'rehearsal', b'final', phase='final')
        later['parentVersion'] = accepted['installedVersion']
        later_key = p.digest(p.canonical(later))
        self.assertEqual(self.run_change(later, later_key, b'final')['state'], 'ACCEPTED')
        with self.assertRaisesRegex(p.Refused, 'another parent'):
            p.read_publication_journal(self.bucket, 'Version.json', key, parent_sha256=p.digest(b'wrong'),
                                       pointer_sha256=p.digest(b'rehearsal'))
        self.assertFalse(self.state.exists())


    def test_two_phase_successor_refuses_same_parent_bytes_at_another_version(self):
        first, key = self.pointer_change('Version.json', b'parent', b'rehearsal', phase='rehearsal')
        prior = self.run_change(first, key, b'rehearsal')
        self.bucket.write_pointer('Version.json', b'rehearsal', prior['installedVersion'], 'unrelated-write')
        later, _ = self.pointer_change('Version.json', b'rehearsal', b'final', phase='final')
        later['parentVersion'] = prior['installedVersion']
        later_key = p.digest(p.canonical(later))
        with self.assertRaisesRegex(p.Refused, 'sealed parent version'):
            self.run_change(later, later_key, b'final')
        self.assertEqual(self.bucket.pointer('Version.json')[0], b'rehearsal')
