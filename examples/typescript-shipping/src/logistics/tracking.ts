import { shippingLabel } from '../delivery/label';

export function logisticsStatus(shipment: { trackingId: string; deliveryDays: number }): string {
  return `物流 ${shipment.trackingId}｜${shippingLabel(shipment.deliveryDays)}`;
}
