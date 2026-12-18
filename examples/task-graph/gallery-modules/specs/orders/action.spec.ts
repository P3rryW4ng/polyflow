import { describe, expect, it } from 'vitest';
import { orderAction } from '../../lib/orders/action';

describe('订单办理入口', () => {
  it('显示退票操作', () => {
    expect(orderAction('expired', true)).toBe('订单｜申请复核');
    expect(orderAction('active', true)).toBe('订单｜原路退款');
  });
});
