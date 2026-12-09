import { shippingLabel } from '../delivery/label';

export function orderDetailHeading(order: { id: string; deliveryDays: number }): string {
  return `订单详情 ${order.id}｜${shippingLabel(order.deliveryDays)}`;
}
