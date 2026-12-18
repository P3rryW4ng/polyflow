import { lookupLabel } from './repository';

export function serviceLabel(status: 'active' | 'used' | 'expired', online: boolean, running: boolean): string {
  return lookupLabel(online, status, !running);
}
