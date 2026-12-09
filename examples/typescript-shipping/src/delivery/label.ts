import { z } from 'zod';

const deliveryDays = z.number().int();

export function shippingLabel(days: number): string {
  const remaining = deliveryDays.parse(days);
  if (remaining < 0) {
    return '已超出发货时间';
  }
  return `${remaining} 天后发货`;
}
