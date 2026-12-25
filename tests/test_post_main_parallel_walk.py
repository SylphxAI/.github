import threading
import unittest
from unittest.mock import patch

from tests.test_post_main_proof import Forge, REPO, proof


class ParallelWalkTest(unittest.TestCase):
    def test_wave_prefetch_runs_concurrently_and_returns_newest_verified(self):
        forge = Forge(count=25, verdicts={18: "success", 20: "success"})
        in_flight = 0
        peak = 0
        lock = threading.Lock()
        reached = threading.Event()

        def read(path):
            nonlocal in_flight, peak
            if "/check-runs?" in path:
                with lock:
                    in_flight += 1
                    peak = max(peak, in_flight)
                    if peak >= 4:
                        reached.set()
                try:
                    # Wait briefly until at least 4 check-run probes overlap.
                    reached.wait(timeout=1.0)
                    return forge(path)
                finally:
                    with lock:
                        in_flight -= 1
            return forge(path)

        with patch.object(proof, "local_ancestors", return_value=forge.commits[1:]), \
                patch.object(proof, "api", side_effect=read):
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml"), forge.commits[18])
        self.assertGreaterEqual(peak, 4)

    def test_error_after_verified_commit_in_same_wave_does_not_mask_match(self):
        forge = Forge(count=20, verdicts={5: "success"})

        def read(path):
            if forge.commits[10] in path:
                raise RuntimeError("HTTP 502")
            return forge(path)

        with patch.object(proof, "local_ancestors", return_value=forge.commits[1:]), \
                patch.object(proof, "api", side_effect=read):
            self.assertEqual(proof.last_verified(REPO, "main", "verify.yml"), forge.commits[5])

    def test_error_before_verified_commit_in_same_wave_fails_closed(self):
        forge = Forge(count=20, verdicts={12: "success"})

        def read(path):
            if forge.commits[7] in path:
                raise RuntimeError("HTTP 502")
            return forge(path)

        with patch.object(proof, "local_ancestors", return_value=forge.commits[1:]), \
                patch.object(proof, "api", side_effect=read), \
                self.assertRaisesRegex(RuntimeError, "HTTP 502"):
            proof.last_verified(REPO, "main", "verify.yml")


if __name__ == "__main__":
    unittest.main()
