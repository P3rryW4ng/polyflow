import { describe, expect, it } from 'vitest';
import { deskAction } from '../../lib/desk/action';

describe('窗口办理入口', () => {
  it('显示退票操作', () => {
    expect(deskAction('active', true)).toBe('窗口｜原路退款');
    expect(deskAction('expired', false)).toBe('窗口｜已过期');
  });
});
