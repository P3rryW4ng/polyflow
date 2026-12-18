"""Independent fixture checks. Executed only for eligibility inside the sandbox."""
import unittest
from unittest.mock import patch

from dispatch import detail, label, listing


def expected(n):
    weeks, extra = divmod(n, 7)
    if not n:
        return "今天发货"
    if weeks > 12 or (weeks == 12 and extra):
        return "发货时间待确认"
    return ("预售，" if weeks >= 4 else "") + f"{n} 天后发货"


class Oracle(unittest.TestCase):
    def test_public_text(self):
        for n in range(1024):
            self.assertEqual(label.render(n), expected(n), n)

    def test_callers(self):
        for page, prefix in ((listing, "列表｜"), (detail, "详情｜")):
            for n in range(1024):
                self.assertEqual(page.render(n), prefix + label.render(n), n)
            with patch.object(label, "render", lambda days: f"word({days})"):
                for n in range(1024):
                    self.assertEqual(page.render(n), prefix + f"word({n})", n)


def witness(api, key, n):
    module, prefix = {"label": (label, ""), "listing": (listing, "列表｜"),
                      "detail": (detail, "详情｜")}[api]

    def check(self):
        self.assertEqual(module.render(n), prefix + expected(n))
    setattr(Oracle, "test_" + key, check)
