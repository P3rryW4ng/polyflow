import { buttonText } from './view-model';

export function pageText(status: 'active' | 'used' | 'expired', running: boolean): string {
  return '退票｜' + buttonText(status, running);
}
