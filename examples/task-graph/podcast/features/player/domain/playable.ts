export type Network = 'online' | 'offline';
export type Download = 'empty' | 'saving' | 'complete';

export function canListen(network: Network, download: Download): boolean {
  return network === 'online';
}
