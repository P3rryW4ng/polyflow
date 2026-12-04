import unittest


class OrderDetailDeliveryTests(unittest.TestCase):
    def test_one_caller_receives_both_labels(self):
        from dispatch.labels import shipping_label
        from dispatch.packages import package_label

        def order_detail_labels(workdays, package_count):
            return shipping_label(workdays), package_label(package_count)

        self.assertEqual(order_detail_labels(0, 3), ("今天发货", "共 3 个包裹"))
