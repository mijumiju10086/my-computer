import { socket } from '@kit.NetworkKit';
import { util } from '@kit.ArkTS';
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

const SHA256_K: number[] = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
];

function rotr(x: number, n: number): number {
  return (x >>> n) | (x << (32 - n));
}

function sha256Bytes(msg: Uint8Array): Uint8Array {
  let h0: number = 0x6a09e667;
  let h1: number = 0xbb67ae85;
  let h2: number = 0x3c6ef372;
  let h3: number = 0xa54ff53a;
  let h4: number = 0x510e527f;
  let h5: number = 0x9b05688c;
  let h6: number = 0x1f83d9ab;
  let h7: number = 0x5be0cd19;

  const bitLen: number = msg.length * 8;
  const padLen: number = (((msg.length + 9 + 63) >> 6) << 6);
  const buf: Uint8Array = new Uint8Array(padLen);
  buf.set(msg, 0);
  buf[msg.length] = 0x80;
  const hiLen: number = Math.floor(bitLen / 0x100000000);
  const loLen: number = bitLen >>> 0;
  buf[padLen - 8] = (hiLen >>> 24) & 0xff;
  buf[padLen - 7] = (hiLen >>> 16) & 0xff;
  buf[padLen - 6] = (hiLen >>> 8) & 0xff;
  buf[padLen - 5] = hiLen & 0xff;
  buf[padLen - 4] = (loLen >>> 24) & 0xff;
  buf[padLen - 3] = (loLen >>> 16) & 0xff;
  buf[padLen - 2] = (loLen >>> 8) & 0xff;
  buf[padLen - 1] = loLen & 0xff;

  const w: Int32Array = new Int32Array(64);
  for (let off = 0; off < padLen; off += 64) {
    for (let i = 0; i < 16; i++) {
      const idx: number = off + i * 4;
      w[i] = (buf[idx] << 24) | (buf[idx + 1] << 16) | (buf[idx + 2] << 8) | buf[idx + 3];
    }
    for (let i = 16; i < 64; i++) {
      const s0: number = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1: number = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
    }
    let a: number = h0;
    let b: number = h1;
    let c: number = h2;
    let d: number = h3;
    let e: number = h4;
    let f: number = h5;
    let g: number = h6;
    let h: number = h7;
    for (let i = 0; i < 64; i++) {
      const S1: number = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch: number = (e & f) ^ ((~e) & g);
      const temp1: number = (h + S1 + ch + SHA256_K[i] + w[i]) | 0;
      const S0: number = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj: number = (a & b) ^ (a & c) ^ (b & c);
      const temp2: number = (S0 + maj) | 0;
      h = g; g = f; f = e; e = (d + temp1) | 0;
      d = c; c = b; b = a; a = (temp1 + temp2) | 0;
    }
    h0 = (h0 + a) | 0;
    h1 = (h1 + b) | 0;
    h2 = (h2 + c) | 0;
    h3 = (h3 + d) | 0;
    h4 = (h4 + e) | 0;
    h5 = (h5 + f) | 0;
    h6 = (h6 + g) | 0;
    h7 = (h7 + h) | 0;
  }

  const out: Uint8Array = new Uint8Array(32);
  const hs: number[] = [h0, h1, h2, h3, h4, h5, h6, h7];
  for (let i = 0; i < 8; i++) {
    out[i * 4] = (hs[i] >>> 24) & 0xff;
    out[i * 4 + 1] = (hs[i] >>> 16) & 0xff;
    out[i * 4 + 2] = (hs[i] >>> 8) & 0xff;
    out[i * 4 + 3] = hs[i] & 0xff;
  }
  return out;
}

function hmacSha256Hex(keyStr: string, msgStr: string): string {
  const enc: util.TextEncoder = new util.TextEncoder();
  let keyBytes: Uint8Array = enc.encodeInto(keyStr);
  if (keyBytes.length > 64) {
    keyBytes = sha256Bytes(keyBytes);
  }
  const block: Uint8Array = new Uint8Array(64);
  block.set(keyBytes, 0);
  const oPad: Uint8Array = new Uint8Array(64);
  const iPad: Uint8Array = new Uint8Array(64);
  for (let i = 0; i < 64; i++) {
    oPad[i] = block[i] ^ 0x5c;
    iPad[i] = block[i] ^ 0x36;
  }
  const msgBytes: Uint8Array = enc.encodeInto(msgStr);
  const innerIn: Uint8Array = new Uint8Array(64 + msgBytes.length);
  innerIn.set(iPad, 0);
  innerIn.set(msgBytes, 64);
  const innerHash: Uint8Array = sha256Bytes(innerIn);
  const outerIn: Uint8Array = new Uint8Array(64 + 32);
  outerIn.set(oPad, 0);
  outerIn.set(innerHash, 64);
  const digest: Uint8Array = sha256Bytes(outerIn);
  let hex: string = '';
  for (let i = 0; i < digest.length; i++) {
    const b: string = digest[i].toString(16);
    hex += b.length === 1 ? `0${b}` : b;
  }
  return hex;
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

function randomNonceHex(): string {
  return Math.floor(Math.random() * 0xffffffff).toString(16).padStart(8, '0') +
    Date.now().toString(16).slice(-8);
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
