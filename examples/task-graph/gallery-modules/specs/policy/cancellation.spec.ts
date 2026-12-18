import { describe, expect, it } from 'vitest';
import { refundLabel } from '../../lib/policy/refund';

describe('取消场次', () => {
  it('已过期的线上票', () => {
    expect(refundLabel("web", "expired", true)).toBe("申请复核");
  });
});
