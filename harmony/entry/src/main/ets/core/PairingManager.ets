import { fileIo } from '@kit.CoreFileKit';
import { cryptoFramework } from '@kit.CryptoArchitectureKit';
import { util } from '@kit.ArkTS';
import { sha256Hex } from './CryptoUtil';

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

export { sha256Hex, hmacSha256Hex } from './CryptoUtil';

export interface PinAttemptEntry {
  fails: number;
  lockedUntil: number;
}

export interface PairPinResult {
  peer: PairedPeer | null;
  locked: boolean;
  retryAfter: number;
}

export class PairingManager {
  private pin: string = '';
  private peers: PairedPeer[] = [];
  private storagePath: string = '';
  private pinAttemptsByIp: Map<string, PinAttemptEntry> = new Map();
  private static readonly MAX_PIN_IPS: number = 64;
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
    this.pinAttemptsByIp.clear();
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
    return this.pairWithPinEx(inputPin, peerName, 'global').peer;
  }

  public pairWithPinEx(
    inputPin: string,
    peerName: string,
    remoteIp: string = 'global'
  ): PairPinResult {
    const now: number = Date.now();
    const key: string = (typeof remoteIp === 'string' && remoteIp.trim().length > 0) ? remoteIp.trim() : 'global';
    let entry: PinAttemptEntry | undefined = this.pinAttemptsByIp.get(key);
    if (entry && now < entry.lockedUntil) {
      const lockedRes: PairPinResult = { peer: null, locked: true, retryAfter: Math.max(1, Math.ceil((entry.lockedUntil - now) / 1000)) };
      return lockedRes;
    }
    const candidate: string = (typeof inputPin === 'string') ? inputPin.trim() : '';
    if (candidate.length === 0 || !this.constantTimeEqual(candidate, this.pin)) {
      if (!entry) {
        if (this.pinAttemptsByIp.size >= PairingManager.MAX_PIN_IPS) {
          const oldestKey: string | undefined = this.pinAttemptsByIp.keys().next().value;
          if (oldestKey !== undefined) {
            this.pinAttemptsByIp.delete(oldestKey);
          }
        }
        const newEntry: PinAttemptEntry = { fails: 0, lockedUntil: 0 };
        entry = newEntry;
        this.pinAttemptsByIp.set(key, entry);
      }
      entry.fails += 1;
      if (entry.fails >= 5) {
        entry.fails = 0;
        entry.lockedUntil = now + 60000;
        const lockedNow: PairPinResult = { peer: null, locked: true, retryAfter: 60 };
        return lockedNow;
      }
      const failRes: PairPinResult = { peer: null, locked: false, retryAfter: 0 };
      return failRes;
    }
    this.pinAttemptsByIp.delete(key);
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
    const okRes: PairPinResult = {
      peer: {
        id: storedPeer.id,
        name: storedPeer.name,
        token: token,
        tokenHash: hash,
        pairedAt: storedPeer.pairedAt
      },
      locked: false,
      retryAfter: 0
    };
    return okRes;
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
