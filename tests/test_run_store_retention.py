"""Private retained publication: verify the body before accepting receipts."""
import os

from test_run_store import RunStoreFixture


class RetainedPublicationTest(RunStoreFixture):
    def test_bad_retained_readback_prevents_root_commit(self) -> None:
        src = self.dir / "data.bin"
        src.write_bytes(os.urandom(4096))
        self.fake.checksum_override = "0" * 64
        rc, log, out = self.run_store("put", "bad", src, RETENTION_DAYS="1", RUN_STORE_PART_BYTES="1024")
        self.assertNotEqual(rc, 0, log)
        self.assertIn("retained readback failed SHA256", log)
        self.assertNotIn("retained:run-store.v1.77.4242.bad", self.fake.store)
        self.assertNotIn("retained_until", out)

    def test_retained_parts_and_root_read_back_the_complete_lifetime(self) -> None:
        src = self.dir / "parts.bin"
        src.write_bytes(os.urandom(4096))
        rc, log, out = self.run_store("put", "retained", src, RETENTION_DAYS="30", RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertIn("SHA256 and bytes verified", log)
        root = "retained:run-store.v1.77.4242.retained"
        self.assertEqual(self.fake.retention[root][0], 30)
        self.assertEqual(int(out["retained_until"]), self.fake.retention[root][1])
        parts = [k for k in self.fake.retention if k.startswith(root + ".parts-")]
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertEqual(self.fake.retention[part][0], 31)
            self.assertGreaterEqual(self.fake.retention[part][1], self.fake.retention[root][1])
        dest = self.dir / "retained-out"
        rc, log, out = self.run_store("get", "retained", dest, RUN_STORE_PART_BYTES="1024")
        self.assertEqual(rc, 0, log)
        self.assertEqual((dest / src.name).read_bytes(), src.read_bytes())
