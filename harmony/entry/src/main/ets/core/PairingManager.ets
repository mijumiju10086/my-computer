import { fileIo } from '@kit.CoreFileKit';
import { cryptoFramework } from '@kit.CryptoArchitectureKit';
import { util } from '@kit.ArkTS';

/**
 * Zero-account LAN pairing & token manager for My Computer.
 * - Issues a 32-char hex session token after 6-digit PIN verification.
 * - Stores ONLY SHA-256(token) hashes on disk (never plaintext tokens).
 * - Seamlessly migrates legacy plaintext entries on load and supports per-peer revocation.
 */
export interface PairedPeer {
  id: string;
  name: string;
  host?: string;
  token: string;       // Only populated transiently in return value of pairWithPin; cleared before disk save
  tokenHash?: string;  // SHA-256 hex digest persisted to pivotlink_peers.json
  pairedAt: number;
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

function sha256Bytes(inputBytes: number[]): number[] {
  const bytes: number[] = inputBytes.slice();
  const bitLen: number = bytes.length * 8;
  bytes.push(0x80);
  while ((bytes.length % 64) !== 56) {
    bytes.push(0);
  }
  const hiLen: number = Math.floor(bitLen / 0x100000000);
  const loLen: number = bitLen >>> 0;
  bytes.push((hiLen >>> 24) & 0xff, (hiLen >>> 16) & 0xff, (hiLen >>> 8) & 0xff, hiLen & 0xff);
  bytes.push((loLen >>> 24) & 0xff, (loLen >>> 16) & 0xff, (loLen >>> 8) & 0xff, loLen & 0xff);

  let h0: number = 0x6a09e667;
  let h1: number = 0xbb67ae85;
  let h2: number = 0x3c6ef372;
  let h3: number = 0xa54ff53a;
  let h4: number = 0x510e527f;
  let h5: number = 0x9b05688c;
  let h6: number = 0x1f83d9ab;
  let h7: number = 0x5be0cd19;

  const w: number[] = new Array<number>(64).fill(0);
  for (let offset = 0; offset < bytes.length; offset += 64) {
    for (let i = 0; i < 16; i++) {
      const j: number = offset + i * 4;
      w[i] = ((bytes[j] << 24) | (bytes[j + 1] << 16) | (bytes[j + 2] << 8) | bytes[j + 3]) >>> 0;
    }
    for (let i = 16; i < 64; i++) {
      const s0: number = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1: number = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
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
      const ch: number = (e & f) ^ (~e & g);
      const temp1: number = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0: number = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj: number = (a & b) ^ (a & c) ^ (b & c);
      const temp2: number = (S0 + maj) >>> 0;
      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }
    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }
  const hs: number[] = [h0, h1, h2, h3, h4, h5, h6, h7];
  const digest: number[] = [];
  for (let i = 0; i < hs.length; i++) {
    digest.push((hs[i] >>> 24) & 0xff, (hs[i] >>> 16) & 0xff, (hs[i] >>> 8) & 0xff, hs[i] & 0xff);
  }
  return digest;
}

function bytesToHex(bytes: number[]): string {
  let out: string = '';
  for (let i = 0; i < bytes.length; i++) {
    out += bytes[i].toString(16).padStart(2, '0');
  }
  return out;
}

function utf8Bytes(input: string): number[] {
  const encoded: Uint8Array = new util.TextEncoder().encodeInto(input);
  const bytes: number[] = [];
  for (let i = 0; i < encoded.length; i++) {
    bytes.push(encoded[i]);
  }
  return bytes;
}

export function sha256Hex(input: string): string {
  return bytesToHex(sha256Bytes(utf8Bytes(input)));
}

export function hmacSha256Hex(key: string, message: string): string {
  const blockSize: number = 64;
  let keyBytes: number[] = utf8Bytes(key);
  if (keyBytes.length > blockSize) {
    keyBytes = sha256Bytes(keyBytes);
  }
  while (keyBytes.length < blockSize) {
    keyBytes.push(0);
  }
  const ipad: number[] = new Array<number>(blockSize);
  const opad: number[] = new Array<number>(blockSize);
  for (let i = 0; i < blockSize; i++) {
    ipad[i] = keyBytes[i] ^ 0x36;
    opad[i] = keyBytes[i] ^ 0x5c;
  }
  const inner: number[] = sha256Bytes(ipad.concat(utf8Bytes(message)));
  return bytesToHex(sha256Bytes(opad.concat(inner)));
}

export class PairingManager {
  private pin: string = '';
  private peers: PairedPeer[] = [];
  private storagePath: string = '';
  private failedPinCount: number = 0;
  private pinLockedUntil: number = 0;
  private onRevoke?: (revokedHash?: string) => void;
  private onPinChange?: (pin: string) => void;

  constructor() {
    this.rotatePin();
  }

  public setOnRevoke(cb: (revokedHash?: string) => void): void {
    this.onRevoke = cb;
  }

  public setOnPinChange(cb: (pin: string) => void): void {
    this.onPinChange = cb;
  }

  public initStorage(filesDir: string): void {
    this.storagePath = `${filesDir}/pivotlink_peers.json`;
    this.loadPeers();
  }

  private loadPeers(): void {
    if (!this.storagePath) {
      return;
    }
    try {
      if (!fileIo.accessSync(this.storagePath)) {
        return;
      }
      const raw: string = fileIo.readTextSync(this.storagePath);
      const parsed: PairedPeer[] = JSON.parse(raw) as PairedPeer[];
      if (Array.isArray(parsed)) {
        let migrated: boolean = false;
        const clean: PairedPeer[] = [];
        for (let i = 0; i < parsed.length; i++) {
          const p: PairedPeer = parsed[i];
          if (!p) {
            continue;
          }
          if (p.tokenHash && p.tokenHash.length === 64) {
            clean.push({
              id: p.id,
              name: p.name,
              host: p.host,
              token: '',
              tokenHash: p.tokenHash,
              pairedAt: p.pairedAt
            });
            if (p.token && p.token.length > 0) {
              migrated = true;
            }
          } else if (p.token && p.token.length >= 16) {
            // Migrate legacy plaintext token to SHA-256 hash seamlessly
            clean.push({
              id: p.id,
              name: p.name,
              host: p.host,
              token: '',
              tokenHash: sha256Hex(p.token),
              pairedAt: p.pairedAt
            });
            migrated = true;
          }
        }
        this.peers = clean;
        const deduped: boolean = this.dedupePeersInPlace();
        if (migrated || deduped) {
          this.savePeers();
        }
      }
    } catch (_e) {
    }
  }

  private dedupePeersInPlace(): boolean {
    const before: number = this.peers.length;
    if (before <= 1) {
      return false;
    }
    // Keep newest pairedAt per (host || name) key
    const sorted: PairedPeer[] = this.peers.slice().sort((a: PairedPeer, b: PairedPeer) => (b.pairedAt || 0) - (a.pairedAt || 0));
    const seenKeys: Set<string> = new Set<string>();
    const kept: PairedPeer[] = [];
    for (let i = 0; i < sorted.length; i++) {
      const p: PairedPeer = sorted[i];
      const hostKey: string = (p.host ?? '').trim().toLowerCase();
      const nameKey: string = (p.name ?? '').trim().toLowerCase();
      const key: string = hostKey.length > 0 ? `h:${hostKey}` : (nameKey.length > 0 ? `n:${nameKey}` : `id:${p.id}`);
      if (!seenKeys.has(key)) {
        seenKeys.add(key);
        kept.push(p);
      }
    }
    // Restore chronological order (oldest -> newest)
    kept.reverse();
    this.peers = kept;
    return this.peers.length !== before;
  }

  private savePeers(): void {
    if (!this.storagePath) {
      return;
    }
    try {
      const persisted: PairedPeer[] = this.peers.map((p: PairedPeer): PairedPeer => ({
        id: p.id,
        name: p.name,
        host: p.host,
        token: '',
        tokenHash: p.tokenHash,
        pairedAt: p.pairedAt
      }));
      const tmpPath: string = `${this.storagePath}.tmp`;
      let file: fileIo.File | null = null;
      try {
        file = fileIo.openSync(
          tmpPath,
          fileIo.OpenMode.CREATE | fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC
        );
        fileIo.writeSync(file.fd, JSON.stringify(persisted));
        try {
          fileIo.fsyncSync(file.fd);
        } catch (_fs) {
        }
      } finally {
        if (file !== null) {
          try {
            fileIo.closeSync(file);
          } catch (_ce) {
          }
        }
      }
      fileIo.renameSync(tmpPath, this.storagePath);
    } catch (_e) {
    }
  }

  public getPin(): string {
    return this.pin;
  }

  public rotatePin(): string {
    const rb: Uint8Array = this.secureRandomBytes(4);
    const num: number = (((rb[0] << 24) | (rb[1] << 16) | (rb[2] << 8) | rb[3]) >>> 0) % 900000;
    this.pin = (100000 + num).toString();
    this.failedPinCount = 0;
    this.pinLockedUntil = 0;
    if (this.onPinChange) {
      this.onPinChange(this.pin);
    }
    return this.pin;
  }

  public getPeers(): PairedPeer[] {
    return this.peers.slice();
  }

  public revokePeer(id: string, notify: boolean = true): boolean {
    let removedHash: string | undefined = undefined;
    const before: number = this.peers.length;
    const remaining: PairedPeer[] = [];
    for (let i = 0; i < this.peers.length; i++) {
      if (this.peers[i].id === id) {
        removedHash = this.peers[i].tokenHash;
      } else {
        remaining.push(this.peers[i]);
      }
    }
    this.peers = remaining;
    if (this.peers.length !== before) {
      this.savePeers();
      if (notify && this.onRevoke) {
        this.onRevoke(removedHash);
      }
      return true;
    }
    return false;
  }

  public clearPeers(): void {
    this.peers = [];
    this.savePeers();
    if (this.onRevoke) {
      this.onRevoke(undefined);
    }
  }

  public pairWithPin(inputPin: string, peerName: string): PairedPeer | null {
    const now: number = Date.now();
    if (now < this.pinLockedUntil) {
      return null;
    }
    const candidate: string = (typeof inputPin === 'string') ? inputPin.trim() : '';
    if (candidate.length === 0 || !this.constantTimeEqual(candidate, this.pin)) {
      this.failedPinCount += 1;
      if (this.failedPinCount >= 5) {
        this.failedPinCount = 0;
        this.pinLockedUntil = now + 60000;
      }
      return null;
    }
    this.failedPinCount = 0;
    this.pinLockedUntil = 0;
    const token: string = this.generateToken(32);
    const hash: string = sha256Hex(token);
    const cleanPeerName: string = (typeof peerName === 'string' && peerName.trim().length > 0) ? peerName.trim() : 'Desktop';
    const storedPeer: PairedPeer = {
      id: this.generateToken(8),
      name: cleanPeerName,
      token: '',
      tokenHash: hash,
      pairedAt: Date.now()
    };
    this.peers.push(storedPeer);
    this.dedupePeersInPlace();
    const evictedHashes: string[] = [];
    while (this.peers.length > 8) {
      const removed: PairedPeer | undefined = this.peers.shift();
      if (removed && removed.tokenHash) {
        evictedHashes.push(removed.tokenHash);
      }
    }
    this.savePeers();
    for (let i = 0; i < evictedHashes.length; i++) {
      if (this.onRevoke) {
        this.onRevoke(evictedHashes[i]);
      }
    }
    this.rotatePin();
    return {
      id: storedPeer.id,
      name: storedPeer.name,
      token: token,
      tokenHash: hash,
      pairedAt: storedPeer.pairedAt
    };
  }

  public createPendingPcPeer(peerName: string): PairedPeer {
    const token: string = this.generateToken(32);
    const hash: string = sha256Hex(token);
    return {
      id: this.generateToken(8),
      name: peerName.trim().length > 0 ? peerName.trim() : 'Windows PC',
      token: token,
      tokenHash: hash,
      pairedAt: Date.now()
    };
  }

  public commitPcPeer(pending: PairedPeer, name: string, host?: string): void {
    const cleanName: string = (name || pending.name || '').trim() || 'Windows PC';
    const cleanHost: string = (host || pending.host || '').trim();
    const storedPeer: PairedPeer = {
      id: pending.id,
      name: cleanName,
      host: cleanHost.length > 0 ? cleanHost : undefined,
      token: '',
      tokenHash: pending.tokenHash,
      pairedAt: pending.pairedAt || Date.now()
    };
    this.peers.push(storedPeer);
    this.dedupePeersInPlace();
    const evictedHashes: string[] = [];
    while (this.peers.length > 8) {
      const removed: PairedPeer | undefined = this.peers.shift();
      if (removed && removed.tokenHash) {
        evictedHashes.push(removed.tokenHash);
      }
    }
    this.savePeers();
    for (let i = 0; i < evictedHashes.length; i++) {
      if (this.onRevoke) {
        this.onRevoke(evictedHashes[i]);
      }
    }
  }

  public registerPcPeer(peerName: string): PairedPeer {
    const pending: PairedPeer = this.createPendingPcPeer(peerName);
    this.commitPcPeer(pending, pending.name, pending.host);
    return pending;
  }

  public updatePeerInfo(peerId: string, name: string, host?: string): void {
    let changed: boolean = false;
    for (let i = 0; i < this.peers.length; i++) {
      if (this.peers[i].id === peerId) {
        const cleanName: string = (name || '').trim();
        if (cleanName.length > 0 && this.peers[i].name !== cleanName) {
          this.peers[i].name = cleanName;
          changed = true;
        }
        const cleanHost: string = (host || '').trim();
        if (cleanHost.length > 0 && this.peers[i].host !== cleanHost) {
          this.peers[i].host = cleanHost;
          changed = true;
        }
        break;
      }
    }
    if (changed) {
      this.savePeers();
    }
  }

  public verifyToken(token: string): boolean {
    return this.findPeerByToken(token) !== null;
  }

  public findPeerByToken(token: string): PairedPeer | null {
    if (!token || token.length < 16) {
      return null;
    }
    const digest: string = sha256Hex(token);
    for (let i = 0; i < this.peers.length; i++) {
      const h: string = this.peers[i].tokenHash ?? '';
      if (h.length === 64 && this.constantTimeEqual(h, digest)) {
        return this.peers[i];
      }
    }
    return null;
  }

  public findPeerById(id: string): PairedPeer | null {
    if (!id || id.length === 0) {
      return null;
    }
    for (let i = 0; i < this.peers.length; i++) {
      if (this.peers[i].id === id) {
        return this.peers[i];
      }
    }
    return null;
  }

  private constantTimeEqual(a: string, b: string): boolean {
    if (a.length !== b.length) {
      return false;
    }
    let diff: number = 0;
    for (let i = 0; i < a.length; i++) {
      diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
    }
    return diff === 0;
  }

  private secureRandomBytes(count: number): Uint8Array {
    const rand: cryptoFramework.Random = cryptoFramework.createRandom();
    const blob: cryptoFramework.DataBlob = rand.generateRandomSync(count);
    if (blob && blob.data && blob.data.length >= count) {
      return blob.data;
    }
    throw new Error('CSPRNG unavailable');
  }

  private generateToken(len: number): string {
    const bytes: Uint8Array = this.secureRandomBytes(Math.ceil(len / 2));
    let out: string = '';
    for (let i = 0; i < bytes.length; i++) {
      out += bytes[i].toString(16).padStart(2, '0');
    }
    return out.substring(0, len);
  }
}
