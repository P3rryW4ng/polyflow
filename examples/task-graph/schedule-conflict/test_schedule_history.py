import unittest

from dispatch import label


class ScheduleHistory(unittest.TestCase):
    def test_last_confirmed_day(self):
        self.assertEqual(label.render(84), '预售，84 天后发货')

    def test_first_unconfirmed_day(self):
        self.assertEqual(label.render(85), '发货时间待确认')
