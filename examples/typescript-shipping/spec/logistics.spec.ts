import { expect, test } from 'vitest';
import { logisticsStatus } from '../src/logistics/tracking';

test('logistics preserves the scheduled delivery wording', () => {
  expect(logisticsStatus({ trackingId: 'F9', deliveryDays: 3 })).toBe('物流 F9｜3 天后发货');
});

test('logistics preserves the overdue wording', () => {
  expect(logisticsStatus({ trackingId: 'F9', deliveryDays: -1 })).toBe('物流 F9｜已超出发货时间');
});
