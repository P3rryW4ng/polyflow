import unittest

from dispatch import label


class DispatchPolicy(unittest.TestCase):
    def test_in_stock(self):
        self.assertEqual(label.render(0), "今天发货")

    def test_regular_order(self):
        self.assertEqual(label.render(3), "3 天后发货")

    def test_presale(self):
        self.assertEqual(label.render(35), "预售，35 天后发货")

    def test_unconfirmed_schedule(self):
        self.assertEqual(label.render(100), "发货时间待确认")
