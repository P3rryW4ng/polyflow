import unittest

from dispatch import label


class ScheduleHistory(unittest.TestCase):
    def test_shipping_promises(self):
        self.assertEqual(label.render(0), '今天发货')
        self.assertEqual(label.render(84), '预售，84 天后发货')
        self.assertEqual(label.render(85), '发货时间待确认')
        self.assertEqual(label.render(90), '发货时间待确认')
        self.assertEqual(label.render(91), '发货时间待确认')
