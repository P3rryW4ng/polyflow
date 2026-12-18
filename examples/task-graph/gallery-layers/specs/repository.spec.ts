import { describe, expect, it } from 'vitest';
import { lookupLabel } from '../lib/repository';

describe('渠道映射', () => {
  it('窗口票', () => {
    expect(lookupLabel(false, 'expired', true)).toBe('申请复核');
    expect(lookupLabel(false, 'active', false)).toBe('请到窗口');
  });
});
