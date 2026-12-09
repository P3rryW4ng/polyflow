import { shippingLabel } from '../delivery/label';

export function orderListRow(order: { id: string; deliveryDays: number }): string {
  return `订单 ${order.id}｜${shippingLabel(order.deliveryDays)}`;
}
