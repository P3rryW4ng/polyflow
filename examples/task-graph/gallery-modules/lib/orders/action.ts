import { refundLabel } from '../policy/refund';

export function orderAction(status: 'active' | 'used' | 'expired', cancelled: boolean): string {
  return '订单｜' + refundLabel('web', status, cancelled);
}
