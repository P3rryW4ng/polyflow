import unittest

from benchmark import cli_counts


class ClientUsageTest(unittest.TestCase):
    def test_missing_and_interrupted_turns_preserve_known_lower_bound(self):
        event = {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": 4}}
        for missing in ({"type": "turn.completed"}, {"type": "turn.failed"}, {"type": "turn.completed", "usage": {}}):
            with self.subTest(missing=missing):
                exact, coverage = cli_counts([event, missing])
                self.assertIsNone(exact)
                self.assertEqual(coverage, {"turns": 2, "reported_turns": 1, "known_tokens": 10})
        self.assertIsNone(cli_counts([{"type": "turn.started"}, event, {"type": "turn.started"}])[0])

    def test_complete_turns_count_cached_input_once(self):
        event = {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": 4}}
        exact, coverage = cli_counts([event, event])
        self.assertEqual(exact["total_tokens"], 20)
        self.assertEqual(exact["cached_input_tokens"], 8)
        self.assertEqual(coverage["reported_turns"], 2)
        event["usage"]["cached_input_tokens"] = -1
        self.assertIsNone(cli_counts([event])[0]["cached_input_tokens"])


if __name__ == "__main__":
    unittest.main()
