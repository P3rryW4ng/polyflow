import { canListen, type Download, type Network } from '../domain/playable';

export function episodeAction(network: Network, download: Download, started: boolean): string {
  if (!canListen(network, download)) return '联网后播放';
  return started ? '继续播放' : '开始播放';
}
