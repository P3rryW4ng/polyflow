import { describe, expect, it } from 'vitest';
import { refundLabel } from '../../lib/policy/refund';

describe('展馆票退票入口', () => {
  it('活动取消', () => {
    expect(refundLabel('desk', 'active', true)).toBe("原路退款");
    expect(refundLabel('web', 'used', true)).toBe('已核销');
    expect(refundLabel('web', 'expired', true)).toBe("申请复核");
    expect(refundLabel('web', 'active', true)).toBe("原路退款");
  });

  it('活动正常举行', () => {
    expect(refundLabel('desk', 'active', false)).toBe('请到窗口');
    expect(refundLabel('web', 'active', false)).toBe('在线申请');
    expect(refundLabel('desk', 'expired', false)).toBe('已过期');
  });
});
