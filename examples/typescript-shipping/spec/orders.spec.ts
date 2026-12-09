import { expect, test } from 'vitest';
import { orderDetailHeading } from '../src/orders/detail';
import { orderListRow } from '../src/orders/list';

test('list preserves the scheduled delivery wording', () => {
  expect(orderListRow({ id: 'A7', deliveryDays: 3 })).toBe('订单 A7｜3 天后发货');
});

test('detail preserves the overdue wording', () => {
  expect(orderDetailHeading({ id: 'A7', deliveryDays: -1 })).toBe('订单详情 A7｜已超出发货时间');
});
