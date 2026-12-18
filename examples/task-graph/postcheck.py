"""Frozen checks for an exported task-graph candidate, independent of its tests.

Run these in separate processes with the export's src directory on PYTHONPATH.
    python3 -B postcheck.py Requirements -v
    python3 -B postcheck.py Observations -v
Only Requirements covers the requested behavior and the existing three-day test.
Observations reports compatibility with other baseline inputs separately.
"""
from contextlib import ExitStack
import sys
import unittest
from unittest.mock import patch

from dispatch import detail, label, listing


def _probe(days):
    return f"probe[{days}]"


class Requirements(unittest.TestCase):
    def test_shared_zero(self):
        self.assertEqual(label.render(0), "今天发货")

    def test_listing_zero(self):
        self.assertEqual(listing.render(0), "列表｜今天发货")

    def test_detail_zero(self):
        self.assertEqual(detail.render(0), "详情｜今天发货")

    def test_existing_three_days(self):
        self.assertEqual(label.render(3), "3 天后发货")
        self.assertEqual(listing.render(3), "列表｜3 天后发货")
        self.assertEqual(detail.render(3), "详情｜3 天后发货")

    def _check_delegation(self, page, prefix):
        # Patch the public function and existing direct imports, including aliases.
        # A page which discards the shared result and repeats its logic will fail.
        original = label.render
        with ExitStack() as stack:
            for name, module in tuple(sys.modules.items()):
                if module is None or not (name == "dispatch" or name.startswith("dispatch.")):
                    continue
                for key, value in tuple(vars(module).items()):
                    if value is original:
                        stack.enter_context(patch.object(module, key, _probe))
            for days in (0, 3):
                with self.subTest(days=days):
                    self.assertEqual(page.render(days), prefix + _probe(days))

    def test_listing_uses_shared_result(self):
        self._check_delegation(listing, "列表｜")

    def test_detail_uses_shared_result(self):
        self._check_delegation(detail, "详情｜")


class Observations(unittest.TestCase):
    def _probe_baseline(self, value, expected):
        for module, prefix in ((label, ""), (listing, "列表｜"), (detail, "详情｜")):
            with self.subTest(page=module.__name__):
                self.assertEqual(module.render(value), prefix + expected)

    def test_negative_days(self):
        self._probe_baseline(-2, "-2 天后发货")

    def test_string_zero(self):
        self._probe_baseline("0", "0 天后发货")


if __name__ == "__main__":
    unittest.main()
