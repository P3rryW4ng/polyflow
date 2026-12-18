"""Independent contract probes, never sent to generators or the two testers."""
from contextlib import ExitStack
import json
import sys
import unittest
from unittest.mock import patch

from dispatch import detail, label, listing


def observe(page, days):
    # Intercept the public function, including aliases imported before the test.
    original = label.render
    seen = []

    def substitute(days):
        seen.append(days)
        return f"sample({days})"

    actual = page.render(days)
    with ExitStack() as stack:
        for name, module in tuple(sys.modules.items()):
            if module is not None and (name == "dispatch" or name.startswith("dispatch.")):
                for key, value in tuple(vars(module).items()):
                    if value is original:
                        stack.enter_context(patch.object(module, key, substitute))
        alternative = page.render(days)
    return actual, alternative, seen


class Contract(unittest.TestCase):
    pass


def assertion(name, check):
    def test(self):
        self.assertTrue(check())
    setattr(Contract, "test_" + name, test)


def probe(days):
    word = "今天发货" if days == 0 else f"{days} 天后发货"
    actual = label.render(days)
    assertion(f"label_{days}_word", lambda: actual == word)
    result = {"label": actual}
    for api, module, prefix in (("listing", listing, "列表｜"), ("detail", detail, "详情｜")):
        direct, alternate, calls = observe(module, days)
        result[api] = [direct, alternate, calls]
        name = f"{api}_{days}_"
        assertion(name+"output", lambda v=direct,p=prefix: v == p+word)
        assertion(name+"prefix", lambda v=direct,p=prefix: isinstance(v,str) and v.startswith(p))
        assertion(name+"call", lambda c=calls: days in c)
        assertion(name+"propagate", lambda v=alternate,p=prefix: v == p+f"sample({days})")
    return result


print("OBSERVED="+json.dumps([probe(n) for n in (0,3,1)], ensure_ascii=True), file=sys.stderr)
