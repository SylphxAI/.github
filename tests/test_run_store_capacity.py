"""A storage refusal cannot be solved by replaying the same upload in a tight loop."""
import json

from test_run_store import RunStoreFixture


class CapacityTest(RunStoreFixture):
    def test_optional_flag_cannot_mask_failed_put(self) -> None:
        src = self.dir / "f.txt"
        src.write_text("x")
        self.fake.put_mode = "full"
        rc, log, _ = self.run_store("put", "f", src, REQUIRED="false")
        self.assertEqual(rc, 1, log)
        self.assertIn("::error::run-store put f: could not store the bundle (HTTP 507 ", log)
        self.assertIn("capacity=unknown", log)
        self.assertEqual(sum(1 for r in self.fake.requests if r[0] == "PUT"), 1)

    def test_only_known_gateway_errors_are_classified(self) -> None:
        src = self.dir / "artifact"
        src.write_text("test data")
        self.fake.put_mode = "full"
        for msg, expected in [
            ("The org's build cache is full.", "org_cap"),
            ("The build cache is full.", "backend_capacity"),
            ("The build cache is full. private-marker", "unknown"),
            ({"non-string": "private-marker"}, "unknown"),
            ("private-marker" * 800, "unknown"),
        ]:
            with self.subTest(expected=expected):
                self.fake.full_body = json.dumps({
                    "error": {"code": "RESOURCE_EXHAUSTED", "message": msg},
                    "detail": "private-marker",
                }).encode()
                before = len(self.fake.put_sizes)
                rc, log, _ = self.run_store("put", "artifact", src)
                self.assertEqual(rc, 1)
                self.assertEqual(len(self.fake.put_sizes) - before, 1)
                self.assertIn(f"capacity={expected}", log)
                self.assertNotIn("private-marker", log)
                self.assertNotIn("cache is full", log)

    def test_only_explicit_retry_hint_allows_bounded_replay(self) -> None:
        src = self.dir / "f"
        src.write_text("x")
        self.fake.put_mode = "full"
        for hint, count in [("0", 2), ("invalid", 1), ("900", 1)]:
            with self.subTest(hint=hint):
                before = len(self.fake.put_sizes)
                self.fake.failure_headers = {"Retry-After": hint}
                rc, log, _ = self.run_store("put", "f", src, RUN_STORE_REQUEST_ATTEMPTS="2")
                self.assertEqual(rc, 1)
                self.assertIn("HTTP 507", log)
                self.assertEqual(len(self.fake.put_sizes) - before, count)
