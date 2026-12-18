"""Ensure ADR numbers in docs/adr/ are unique."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
ADR_DIR = ROOT / "docs" / "adr"
PREFIX_RE = re.compile(r"^(\d{4})-.*\.md$")


class AdrNumberingTest(unittest.TestCase):
    def test_adr_numbers_are_unique(self) -> None:
        by_num: dict[str, list[str]] = defaultdict(list)
        for path in sorted(ADR_DIR.glob("*.md")):
            m = PREFIX_RE.match(path.name)
            if m:
                by_num[m.group(1)].append(path.name)
        duplicates = {num: names for num, names in by_num.items() if len(names) > 1}
        self.assertEqual(duplicates, {}, f"Duplicate ADR numbers: {duplicates}")


if __name__ == "__main__":
    unittest.main()
