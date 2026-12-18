import { describe, expect, it } from 'vitest';
import { episodeAction } from './action';

describe('episode controls', () => {
  it('offline label', () => {
    expect(episodeAction('offline', 'empty', false)).toBe('联网后播放');
    expect(episodeAction('offline', 'complete', true)).toBe('联网后播放');
    expect(episodeAction('offline', 'saving', true)).toBe('联网后播放');
    expect(episodeAction('offline', 'complete', false)).toBe('联网后播放');
  });

  it('online label', () => {
    expect(episodeAction('online', 'empty', false)).toBe('开始播放');
    expect(episodeAction('online', 'saving', true)).toBe('继续播放');
  });
});
