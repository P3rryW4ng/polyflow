import unittest

from home import home_lines


class HomeTests(unittest.TestCase):
    def test_shows_both_nonzero_counts(self):
        self.assertEqual(home_lines(2, 3), ["收藏: 2", "消息: 3"])
