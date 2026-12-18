import { describe, expect, it } from 'vitest';
import { serviceLabel } from '../lib/service';

describe('活动状态', () => {
  it('正常场次', () => {
    expect(serviceLabel('expired', true, true)).toBe('已过期');
  });
});
