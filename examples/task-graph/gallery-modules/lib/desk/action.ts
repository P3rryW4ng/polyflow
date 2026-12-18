import { refundLabel } from '../policy/refund';

export function deskAction(status: 'active' | 'used' | 'expired', cancelled: boolean): string {
  return '窗口｜' + refundLabel('desk', status, cancelled);
}
