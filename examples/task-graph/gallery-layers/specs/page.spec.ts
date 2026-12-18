import { describe, expect, it } from 'vitest';
import { pageText } from '../lib/page';

describe('线上退票页面', () => {
  it('取消场次', () => {
    expect(pageText('expired', false)).toBe('退票｜申请复核');
    expect(pageText('used', false)).toBe('退票｜已核销');
  });
});
