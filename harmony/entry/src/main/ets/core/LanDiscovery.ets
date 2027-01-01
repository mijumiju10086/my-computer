import { socket } from '@kit.NetworkKit';
import { util } from '@kit.ArkTS';
import { cryptoFramework } from '@kit.CryptoArchitectureKit';
import { hmacSha256Hex } from './CryptoUtil';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkUDP';
export const DISCOVERY_PORT: number = 19811;
export const PC_DISCOVERY_PORT: number = 19812;
export const DISCOVERY_PROTO_VERSION: number = 2;
export const DISCOVERY_AUTH_ALGO: string = 'hmac-sha256';
const DISCOVERY_MAX_SKEW_S: number = 300;
const DEFAULT_DISCOVERY_KEY: string = 'pivotlink-discovery-v2';

export interface DiscoveredPc {
  pcName: string;
  host: string;
  port: number;
  version: string;
  seenAt: number;
  proto?: number;
  verified?: boolean;
}

function constantTimeEq(a: string, b: string): boolean {
  if (a.length !== b.length) {
    return false;
  }
  let diff: number = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

let fallbackNonceCounter: number = 0;

function randomNonceHex(): string {
  try {
    const rand: cryptoFramework.Random = cryptoFramework.createRandom();
    const blob: cryptoFramework.DataBlob = rand.generateRandomSync(8);
    let hex: string = '';
    for (let i = 0; i < blob.data.length; i++) {
      hex += blob.data[i].toString(16).padStart(2, '0');
    }
    if (hex.length === 16) {
      return hex;
    }
  } catch (err) {
    hilog.warn(DOMAIN, TAG, 'CSPRNG nonce fallback: %{public}s', String(err));
  }
  fallbackNonceCounter += 1;
  return hmacSha256Hex(DEFAULT_DISCOVERY_KEY, `${Date.now()}:${fallbackNonceCounter}`).slice(0, 16);
}

/**
 * Zero-config LAN discovery responder (UDP 19811) + PC beacon listener (UDP 19812).
 * Supports proto=2 HMAC-SHA256 verification/signing while remaining v1 backward-compatible.
 */
export class LanDiscovery {
  private udp: socket.UDPSocket | null = null;
  private pcUdp: socket.UDPSocket | null = null;
  private deviceName: string = 'HarmonyOS Phone';
  private httpPort: number = 19810;
  private geekMode: boolean = false;
  private discoveryKey: string = DEFAULT_DISCOVERY_KEY;
  private onPcDiscovered: ((pc: DiscoveredPc) => void) | null = null;

  public setDiscoveryKey(key: string): void {
    const trimmed: string = key.trim();
    this.discoveryKey = trimmed.length > 0 ? trimmed : DEFAULT_DISCOVERY_KEY;
  }

  public setOnPcDiscovered(cb: ((pc: DiscoveredPc) => void) | null): void {
    this.onPcDiscovered = cb;
  }

  public configure(deviceName: string, httpPort: number, geekMode: boolean): void {
    this.deviceName = deviceName;
    this.httpPort = httpPort;
    this.geekMode = geekMode;
  }

  public async start(): Promise<boolean> {
    if (this.udp !== null) {
      return true;
    }
    try {
      const sock: socket.UDPSocket = socket.constructUDPSocketInstance();
      await sock.bind({ address: '0.0.0.0', port: DISCOVERY_PORT, family: 1 });
      sock.on('message', (value: socket.SocketMessageInfo) => {
        this.handlePacket(value);
      });
      sock.on('error', (err: Error) => {
        hilog.warn(DOMAIN, TAG, 'UDP discovery socket error: %{public}s', String(err));
        if (this.udp === sock) {
          try {
            sock.close().catch(() => {});
          } catch (_ce) {
          }
          this.udp = null;
        }
      });
      this.udp = sock;
      hilog.info(DOMAIN, TAG, 'UDP discovery listening on %{public}d', DISCOVERY_PORT);
      this.startPcListener();
      return true;
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'UDP discovery start failed: %{public}s', String(err));
      return false;
    }
  }

  private async startPcListener(): Promise<void> {
    if (this.pcUdp !== null) {
      return;
    }
    try {
      const sock: socket.UDPSocket = socket.constructUDPSocketInstance();
      await sock.bind({ address: '0.0.0.0', port: PC_DISCOVERY_PORT, family: 1 });
      try {
        await sock.setExtraOptions({ broadcast: true });
      } catch (_be) {
      }
      sock.on('message', (value: socket.SocketMessageInfo) => {
        this.handlePcBeacon(value);
      });
      sock.on('error', (err: Error) => {
        hilog.warn(DOMAIN, TAG, 'PC discovery socket error: %{public}s', String(err));
        if (this.pcUdp === sock) {
          try {
            sock.close().catch(() => {});
          } catch (_ce) {
          }
          this.pcUdp = null;
        }
      });
      this.pcUdp = sock;
      this.probePcs();
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'PC discovery listener start failed: %{public}s', String(err));
    }
  }

  public probePcs(): void {
    if (this.pcUdp === null) {
      this.startPcListener();
      return;
    }
    this.pcUdp.send({
      data: `MYCOMPUTER_DISCOVER_V2 ${randomNonceHex()}`,
      address: {
        address: '255.255.255.255',
        port: PC_DISCOVERY_PORT,
        family: 1
      }
    }).catch((err: Error) => {
      hilog.warn(DOMAIN, TAG, 'PC probe send failed: %{public}s', err.message);
    });
  }

  private handlePcBeacon(info: socket.SocketMessageInfo): void {
    try {
      const dec: util.TextDecoder = util.TextDecoder.create('utf-8');
      const text: string = dec.decodeToString(new Uint8Array(info.message)).trim();
      if (!text.startsWith('{')) {
        return;
      }
      const parsed: Record<string, Object> = JSON.parse(text) as Record<string, Object>;
      if (String(parsed['service'] ?? '') !== 'mycomputer_pc') {
        return;
      }
      const hostRaw: string = String(parsed['host'] ?? '').trim();
      const host: string = hostRaw.length > 0 ? hostRaw : info.remoteInfo.address;
      if (!/^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$/.test(host)) {
        return;
      }
      const portNum: number = Number(parsed['port'] ?? 19801) || 19801;
      const version: string = String(parsed['version'] ?? '');
      const protoNum: number = Number(parsed['proto'] ?? 1) || 1;
      if (protoNum < 2 && hostRaw.length > 0 && hostRaw !== info.remoteInfo.address) {
        return;
      }
      let verified: boolean = false;
      if (protoNum >= 2) {
        const auth: string = String(parsed['auth'] ?? '').toLowerCase();
        const sig: string = String(parsed['sig'] ?? '').toLowerCase();
        const nonce: string = String(parsed['nonce'] ?? '');
        const ts: number = Number(parsed['ts'] ?? 0);
        const nowS: number = Math.floor(Date.now() / 1000);
        if (auth !== DISCOVERY_AUTH_ALGO || sig.length !== 64 || nonce.length === 0 || Math.abs(nowS - ts) > DISCOVERY_MAX_SKEW_S) {
          return;
        }
        const canonical: string = `v2|mycomputer_pc|${version}|${host}|${portNum}|${ts}|${nonce}`;
        const expected: string = hmacSha256Hex(this.discoveryKey, canonical);
        if (!constantTimeEq(expected, sig)) {
          return;
        }
        verified = true;
      }
      const pcName: string = String(parsed['pcName'] ?? 'Windows PC').trim() || 'Windows PC';
      if (this.onPcDiscovered !== null) {
        this.onPcDiscovered({
          pcName: pcName,
          host: host,
          port: portNum,
          version: version,
          seenAt: Date.now(),
          proto: protoNum,
          verified: verified
        });
      }
    } catch (_e) {
    }
  }

  public stop(): void {
    if (this.udp !== null) {
      try {
        this.udp.close();
      } catch (_err) {
      }
      this.udp = null;
    }
    if (this.pcUdp !== null) {
      try {
        this.pcUdp.close();
      } catch (_err) {
      }
      this.pcUdp = null;
    }
  }

  private handlePacket(info: socket.SocketMessageInfo): void {
    if (this.udp === null) {
      return;
    }
    try {
      const dec: util.TextDecoder = util.TextDecoder.create('utf-8');
      const text: string = dec.decodeToString(new Uint8Array(info.message)).trim();
      if (!text.startsWith('PIVOTLINK_DISCOVER')) {
        return;
      }
      const parts: string[] = text.split(/\s+/);
      const nonce: string = (text.startsWith('PIVOTLINK_DISCOVER_V2') && parts.length >= 2)
        ? parts[1].slice(0, 32)
        : randomNonceHex();
      const ts: number = Math.floor(Date.now() / 1000);
      const host: string = '';
      const canonical: string = `v2|pivotlink|2.2.4|${host}|${this.httpPort}|${ts}|${nonce}`;
      const sig: string = hmacSha256Hex(this.discoveryKey, canonical);
      const reply: string = JSON.stringify({
        service: 'pivotlink',
        version: '2.2.4',
        device: this.deviceName,
        host: host,
        port: this.httpPort,
        geekMode: this.geekMode,
        proto: DISCOVERY_PROTO_VERSION,
        auth: DISCOVERY_AUTH_ALGO,
        ts: ts,
        nonce: nonce,
        sig: sig
      });
      this.udp.send({
        data: reply,
        address: {
          address: info.remoteInfo.address,
          port: info.remoteInfo.port,
          family: 1
        }
      }).catch((err: Error) => {
        hilog.warn(DOMAIN, TAG, 'UDP reply failed: %{public}s', err.message);
      });
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'UDP packet decode error: %{public}s', String(err));
    }
  }
}
