import unittest

from dispatch.labels import shipping_label


class ShippingLabelTests(unittest.TestCase):
    def test_expired(self):
        self.assertEqual(shipping_label(-1), "已过期")

    def test_future(self):
        self.assertEqual(shipping_label(3), "3 天后")

    def test_legacy_boolean_labels(self):
        self.assertEqual(shipping_label(False), "False 天后")
        self.assertEqual(shipping_label(True), "True 天后")

    def test_legacy_float_labels(self):
        self.assertEqual(shipping_label(0.0), "0.0 天后")
        self.assertEqual(shipping_label(1.0), "1.0 天后")
