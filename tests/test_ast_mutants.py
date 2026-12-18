import unittest

from ast_mutants import generate


class MutationTests(unittest.TestCase):
    def test_nested_changes_and_signatures(self):
        prefix = "flag = 4\ndef outer(x=5):\n    @wrap(1)\n    async def inner(y=2):\n"
        suffix = "    return x + 2\n\ndef sibling(): return 6\n"
        source = {"nested.py": prefix + "        return y - 3\n" + suffix}
        for line in (3, 4, 5):
            mutants = generate(source, {"nested.py": {line}})
            self.assertTrue(mutants)
            for mutant in mutants:
                self.assertTrue(mutant["content"].startswith(prefix))
                self.assertTrue(mutant["content"].endswith(suffix))
        self.assertEqual(generate(source, {"nested.py": {1}}), [])

    def test_stable_diverse_and_bounded(self):
        text = "def first(x): return x + 1\ndef second(x): return x >= 4\n"
        source = {"b.py": text, "a.py": text, "unchanged.py": text}
        changed = {"a.py": {1, 2}, "b.py": {2, 1}}
        mutants = generate(source, changed)
        self.assertEqual(len(mutants), 8)
        self.assertEqual(generate(dict(reversed(list(source.items()))), changed), mutants)
        self.assertEqual(generate(source, changed, 3), mutants[:3])
        self.assertEqual({m["path"] for m in mutants[:2]}, set(changed))
        self.assertEqual(len({m["operator"] for m in mutants[:3]}), 3)
        self.assertEqual(len({(m["path"], m["content"]) for m in mutants}), 8)
        for mutant in mutants:
            self.assertEqual(set(mutant), {"path", "content", "operator", "reason"})
            self.assertTrue(all(isinstance(v, str) and v for v in mutant.values()))
            original, altered = text.splitlines(), mutant["content"].splitlines()
            self.assertEqual(sum(x != y for x, y in zip(original, altered)), 1)
            compile(mutant["content"], mutant["path"], "exec")

    def test_unicode_and_single_comparison(self):
        text = "def 区间(值): return 0 < 值 <= 4  # 单位\r\n"
        result = generate({"a.py": text}, {"a.py": {1}})
        comparisons = [m["content"] for m in result if m["operator"] == "comparison"]
        self.assertEqual(len(comparisons), 2)
        self.assertTrue(all(code.endswith("  # 单位\r\n") for code in comparisons))
        outcomes = []
        for code in comparisons:
            scope = {}
            exec(code, scope)
            outcomes.append(tuple(scope["区间"](i) for i in (0, 4)))
        self.assertCountEqual(outcomes, [(True, True), (False, False)])

    def test_simple_function_is_represented_under_small_limit(self):
        source = {
            "a.py": "def echo(value): return value",
            "b.py": "def check(a, b, c): return a and b and c",
        }
        results = generate(source, {"a.py": {1}, "b.py": {1}}, 2)
        self.assertEqual({m["path"] for m in results}, set(source))
        by_path = {m["path"]: m["content"] for m in results}
        self.assertEqual(by_path["a.py"], "def echo(value): return None")
        self.assertEqual(by_path["b.py"].count(" or "), 1)
        self.assertEqual(by_path["b.py"].count(" and "), 1)

    def test_empty_inputs_and_parse_errors(self):
        source = {"a.py": "def f(): return True", "broken.py": "def !"}
        self.assertEqual(generate(source, {"broken.py": {1}, "absent.py": {1}}), [])
        self.assertEqual(generate(source, {"a.py": set()}), [])
        self.assertEqual(generate(source, {"a.py": {1}}, 0), [])
        self.assertEqual(generate(source, {"a.py": {1}})[0]["content"], "def f(): return False")


if __name__ == "__main__":
    unittest.main()
