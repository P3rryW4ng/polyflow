export function refundLabel(
  channel: 'web' | 'desk',
  status: 'active' | 'used' | 'expired',
  cancelled: boolean,
): string {
  if (status === 'used') return '已核销';
  if (cancelled) return status === 'expired' ? '申请复核' : '原路退款';
  if (status === 'expired') return '已过期';
  return channel === 'web' ? '在线申请' : '请到窗口';
}
