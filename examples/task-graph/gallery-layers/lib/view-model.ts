import { serviceLabel } from './service';

export function buttonText(status: 'active' | 'used' | 'expired', running: boolean): string {
  return serviceLabel(status, true, running);
}
