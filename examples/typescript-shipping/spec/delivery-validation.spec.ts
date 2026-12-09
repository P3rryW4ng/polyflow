import { expect, test } from 'vitest';
import { ZodError } from 'zod';
import { logisticsStatus } from '../src/logistics/tracking';
import { orderDetailHeading } from '../src/orders/detail';
import { orderListRow } from '../src/orders/list';

test('list rejects fractional and non-numeric delivery days', () => {
  expect(() => orderListRow({ id: 'A7', deliveryDays: 0.5 })).toThrow(ZodError);
  expect(() => Reflect.apply(orderListRow, undefined, [{ id: 'A7', deliveryDays: '0' }]))
    .toThrow(ZodError);
});

test('detail rejects fractional and non-numeric delivery days', () => {
  expect(() => orderDetailHeading({ id: 'A7', deliveryDays: 0.5 })).toThrow(ZodError);
  expect(() => Reflect.apply(orderDetailHeading, undefined, [{ id: 'A7', deliveryDays: '0' }]))
    .toThrow(ZodError);
});

test('logistics rejects fractional and non-numeric delivery days', () => {
  expect(() => logisticsStatus({ trackingId: 'F9', deliveryDays: 0.5 })).toThrow(ZodError);
  expect(() => Reflect.apply(logisticsStatus, undefined, [{ trackingId: 'F9', deliveryDays: '0' }]))
    .toThrow(ZodError);
});
