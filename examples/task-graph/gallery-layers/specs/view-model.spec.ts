import { describe, expect, it } from 'vitest';
import { buttonText } from '../lib/view-model';

describe('线上退票按钮', () => {
  it('活动尚在举行', () => {
    expect(buttonText('active', true)).toBe('在线申请');
  });
});
