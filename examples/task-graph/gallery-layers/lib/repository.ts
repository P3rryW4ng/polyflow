import { refundLabel } from './refund';

export function lookupLabel(online: boolean, status: 'active' | 'used' | 'expired', cancelled: boolean): string {
  return refundLabel(online ? 'web' : 'desk', status, cancelled);
}
