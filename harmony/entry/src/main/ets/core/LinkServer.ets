import { socket, http } from '@kit.NetworkKit';
import { fileIo } from '@kit.CoreFileKit';
import { pasteboard, batteryInfo } from '@kit.BasicServicesKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { PairingManager, PairedPeer, sha256Hex, hmacSha256Hex } from './PairingManager';
import { sha256Bytes } from './CryptoUtil';
import { RingManager } from './RingManager';
import { UinputInjector, RemoteCmdPayload } from './UinputInjector';
import { ensureSelfSignedTlsCert, TlsCertBundle } from './TlsCertHelper';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkHTTP';
export const DEFAULT_HTTP_PORT: number = 19810;
export const DEFAULT_CTRL_PORT: number = 19813;
export const DEFAULT_TLS_HTTP_PORT: number = 19815;
export const DEFAULT_TLS_CTRL_PORT: number = 19816;

export interface SharedFileItem {
  name: string;
  size: number;
  mtime: number;
  direction: string; // 'from_pc' | 'from_phone'
}

export interface ClipboardSnapshot {
  text: string;
  updatedAt: number;
  seq: number;
}

export interface PinnedTlsHttpResponse {
  responseCode: number;
  text: string;
  bodyBytes: ArrayBuffer;
}

interface PairRequest {
  pin?: string;
  name?: string;
}

interface ClipboardRequest {
  text?: string;
}

interface RingRequest {
  action?: string;
  duration?: number;
  silent?: boolean;
}

interface DeleteFileRequest {
  name?: string;
}

interface ConnState {
  headerDone: boolean;
  method: string;
  path: string;
  query: string;
  headers: Map<string, string>;
  contentLength: number;
  receivedBodyBytes: number;
  headerBuf: Uint8Array;
  bodyChunks: Uint8Array[];
  isStreamingUpload: boolean;
  uploadFd: number;
  uploadPath: string;
  uploadPartPath: string;
  uploadFilename: string;
  closed: boolean;
  idleTimer: number;
}

interface StreamClient {
  readonly isTls: boolean;
  send(opts: socket.TCPSendOptions): Promise<void>;
  close(): Promise<void>;
  getRemoteAddress(): Promise<socket.NetAddress>;
  onMessage(cb: (info: socket.SocketMessageInfo) => void): void;
  onClose(cb: () => void): void;
  onError(cb: () => void): void;
}

class TcpClientWrap implements StreamClient {
  public readonly isTls: boolean = false;
  private readonly raw: socket.TCPSocketConnection;

  constructor(raw: socket.TCPSocketConnection) {
    this.raw = raw;
  }

  public send(opts: socket.TCPSendOptions): Promise<void> {
    return this.raw.send(opts);
  }

  public close(): Promise<void> {
    return this.raw.close();
  }

  public getRemoteAddress(): Promise<socket.NetAddress> {
    return this.raw.getRemoteAddress();
  }

  public onMessage(cb: (info: socket.SocketMessageInfo) => void): void {
    this.raw.on('message', cb);
  }

  public onClose(cb: () => void): void {
    this.raw.on('close', cb);
  }

  public onError(cb: () => void): void {
    this.raw.on('error', () => { cb(); });
  }
}

class TlsClientWrap implements StreamClient {
  public readonly isTls: boolean = true;
  private readonly raw: socket.TLSSocketConnection;

  constructor(raw: socket.TLSSocketConnection) {
    this.raw = raw;
  }

  public send(opts: socket.TCPSendOptions): Promise<void> {
    return this.raw.send(opts.data);
  }

  public close(): Promise<void> {
    return this.raw.close();
  }

  public getRemoteAddress(): Promise<socket.NetAddress> {
    return this.raw.getRemoteAddress();
  }

  public onMessage(cb: (info: socket.SocketMessageInfo) => void): void {
    this.raw.on('message', cb);
  }

  public onClose(cb: () => void): void {
    this.raw.on('close', cb);
  }

  public onError(cb: () => void): void {
    this.raw.on('error', () => { cb(); });
  }
}

interface CtrlSession {
  peerId: string;
  peerName: string;
  token: string;
  client: StreamClient;
  udpTargetHost: string;
  udpTargetPort: number;
  udpTokenPrefix: string;
  udpNonce: string;
  udpSeq: number;
  udpVerified: boolean;
  udpMacMode: string;  // 'hmac256' | 'sha256_legacy'
  pingMissCount: number;
}

export interface ServerEvents {
  onPeerCountChange: (count: number) => void;
  onFileListChange: (files: SharedFileItem[]) => void;
  onClipboardReceived: (text: string) => void;
  onLog: (msg: string) => void;
  onControlStateChange?: (connected: boolean) => void;
  onActiveTargetChange?: (peerId: string, peerName: string, connected: boolean) => void;
}

/**
 * Streaming binary HTTP/1.1 LAN server for PivotLink (port 19810).
 * - /api/info includes real-time battery SOC & charging status.
 * - /api/files/upload streams raw binary chunks directly to disk via fileIo (zero 3MB cap).
 * - /api/files/delete removes a shared file cleanly.
 */
export class LinkServer {
  private static readonly MAX_ACTIVE_CONNS: number = 64;
  private static readonly MAX_CTRL_CONNS: number = 16;
  private activeConns: number = 0;
  private activeCtrlConns: number = 0;
  private server: socket.TCPSocketServer | null = null;
  private ctrlServer: socket.TCPSocketServer | null = null;
  private tlsServer: socket.TLSSocketServer | null = null;
  private tlsCtrlServer: socket.TLSSocketServer | null = null;
  private ctrlSessions: Map<string, CtrlSession> = new Map<string, CtrlSession>();
  private activeCtrlPeerId: string = '';
  private ctrlPingTimer: number = -1;
  private udpCtrl: socket.UDPSocket | null = null;
  private utf8Decoder: util.TextDecoder = util.TextDecoder.create('utf-8');
  private utf8Encoder: util.TextEncoder = new util.TextEncoder();
  private pairing: PairingManager;
  private ring: RingManager;
  private uinput: UinputInjector | null = null;
  private remoteHmHost: string = '';
  private remoteHmToken: string = '';
  private remoteHmTlsPort: number = 0;
  private remoteHmTlsSha256: string = '';
  private remoteHmTlsLocked: boolean = false;
  private remoteHmActive: boolean = false;
  private remoteHmMoveDx: number = 0;
  private remoteHmMoveDy: number = 0;
  private remoteHmMoveInFlight: boolean = false;
  private remoteHmCmdQueue: string[] = [];
  private remoteHmCmdInFlight: boolean = false;
  private pendingMoveDx: number = 0;
  private pendingMoveDy: number = 0;
  private moveFlushTimer: number = -1;
  private lastMoveSendMs: number = 0;
  private pendingScrollDelta: number = 0;
  private scrollFlushTimer: number = -1;
  private lastScrollSendMs: number = 0;
  private baseDir: string = '';
  private deviceName: string = 'HarmonyOS Phone';
  private geekMode: boolean = false;
  private phoneClipboard: ClipboardSnapshot = { text: '', updatedAt: 0, seq: 0 };
  private filesSeq: number = 1;
  private originMap: Map<string, string> = new Map<string, string>();
  private activeUploadNames: Set<string> = new Set<string>();
  private pcCmdQueue: string[] = [];
  private pcWaitClient: StreamClient | null = null;
  private pcWaitPeerId: string = '';
  private pcWaitTimer: number = -1;
  private events?: ServerEvents;
  private tlsPort: number = 0;
  private tlsCtrlPort: number = 0;
  private tlsCertSha256: string = '';
  private tlsRequired: boolean = false;

  public configureTls(port: number, certSha256: string, ctrlPort: number = DEFAULT_TLS_CTRL_PORT): void {
    const cleanFp: string = (certSha256 || '').replace(/[^a-fA-F0-9]/g, '').toLowerCase();
    const normCtrl: number = (ctrlPort > 0 && ctrlPort <= 65535) ? Math.floor(ctrlPort) : 0;
    if (port > 0 && port <= 65535 && normCtrl > 0 && cleanFp.length === 64) {
      this.tlsPort = Math.floor(port);
      this.tlsCtrlPort = normCtrl;
      this.tlsCertSha256 = cleanFp;
      this.tlsRequired = true;
    } else {
      this.tlsPort = 0;
      this.tlsCtrlPort = 0;
      this.tlsCertSha256 = '';
      this.tlsRequired = false;
    }
  }

  public isTlsActive(): boolean {
    return this.tlsRequired && this.tlsPort > 0 && this.tlsCtrlPort > 0 && this.tlsCertSha256.length === 64;
  }

  public getTlsPort(): number {
    return this.tlsPort;
  }

  public getTlsCtrlPort(): number {
    return this.tlsCtrlPort;
  }

  public getTlsCertSha256(): string {
    return this.tlsCertSha256;
  }

  public setUinputInjector(injector: UinputInjector): void {
    this.uinput = injector;
  }

  public setRemoteHarmonyControl(
    host: string,
    token: string,
    enabled: boolean,
    tlsPort: number = 0,
    tlsCertSha256: string = ''
  ): void {
    const normHost: string = host.trim();
    if (normHost !== this.remoteHmHost) {
      this.remoteHmTlsPort = 0;
      this.remoteHmTlsSha256 = '';
      this.remoteHmTlsLocked = false;
    }
    this.remoteHmHost = normHost;
    this.remoteHmToken = token.trim();
    const cleanFp: string = (tlsCertSha256 || '').replace(/[^a-fA-F0-9]/g, '').toLowerCase();
    if (tlsPort > 0 && tlsPort <= 65535 && cleanFp.length === 64) {
      this.remoteHmTlsPort = Math.floor(tlsPort);
      this.remoteHmTlsSha256 = cleanFp;
      this.remoteHmTlsLocked = true;
    }
    this.remoteHmActive = enabled && this.remoteHmHost.length > 0 && this.remoteHmToken.length > 0;
    if (!this.remoteHmActive) {
      this.remoteHmMoveDx = 0;
      this.remoteHmMoveDy = 0;
      this.remoteHmCmdQueue = [];
      this.remoteHmCmdInFlight = false;
      if (this.remoteHmHost.length === 0) {
        this.remoteHmTlsPort = 0;
        this.remoteHmTlsSha256 = '';
        this.remoteHmTlsLocked = false;
      }
    }
  }

  public isRemoteHarmonyControlActive(): boolean {
    return this.remoteHmActive;
  }

  private constantTimeHexEqual(a: string, b: string): boolean {
    if (a.length !== b.length || a.length === 0) {
      return false;
    }
    let diff: number = 0;
    for (let i = 0; i < a.length; i++) {
      diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
    }
    return diff === 0;
  }

  private bytesToHexLower(bytes: Uint8Array): string {
    const hexChars: string = '0123456789abcdef';
    let out: string = '';
    for (let i = 0; i < bytes.length; i++) {
      const b: number = bytes[i];
      out += hexChars.charAt((b >> 4) & 0x0f) + hexChars.charAt(b & 0x0f);
    }
    return out;
  }

  private extractCertDerBytes(raw: Uint8Array): Uint8Array {
    if (raw.length === 0) {
      return raw;
    }
    // Check if PEM-encoded ("-----BEGIN")
    if (raw[0] === 0x2d && raw.length > 40) {
      const text: string = this.utf8Decoder.decodeToString(raw);
      const body: string = text
        .replace(/-----BEGIN[^-]+-----/g, '')
        .replace(/-----END[^-]+-----/g, '')
        .replace(/\s+/g, '');
      if (body.length > 0) {
        try {
          const b64: util.Base64Helper = new util.Base64Helper();
          return b64.decodeSync(body);
        } catch (_e) {
          return new Uint8Array(0);
        }
      }
    }
    return raw;
  }

  private async postRemoteHarmonyCmdPinnedTls(cmdJson: string): Promise<number> {
    const host: string = this.remoteHmHost;
    const port: number = this.remoteHmTlsPort;
    const expectedFp: string = this.remoteHmTlsSha256;
    const token: string = this.remoteHmToken;
    if (host.length === 0 || port <= 0 || expectedFp.length !== 64 || token.length === 0) {
      return 0;
    }
    const tlsSock: socket.TLSSocket = socket.constructTLSSocketInstance();
    let statusCode: number = 0;
    try {
      await tlsSock.bind({ address: '0.0.0.0', port: 0, family: 1 });
      await tlsSock.connect({
        address: { address: host, port: port, family: 1 },
        secureOptions: {
          protocols: [socket.Protocol.TLSv12, socket.Protocol.TLSv13]
        },
        skipRemoteValidation: true
      });
      const remoteCert = await tlsSock.getRemoteCertificate();
      if (!remoteCert || !remoteCert.data || remoteCert.data.length === 0) {
        throw new Error('remote Harmony TLS cert missing');
      }
      const derBytes: Uint8Array = this.extractCertDerBytes(remoteCert.data);
      const actualFp: string = derBytes.length > 0 ? this.bytesToHexLower(sha256Bytes(derBytes)) : '';
      if (!this.constantTimeHexEqual(actualFp, expectedFp)) {
        throw new Error('remote Harmony TLS cert fingerprint mismatch');
      }
      const bodyBytes: Uint8Array = this.utf8Encoder.encodeInto(cmdJson);
      const reqStr: string =
        `POST /api/cmd HTTP/1.1\r\n` +
        `Host: ${host}:${port}\r\n` +
        `Content-Type: application/json\r\n` +
        `X-MyComputer-Token: ${token}\r\n` +
        `Content-Length: ${bodyBytes.length}\r\n` +
        `Connection: close\r\n\r\n` +
        cmdJson;
      statusCode = await new Promise<number>((resolve) => {
        let settled: boolean = false;
        let respBuf: string = '';
        const finish = (code: number): void => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve(code);
          }
        };
        const timer: number = setTimeout(() => { finish(0); }, 1500);
        tlsSock.on('message', (info: socket.SocketMessageInfo) => {
          respBuf += this.utf8Decoder.decodeToString(new Uint8Array(info.message));
          const nl: number = respBuf.indexOf('\r\n');
          if (nl > 0) {
            const m: RegExpMatchArray | null = respBuf.substring(0, nl).match(/HTTP\/\d\.\d\s+(\d{3})/);
            finish(m ? parseInt(m[1], 10) : 200);
          }
        });
        tlsSock.on('close', () => { finish(statusCode); });
        tlsSock.on('error', () => { finish(0); });
        tlsSock.send(reqStr).catch(() => { finish(0); });
      });
    } finally {
      try {
        tlsSock.off('message');
        tlsSock.off('close');
        tlsSock.off('error');
        tlsSock.close().catch(() => {});
      } catch (_ce) {
      }
    }
    return statusCode;
  }

  private findHttpHeaderEnd(buf: Uint8Array): number {
    for (let i = 0; i + 3 < buf.length; i++) {
      if (buf[i] === 0x0d && buf[i + 1] === 0x0a && buf[i + 2] === 0x0d && buf[i + 3] === 0x0a) {
        return i;
      }
    }
    return -1;
  }

  private concatChunks(chunks: Uint8Array[], totalLen: number): Uint8Array {
    const out: Uint8Array = new Uint8Array(totalLen);
    let offset: number = 0;
    for (let i = 0; i < chunks.length; i++) {
      out.set(chunks[i], offset);
      offset += chunks[i].length;
    }
    return out;
  }

  public async requestPinnedTlsHttp(
    host: string,
    port: number,
    expectedFp: string,
    method: string,
    path: string,
    token: string,
    extraHeaders: Record<string, string>,
    body: string | ArrayBuffer | null,
    timeoutMs: number = 5000,
    expectBinary: boolean = false
  ): Promise<PinnedTlsHttpResponse> {
    const cleanHost: string = host.trim();
    const cleanPort: number = Math.floor(port);
    const cleanFp: string = (expectedFp || '').replace(/[^a-fA-F0-9]/g, '').toLowerCase();
    const cleanToken: string = token.trim();
    if (cleanHost.length === 0 || cleanPort <= 0 || cleanPort > 65535 || cleanFp.length !== 64 || cleanToken.length === 0) {
      throw new Error('invalid pinned TLS request parameters');
    }
    const tlsSock: socket.TLSSocket = socket.constructTLSSocketInstance();
    try {
      await tlsSock.bind({ address: '0.0.0.0', port: 0, family: 1 });
      await tlsSock.connect({
        address: { address: cleanHost, port: cleanPort, family: 1 },
        secureOptions: {
          protocols: [socket.Protocol.TLSv12, socket.Protocol.TLSv13]
        },
        skipRemoteValidation: true
      });
      const remoteCert = await tlsSock.getRemoteCertificate();
      if (!remoteCert || !remoteCert.data || remoteCert.data.length === 0) {
        throw new Error('remote Harmony TLS cert missing');
      }
      const derBytes: Uint8Array = this.extractCertDerBytes(remoteCert.data);
      const actualFp: string = derBytes.length > 0 ? this.bytesToHexLower(sha256Bytes(derBytes)) : '';
      if (!this.constantTimeHexEqual(actualFp, cleanFp)) {
        throw new Error('remote Harmony TLS cert fingerprint mismatch');
      }

      let bodyBytes: Uint8Array | null = null;
      if (typeof body === 'string') {
        bodyBytes = this.utf8Encoder.encodeInto(body);
      } else if (body instanceof ArrayBuffer) {
        bodyBytes = new Uint8Array(body);
      }

      let headerLines: string =
        `${method} ${path} HTTP/1.1\r\n` +
        `Host: ${cleanHost}:${cleanPort}\r\n` +
        `X-MyComputer-Token: ${cleanToken}\r\n`;
      const headerKeys: string[] = Object.keys(extraHeaders);
      for (let i = 0; i < headerKeys.length; i++) {
        const k: string = headerKeys[i];
        headerLines += `${k}: ${extraHeaders[k]}\r\n`;
      }
      if (bodyBytes !== null) {
        headerLines += `Content-Length: ${bodyBytes.length}\r\n`;
      }
      headerLines += `Connection: close\r\n\r\n`;

      const respPromise: Promise<PinnedTlsHttpResponse> = new Promise<PinnedTlsHttpResponse>((resolve, reject) => {
        let settled: boolean = false;
        const chunks: Uint8Array[] = [];
        let totalLen: number = 0;
        let headerEnd: number = -1;
        let statusCode: number = 0;
        let contentLen: number = -1;
        let timer: number = 0;

        const buildResult = (): PinnedTlsHttpResponse => {
          const all: Uint8Array = this.concatChunks(chunks, totalLen);
          const hEnd: number = headerEnd >= 0 ? headerEnd : this.findHttpHeaderEnd(all);
          if (hEnd < 0) {
            return { responseCode: statusCode, text: '', bodyBytes: new ArrayBuffer(0) };
          }
          const headerText: string = this.utf8Decoder.decodeToString(all.subarray(0, hEnd));
          if (statusCode === 0) {
            const firstNl: number = headerText.indexOf('\r\n');
            const statusLine: string = firstNl > 0 ? headerText.substring(0, firstNl) : headerText;
            const sm: RegExpMatchArray | null = statusLine.match(/HTTP\/\d\.\d\s+(\d{3})/);
            statusCode = sm ? parseInt(sm[1], 10) : 0;
          }
          const bodyStart: number = hEnd + 4;
          const bodyEnd: number = (contentLen >= 0 && bodyStart + contentLen <= all.length)
            ? (bodyStart + contentLen)
            : all.length;
          const slice: Uint8Array = all.slice(bodyStart, bodyEnd);
          const bodyBuf: ArrayBuffer = slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength);
          const text: string = expectBinary ? '' : this.utf8Decoder.decodeToString(slice);
          return { responseCode: statusCode, text: text, bodyBytes: bodyBuf };
        };

        const finishOk = (): void => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve(buildResult());
          }
        };

        const finishErr = (err: Error): void => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            reject(err);
          }
        };

        const resetTimer = (): void => {
          clearTimeout(timer);
          timer = setTimeout(() => {
            finishErr(new Error('pinned TLS HTTP timeout'));
          }, timeoutMs > 0 ? timeoutMs : 5000);
        };

        resetTimer();
        tlsSock.on('message', (info: socket.SocketMessageInfo) => {
          if (settled) {
            return;
          }
          resetTimer();
          const part: Uint8Array = new Uint8Array(info.message);
          if (part.length === 0) {
            return;
          }
          chunks.push(part);
          totalLen += part.length;
          if (headerEnd < 0) {
            const merged: Uint8Array = this.concatChunks(chunks, totalLen);
            const idx: number = this.findHttpHeaderEnd(merged);
            if (idx >= 0) {
              headerEnd = idx;
              const hText: string = this.utf8Decoder.decodeToString(merged.subarray(0, idx));
              const firstNl: number = hText.indexOf('\r\n');
              const statusLine: string = firstNl > 0 ? hText.substring(0, firstNl) : hText;
              const sm: RegExpMatchArray | null = statusLine.match(/HTTP\/\d\.\d\s+(\d{3})/);
              statusCode = sm ? parseInt(sm[1], 10) : 0;
              const clm: RegExpMatchArray | null = hText.match(/\r\nContent-Length:\s*(\d+)/i);
              if (clm) {
                contentLen = parseInt(clm[1], 10);
              }
            }
          }
          if (headerEnd >= 0 && contentLen >= 0 && totalLen >= headerEnd + 4 + contentLen) {
            finishOk();
          }
        });
        tlsSock.on('close', () => {
          if (totalLen > 0) {
            finishOk();
          } else {
            finishErr(new Error('pinned TLS socket closed without response'));
          }
        });
        tlsSock.on('error', () => {
          finishErr(new Error('pinned TLS socket error'));
        });

        const sendAll = async (): Promise<void> => {
          await tlsSock.send(headerLines);
          if (bodyBytes !== null && bodyBytes.length > 0) {
            const chunkSize: number = 65536;
            for (let off = 0; off < bodyBytes.length; off += chunkSize) {
              const end: number = Math.min(off + chunkSize, bodyBytes.length);
              const sub: Uint8Array = bodyBytes.subarray(off, end);
              const buf: ArrayBuffer = sub.buffer.slice(sub.byteOffset, sub.byteOffset + sub.byteLength);
              await tlsSock.send(buf);
              resetTimer();
            }
          }
        };
        sendAll().catch((se: Object) => {
          finishErr(new Error(`pinned TLS send failed: ${String(se)}`));
        });
      });

      return await respPromise;
    } finally {
      try {
        tlsSock.off('message');
        tlsSock.off('close');
        tlsSock.off('error');
        tlsSock.close().catch(() => {});
      } catch (_ce) {
      }
    }
  }

  private postRemoteHarmonyCmd(cmdJson: string, onDone?: () => void, retriesLeft: number = 0): void {
    if (this.remoteHmTlsLocked || (this.remoteHmTlsPort > 0 && this.remoteHmTlsSha256.length === 64)) {
      // Never downgrade to plaintext http:// once remote Harmony peer TLS is locked
      this.postRemoteHarmonyCmdPinnedTls(cmdJson).then((code: number) => {
        if ((code === 0 || code >= 500) && retriesLeft > 0 && this.remoteHmActive) {
          this.postRemoteHarmonyCmd(cmdJson, onDone, retriesLeft - 1);
        } else if (onDone) {
          onDone();
        }
      }).catch(() => {
        if (onDone) {
          onDone();
        }
      });
      return;
    }
    const req: http.HttpRequest = http.createHttp();
    let shouldRetry: boolean = false;
    req.request(`http://${this.remoteHmHost}:${DEFAULT_HTTP_PORT}/api/cmd`, {
      method: http.RequestMethod.POST,
      header: {
        'Content-Type': 'application/json',
        'X-MyComputer-Token': this.remoteHmToken
      },
      extraData: cmdJson,
      usingProxy: false,
      connectTimeout: 1200,
      readTimeout: 1500
    }).then((resp: http.HttpResponse) => {
      if (resp.responseCode === 426) {
        try {
          const parsed: Record<string, Object> = JSON.parse(String(resp.result ?? '{}')) as Record<string, Object>;
          const advPort: number = typeof parsed['tlsPort'] === 'number' ? Math.floor(parsed['tlsPort'] as number) : 0;
          const advFp: string = typeof parsed['tlsCertSha256'] === 'string'
            ? (parsed['tlsCertSha256'] as string).replace(/[^a-fA-F0-9]/g, '').toLowerCase()
            : '';
          if (advPort > 0 && advPort <= 65535 && advFp.length === 64) {
            this.remoteHmTlsPort = advPort;
            this.remoteHmTlsSha256 = advFp;
            this.remoteHmTlsLocked = true;
            if (retriesLeft > 0 && this.remoteHmActive) {
              shouldRetry = true;
            }
          }
        } catch (_pe) {
        }
      } else if (resp.responseCode >= 500 && retriesLeft > 0 && this.remoteHmActive) {
        shouldRetry = true;
      }
    }).catch(() => {
      if (retriesLeft > 0 && this.remoteHmActive) {
        shouldRetry = true;
      }
    }).finally(() => {
      req.destroy();
      if (shouldRetry) {
        this.postRemoteHarmonyCmd(cmdJson, onDone, retriesLeft - 1);
      } else if (onDone) {
        onDone();
      }
    });
  }

  private flushRemoteHarmonyCmdQueue(): void {
    if (!this.remoteHmActive || this.remoteHmCmdInFlight || this.remoteHmCmdQueue.length === 0) {
      return;
    }
    this.remoteHmCmdInFlight = true;
    const first: string = this.remoteHmCmdQueue.shift() as string;
    const isBatch: boolean = first.trim().startsWith('{"cmds":');
    let payload: string = first;
    if (!isBatch && this.remoteHmCmdQueue.length > 0) {
      const merged: string[] = [first];
      while (merged.length < 8 && this.remoteHmCmdQueue.length > 0) {
        const next: string = this.remoteHmCmdQueue[0];
        if (next.trim().startsWith('{"cmds":')) {
          break;
        }
        merged.push(this.remoteHmCmdQueue.shift() as string);
      }
      if (merged.length > 1) {
        payload = `{"cmds":[${merged.join(',')}]}`;
      }
    }
    this.postRemoteHarmonyCmd(payload, () => {
      this.remoteHmCmdInFlight = false;
      if (this.remoteHmActive && this.remoteHmCmdQueue.length > 0) {
        this.flushRemoteHarmonyCmdQueue();
      }
    }, 1);
  }

  private flushRemoteHarmonyMove(): void {
    if (!this.remoteHmActive || this.remoteHmMoveInFlight) {
      return;
    }
    const dx: number = Math.round(this.remoteHmMoveDx);
    const dy: number = Math.round(this.remoteHmMoveDy);
    if (dx === 0 && dy === 0) {
      return;
    }
    this.remoteHmMoveDx = 0;
    this.remoteHmMoveDy = 0;
    this.remoteHmMoveInFlight = true;
    const payload: string = JSON.stringify({ type: 'move', dx: dx, dy: dy });
    this.postRemoteHarmonyCmd(payload, () => {
      this.remoteHmMoveInFlight = false;
      if (this.remoteHmActive && (Math.round(this.remoteHmMoveDx) !== 0 || Math.round(this.remoteHmMoveDy) !== 0)) {
        this.flushRemoteHarmonyMove();
      }
    }, 0);
  }

  private forwardToRemoteHarmony(cmdJson: string): void {
    if (!this.remoteHmActive) {
      return;
    }
    if (cmdJson.indexOf('"heartbeat"') >= 0 || cmdJson.indexOf('"files_changed"') >= 0) {
      return;
    }
    if (cmdJson.indexOf('"type":"move"') >= 0 || cmdJson.indexOf('"type": "move"') >= 0) {
      try {
        const parsed: RemoteCmdPayload = JSON.parse(cmdJson) as RemoteCmdPayload;
        if (parsed.type === 'move') {
          const dx: number = typeof parsed.dx === 'number' && Number.isFinite(parsed.dx) ? parsed.dx : 0;
          const dy: number = typeof parsed.dy === 'number' && Number.isFinite(parsed.dy) ? parsed.dy : 0;
          this.remoteHmMoveDx += dx;
          this.remoteHmMoveDy += dy;
          this.flushRemoteHarmonyMove();
          return;
        }
      } catch (_e) {
      }
    }
    this.remoteHmCmdQueue.push(cmdJson);
    if (this.remoteHmCmdQueue.length > 32) {
      this.remoteHmCmdQueue.splice(0, this.remoteHmCmdQueue.length - 32);
    }
    this.flushRemoteHarmonyCmdQueue();
  }

  constructor(pairing: PairingManager, ring: RingManager) {
    this.pairing = pairing;
    this.ring = ring;
    this.pairing.setOnRevoke((_revokedHash?: string) => {
      const toDrop: string[] = [];
      this.ctrlSessions.forEach((sess: CtrlSession, pid: string) => {
        if (sess.token.length === 0 || !this.pairing.verifyToken(sess.token)) {
          toDrop.push(pid);
        }
      });
      for (let i = 0; i < toDrop.length; i++) {
        this.removeCtrlSession(toDrop[i]);
      }
      if (this.activeCtrlPeerId.length > 0 && this.pairing.findPeerById(this.activeCtrlPeerId) === null) {
        this.activeCtrlPeerId = '';
        this.pcCmdQueue = [];
      }
      if (this.pcWaitClient !== null && (this.pcWaitPeerId.length === 0 || this.pairing.findPeerById(this.pcWaitPeerId) === null)) {
        const w: StreamClient = this.pcWaitClient;
        this.pcWaitClient = null;
        this.pcWaitPeerId = '';
        if (this.pcWaitTimer !== -1) {
          clearTimeout(this.pcWaitTimer);
          this.pcWaitTimer = -1;
        }
        this.sendJson(w, 401, '{"ok":false,"error":"revoked"}');
      }
      this.notifyControlState(this.isControlConnected());
    });
  }

  private stopCtrlHeartbeat(): void {
    if (this.ctrlPingTimer !== -1) {
      clearInterval(this.ctrlPingTimer);
      this.ctrlPingTimer = -1;
    }
  }

  private startCtrlHeartbeat(): void {
    if (this.ctrlPingTimer !== -1) {
      return;
    }
    this.ctrlPingTimer = setInterval(() => {
      if (this.ctrlSessions.size === 0) {
        this.stopCtrlHeartbeat();
        return;
      }
      const deadIds: string[] = [];
      this.ctrlSessions.forEach((sess: CtrlSession, pid: string) => {
        try {
          sess.client.send({ data: '{"type":"ping"}\n' }).then(() => {
            sess.pingMissCount = 0;
          }).catch(() => {
            if (this.ctrlSessions.get(pid) === sess) {
              sess.pingMissCount += 1;
              if (sess.pingMissCount >= 2) {
                this.removeCtrlSession(pid);
              }
            }
          });
        } catch (_e) {
          sess.pingMissCount += 1;
          if (sess.pingMissCount >= 2) {
            deadIds.push(pid);
          }
        }
      });
      for (let i = 0; i < deadIds.length; i++) {
        this.removeCtrlSession(deadIds[i]);
      }
    }, 1000);
  }

  private getActiveCtrlSession(): CtrlSession | null {
    if (this.activeCtrlPeerId.length > 0) {
      return this.ctrlSessions.get(this.activeCtrlPeerId) ?? null;
    }
    let first: CtrlSession | null = null;
    this.ctrlSessions.forEach((sess: CtrlSession) => {
      if (first === null) {
        first = sess;
      }
    });
    return first;
  }

  public setActiveCtrlPeer(peerId: string): void {
    const targetId: string = (peerId || '').trim();
    if (targetId === this.activeCtrlPeerId) {
      this.notifyControlState(this.isControlConnected());
      return;
    }
    const prev: CtrlSession | null = this.getActiveCtrlSession();
    if (prev !== null && prev.peerId !== targetId) {
      try {
        prev.client.send({ data: '{"type":"release_all"}\n' }).catch(() => {});
      } catch (_e) {
      }
    }
    this.activeCtrlPeerId = targetId;
    this.discardPendingFastMove();
    this.pcCmdQueue = [];
    const next: CtrlSession | null = this.getActiveCtrlSession();
    if (next !== null) {
      this.flushCtrlQueue();
    }
    const connected: boolean = this.isControlConnected();
    this.notifyControlState(connected);
    if (this.events && this.events.onActiveTargetChange) {
      const peer: PairedPeer | null = this.pairing.findPeerById(targetId);
      const pname: string = next !== null ? next.peerName : (peer !== null ? peer.name : '');
      this.events.onActiveTargetChange(targetId, pname, connected);
    }
  }

  public getActiveCtrlPeerId(): string {
    if (this.activeCtrlPeerId.length > 0) {
      return this.activeCtrlPeerId;
    }
    const active: CtrlSession | null = this.getActiveCtrlSession();
    return active !== null ? active.peerId : '';
  }

  public isPeerConnected(peerId: string): boolean {
    return peerId.length > 0 && this.ctrlSessions.has(peerId);
  }

  public getConnectedPeerIds(): string[] {
    const out: string[] = [];
    this.ctrlSessions.forEach((_sess: CtrlSession, pid: string) => {
      out.push(pid);
    });
    return out;
  }

  public disconnectActiveControl(): void {
    this.stopCtrlHeartbeat();
    this.pcCmdQueue = [];
    const sessions: CtrlSession[] = [];
    this.ctrlSessions.forEach((sess: CtrlSession) => {
      sessions.push(sess);
    });
    this.ctrlSessions.clear();
    for (let i = 0; i < sessions.length; i++) {
      try {
        sessions[i].client.close().catch(() => {});
      } catch (_e) {
      }
    }
    if (this.pcWaitClient !== null) {
      const w: StreamClient = this.pcWaitClient;
      this.pcWaitClient = null;
      this.pcWaitPeerId = '';
      if (this.pcWaitTimer !== -1) {
        clearTimeout(this.pcWaitTimer);
        this.pcWaitTimer = -1;
      }
      this.sendJson(w, 401, '{"ok":false,"error":"revoked"}');
    }
    this.notifyControlState(false);
  }

  public setEvents(events: ServerEvents): void {
    this.events = events;
  }

  public setGeekMode(enabled: boolean): void {
    this.geekMode = enabled;
  }

  public isGeekMode(): boolean {
    return this.geekMode;
  }

  public markFileOrigin(name: string, direction: string): void {
    this.originMap.set(name, direction);
    this.filesSeq += 1;
  }

  public deleteLocalFile(name: string): boolean {
    const safe: string = this.sanitizeFilename(name);
    const full: string = `${this.baseDir}/${safe}`;
    try {
      fileIo.unlinkSync(full);
      this.originMap.delete(safe);
      this.filesSeq += 1;
      if (this.events) {
        this.events.onFileListChange(this.listFiles());
      }
      this.emitLog(`已删除文件: ${safe}`);
      return true;
    } catch (_e) {
      return false;
    }
  }

  public pushPhoneClipboard(text: string): ClipboardSnapshot {
    this.phoneClipboard = {
      text: text,
      updatedAt: Date.now(),
      seq: this.phoneClipboard.seq + 1
    };
    this.emitLog(`剪贴板已推送到电脑 (${text.length} 字)`);
    return this.phoneClipboard;
  }

  private signUdpCommand(sess: CtrlSession, seq: number, cmd: string): string {
    if (sess.udpMacMode === 'hmac256') {
      return hmacSha256Hex(sess.token, `${sess.udpNonce}:${seq}:${cmd}`).substring(0, 32);
    }
    return sha256Hex(`${sess.token}:${sess.udpNonce}:${seq}:${cmd}`).substring(0, 16);
  }

  private sendSignedUdp(sess: CtrlSession, cmd: string): boolean {
    if (!sess.udpVerified || sess.udpTargetPort <= 0 || sess.udpTargetHost.length === 0 ||
      this.udpCtrl === null || sess.token.length === 0 || sess.udpNonce.length === 0) {
      return false;
    }
    sess.udpSeq += 1;
    const seq: number = sess.udpSeq;
    const mac: string = this.signUdpCommand(sess, seq, cmd);
    try {
      this.udpCtrl.send({
        address: { address: sess.udpTargetHost, port: sess.udpTargetPort, family: 1 },
        data: `${seq} ${mac} ${cmd}`
      }).catch(() => {});
      return true;
    } catch (_e) {
      return false;
    }
  }

  private btCmdSender: ((cmdJson: string) => boolean) | null = null;

  public setBtCommandSender(sender: ((cmdJson: string) => boolean) | null): void {
    this.btCmdSender = sender;
  }

  private emitFastMoveNow(dx: number, dy: number, forceTcp: boolean = false): void {
    if (!Number.isFinite(dx) || !Number.isFinite(dy) || (dx === 0 && dy === 0)) {
      return;
    }
    this.lastMoveSendMs = Date.now();
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active === null && !this.remoteHmActive) {
      if (this.btCmdSender !== null) {
        this.btCmdSender(`{"type":"move","dx":${dx},"dy":${dy}}`);
      }
      return;
    }
    if (!forceTcp && active !== null && this.sendSignedUdp(active, `M ${dx} ${dy}`)) {
      return;
    }
    this.enqueuePcCommand(`{"type":"move","dx":${dx},"dy":${dy}}`);
  }

  public discardPendingFastMove(): void {
    if (this.moveFlushTimer !== -1) {
      clearTimeout(this.moveFlushTimer);
      this.moveFlushTimer = -1;
    }
    this.pendingMoveDx = 0;
    this.pendingMoveDy = 0;
  }

  private emitFastScrollNow(delta: number): void {
    if (delta === 0) {
      return;
    }
    this.lastScrollSendMs = Date.now();
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active === null && !this.remoteHmActive) {
      if (this.btCmdSender !== null) {
        this.btCmdSender(`{"type":"scroll","delta":${delta}}`);
      }
      return;
    }
    if (active !== null && this.sendSignedUdp(active, `S ${delta}`)) {
      return;
    }
    this.enqueuePcCommand(`{"type":"scroll","delta":${delta}}`);
  }

  private flushPendingTouchStreams(forceTcpForMove: boolean = false): void {
    if (this.moveFlushTimer !== -1) {
      clearTimeout(this.moveFlushTimer);
      this.moveFlushTimer = -1;
    }
    const mdx: number = Math.round(this.pendingMoveDx);
    const mdy: number = Math.round(this.pendingMoveDy);
    if (mdx !== 0 || mdy !== 0) {
      this.pendingMoveDx = 0;
      this.pendingMoveDy = 0;
      this.emitFastMoveNow(mdx, mdy, forceTcpForMove);
    }
    if (this.scrollFlushTimer !== -1) {
      clearTimeout(this.scrollFlushTimer);
      this.scrollFlushTimer = -1;
    }
    const sd: number = Math.round(this.pendingScrollDelta);
    if (sd !== 0) {
      this.pendingScrollDelta = 0;
      this.emitFastScrollNow(sd);
    }
  }

  public sendFastMove(dx: number, dy: number): void {
    const now: number = Date.now();
    if (this.moveFlushTimer === -1 && (now - this.lastMoveSendMs) >= 8 &&
      this.pendingMoveDx === 0 && this.pendingMoveDy === 0) {
      this.emitFastMoveNow(dx, dy);
      return;
    }
    this.pendingMoveDx += dx;
    this.pendingMoveDy += dy;
    if (this.moveFlushTimer === -1) {
      const waitMs: number = Math.max(2, 8 - (now - this.lastMoveSendMs));
      this.moveFlushTimer = setTimeout(() => {
        this.moveFlushTimer = -1;
        const outDx: number = Math.round(this.pendingMoveDx);
        const outDy: number = Math.round(this.pendingMoveDy);
        this.pendingMoveDx = 0;
        this.pendingMoveDy = 0;
        this.emitFastMoveNow(outDx, outDy);
      }, waitMs);
    }
  }

  public sendFastScroll(delta: number): void {
    const now: number = Date.now();
    if (this.scrollFlushTimer === -1 && (now - this.lastScrollSendMs) >= 8 && this.pendingScrollDelta === 0) {
      this.emitFastScrollNow(delta);
      return;
    }
    this.pendingScrollDelta += delta;
    if (this.scrollFlushTimer === -1) {
      const waitMs: number = Math.max(2, 8 - (now - this.lastScrollSendMs));
      this.scrollFlushTimer = setTimeout(() => {
        this.scrollFlushTimer = -1;
        const outDelta: number = Math.round(this.pendingScrollDelta);
        this.pendingScrollDelta = 0;
        this.emitFastScrollNow(outDelta);
      }, waitMs);
    }
  }

  public sendFastHScroll(delta: number): void {
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active !== null && this.sendSignedUdp(active, `H ${delta}`)) {
      return;
    }
    this.enqueuePcCommand(`{"type":"hscroll","delta":${delta}}`);
  }

  public sendFastZoom(delta: number): void {
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active !== null && this.sendSignedUdp(active, `Z ${delta}`)) {
      return;
    }
    this.enqueuePcCommand(`{"type":"zoom","delta":${delta}}`);
  }

  private isLowPriorityCmd(cmdJson: string): boolean {
    return cmdJson.indexOf('"type":"move"') >= 0 ||
      cmdJson.indexOf('"type":"scroll"') >= 0 ||
      cmdJson.indexOf('"type":"hscroll"') >= 0 ||
      cmdJson.indexOf('"type":"zoom"') >= 0;
  }

  private isReleaseCmd(cmdJson: string): boolean {
    if (cmdJson.indexOf('"release_all"') >= 0 ||
      cmdJson.indexOf('"state":"up"') >= 0 ||
      cmdJson.indexOf('"key_up"') >= 0 ||
      cmdJson.indexOf('"reset":true') >= 0 ||
      cmdJson.indexOf('"disconnect":true') >= 0) {
      return true;
    }
    return /"(?:lt|rt|lx|ly|rx|ry)":0(?:\.0+)?(?=[,}])/.test(cmdJson);
  }

  private notifyControlState(connected: boolean): void {
    if (this.events && this.events.onControlStateChange) {
      this.events.onControlStateChange(connected);
    }
  }

  private removeCtrlSession(peerId: string): void {
    const old: CtrlSession | undefined = this.ctrlSessions.get(peerId);
    if (!old) {
      return;
    }
    this.ctrlSessions.delete(peerId);
    try {
      old.client.close().catch(() => {});
    } catch (_e) {
    }
    if (this.ctrlSessions.size === 0) {
      this.stopCtrlHeartbeat();
    }
    if (this.activeCtrlPeerId === peerId || this.activeCtrlPeerId.length === 0) {
      this.discardPendingFastMove();
      const kept: string[] = [];
      for (let i = 0; i < this.pcCmdQueue.length; i++) {
        if (this.isReleaseCmd(this.pcCmdQueue[i])) {
          kept.push(this.pcCmdQueue[i]);
        }
      }
      this.pcCmdQueue = kept;
    }
    this.notifyControlState(this.isControlConnected());
  }

  private restoreReleaseBatch(batch: string[]): void {
    const releases: string[] = [];
    for (let i = 0; i < batch.length; i++) {
      if (this.isReleaseCmd(batch[i])) {
        releases.push(batch[i]);
      }
    }
    if (releases.length > 0) {
      this.pcCmdQueue = releases.concat(this.pcCmdQueue);
    }
  }

  private flushCtrlQueue(): void {
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active === null || this.pcCmdQueue.length === 0) {
      return;
    }
    const batch: string[] = this.pcCmdQueue.splice(0, this.pcCmdQueue.length);
    const payload: string = batch.join('\n') + '\n';
    try {
      active.client.send({ data: payload }).catch(() => {
        this.restoreReleaseBatch(batch);
        if (this.ctrlSessions.get(active.peerId) === active) {
          this.removeCtrlSession(active.peerId);
        }
      });
    } catch (_e) {
      this.restoreReleaseBatch(batch);
      if (this.ctrlSessions.get(active.peerId) === active) {
        this.removeCtrlSession(active.peerId);
      }
    }
  }

  public isControlConnected(): boolean {
    return this.getActiveCtrlSession() !== null;
  }

  public enqueuePcCommand(cmdJson: string): void {
    if (!this.isLowPriorityCmd(cmdJson)) {
      const isClickOrBtn: boolean = cmdJson.indexOf('"mouse_btn"') >= 0 || cmdJson.indexOf('"click"') >= 0;
      this.flushPendingTouchStreams(isClickOrBtn);
    }
    if (this.remoteHmActive) {
      this.forwardToRemoteHarmony(cmdJson);
      return;
    }
    const active: CtrlSession | null = this.getActiveCtrlSession();
    if (active !== null) {
      try {
        active.client.send({ data: `${cmdJson}\n` }).catch(() => {
          if (this.isReleaseCmd(cmdJson)) {
            this.pcCmdQueue.push(cmdJson);
          }
          if (this.ctrlSessions.get(active.peerId) === active) {
            this.removeCtrlSession(active.peerId);
          }
        });
        return;
      } catch (_e) {
        if (this.isReleaseCmd(cmdJson)) {
          this.pcCmdQueue.push(cmdJson);
        }
        if (this.ctrlSessions.get(active.peerId) === active) {
          this.removeCtrlSession(active.peerId);
        }
      }
    }
    if (this.btCmdSender !== null && this.btCmdSender(cmdJson)) {
      return;
    }
    // Never leak commands into the legacy HTTP fallback queue if user explicitly selected a disconnected target
    if (this.activeCtrlPeerId.length > 0 && this.pcWaitPeerId.length > 0 && this.pcWaitPeerId !== this.activeCtrlPeerId) {
      return;
    }
    this.pcCmdQueue.push(cmdJson);
    if (this.pcCmdQueue.length > 64) {
      let dropped: boolean = false;
      for (let i = 0; i < this.pcCmdQueue.length - 1; i++) {
        if (this.isLowPriorityCmd(this.pcCmdQueue[i])) {
          this.pcCmdQueue.splice(i, 1);
          dropped = true;
          break;
        }
      }
      if (!dropped && this.pcCmdQueue.length > 128) {
        for (let i = 0; i < this.pcCmdQueue.length - 1; i++) {
          if (!this.isReleaseCmd(this.pcCmdQueue[i])) {
            this.pcCmdQueue.splice(i, 1);
            break;
          }
        }
      }
    }
    this.flushPcWaiter();
  }

  public notifyFilesChanged(): void {
    const payload: string = '{"type":"files_changed"}\n';
    if (this.ctrlSessions.size > 0) {
      this.ctrlSessions.forEach((sess: CtrlSession, pid: string) => {
        try {
          sess.client.send({ data: payload }).catch(() => {
            if (this.ctrlSessions.get(pid) === sess) {
              this.removeCtrlSession(pid);
            }
          });
        } catch (_e) {
        }
      });
      return;
    }
    this.enqueuePcCommand('{"type":"files_changed"}');
  }

  private flushPcWaiter(): void {
    if (this.pcWaitClient === null || this.pcCmdQueue.length === 0) {
      return;
    }
    if (this.activeCtrlPeerId.length > 0 && this.pcWaitPeerId.length > 0 && this.pcWaitPeerId !== this.activeCtrlPeerId) {
      return;
    }
    const client: StreamClient = this.pcWaitClient;
    this.pcWaitClient = null;
    this.pcWaitPeerId = '';
    if (this.pcWaitTimer !== -1) {
      clearTimeout(this.pcWaitTimer);
      this.pcWaitTimer = -1;
    }
    const batch: string[] = this.pcCmdQueue.splice(0, this.pcCmdQueue.length);
    this.sendJson(client, 200, `{"ok":true,"commands":[${batch.join(',')}]}`);
  }

  public getFilesDir(): string {
    return this.baseDir;
  }

  public getActiveCtrlToken(): string {
    const active: CtrlSession | null = this.getActiveCtrlSession();
    return active !== null ? active.token : '';
  }

  public getActiveCtrlHost(): string {
    const active: CtrlSession | null = this.getActiveCtrlSession();
    return active !== null ? active.udpTargetHost : '';
  }

  public listFiles(): SharedFileItem[] {
    const items: SharedFileItem[] = [];
    if (this.baseDir.length === 0) {
      return items;
    }
    try {
      const names: string[] = fileIo.listFileSync(this.baseDir);
      for (let i = 0; i < names.length; i++) {
        const name: string = names[i];
        if (name.endsWith('.part') || this.activeUploadNames.has(name)) {
          continue;
        }
        const full: string = `${this.baseDir}/${name}`;
        try {
          const st: fileIo.Stat = fileIo.statSync(full);
          if (st.isFile()) {
            items.push({
              name: name,
              size: st.size,
              mtime: st.mtime * 1000,
              direction: this.originMap.get(name) ?? 'from_phone'
            });
          }
        } catch (_e) {
        }
      }
      items.sort((a: SharedFileItem, b: SharedFileItem) => b.mtime - a.mtime);
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'listFiles error: %{public}s', String(err));
    }
    return items;
  }

  public async start(filesDir: string, deviceName: string, port: number = DEFAULT_HTTP_PORT): Promise<boolean> {
    if (this.server !== null) {
      return true;
    }
    this.baseDir = `${filesDir}/pivotlink_files`;
    this.deviceName = deviceName;
    this.pairing.initStorage(filesDir);
    if (this.events) {
      this.events.onPeerCountChange(this.pairing.getPeers().length);
    }
    try {
      if (!fileIo.accessSync(this.baseDir)) {
        fileIo.mkdirSync(this.baseDir);
      }
    } catch (_e) {
      try {
        fileIo.mkdirSync(this.baseDir);
      } catch (_e2) {
      }
    }

    try {
      const srv: socket.TCPSocketServer = socket.constructTCPSocketServerInstance();
      await srv.listen({ address: '0.0.0.0', port: port, family: 1 });
      srv.on('connect', (client: socket.TCPSocketConnection) => {
        this.handleConnection(new TcpClientWrap(client));
      });
      this.server = srv;
      const tlsOk: boolean = await this.startTlsServers(filesDir);
      if (tlsOk) {
        this.emitLog(`局域网服务已启动 :${port} (TLS 强制 :${this.tlsPort}/:${this.tlsCtrlPort}，明文控制端口已停用)`);
        return true;
      }
      // TLS startup failed: explicitly mark tlsRequired=false (never claim TLS locked) before opening legacy ctrl port
      this.configureTls(0, '', 0);
      this.emitLog('警告：TLS 服务启动失败，已明确宣告 tlsRequired=false');
      const ctrlOk: boolean = await this.startCtrlStreamServer(DEFAULT_CTRL_PORT);
      if (!ctrlOk) {
        try {
          srv.off('connect');
          srv.close().catch(() => {});
        } catch (_ce) {
        }
        this.server = null;
        this.emitLog(`控制通道启动失败 :${DEFAULT_CTRL_PORT}`);
        return false;
      }
      this.emitLog(`局域网服务已启动 :${port} (tlsRequired=false)`);
      return true;
    } catch (err) {
      hilog.error(DOMAIN, TAG, 'LinkServer start failed: %{public}s', String(err));
      this.emitLog(`服务启动失败: ${String(err)}`);
      return false;
    }
  }

  private async startTlsServers(filesDir: string): Promise<boolean> {
    if (this.tlsServer !== null && this.tlsCtrlServer !== null && this.isTlsActive()) {
      return true;
    }
    let httpTls: socket.TLSSocketServer | null = null;
    let ctrlTls: socket.TLSSocketServer | null = null;
    try {
      const bundle: TlsCertBundle | null = await ensureSelfSignedTlsCert(filesDir);
      if (bundle === null || bundle.certSha256.length !== 64) {
        hilog.error(DOMAIN, TAG, 'TLS cert unavailable; tlsRequired=false');
        this.configureTls(0, '', 0);
        return false;
      }
      const secOpts: socket.TLSSecureOptions = {
        key: bundle.keyPem,
        cert: bundle.certPem,
        protocols: [socket.Protocol.TLSv12, socket.Protocol.TLSv13]
      };
      httpTls = socket.constructTLSSocketServerInstance();
      await httpTls.listen({
        address: { address: '0.0.0.0', port: DEFAULT_TLS_HTTP_PORT, family: 1 },
        secureOptions: secOpts
      });
      httpTls.on('connect', (client: socket.TLSSocketConnection) => {
        this.handleConnection(new TlsClientWrap(client));
      });

      ctrlTls = socket.constructTLSSocketServerInstance();
      await ctrlTls.listen({
        address: { address: '0.0.0.0', port: DEFAULT_TLS_CTRL_PORT, family: 1 },
        secureOptions: secOpts
      });
      try {
        await ctrlTls.setExtraOptions({ TCPNoDelay: true });
      } catch (_noDelayErr) {
      }
      ctrlTls.on('connect', (client: socket.TLSSocketConnection) => {
        this.handleCtrlConnection(new TlsClientWrap(client));
      });

      this.tlsServer = httpTls;
      this.tlsCtrlServer = ctrlTls;
      this.configureTls(DEFAULT_TLS_HTTP_PORT, bundle.certSha256, DEFAULT_TLS_CTRL_PORT);
      hilog.info(DOMAIN, TAG, 'TLS LAN servers listening on :%d / :%d', DEFAULT_TLS_HTTP_PORT, DEFAULT_TLS_CTRL_PORT);
      return true;
    } catch (tlsErr) {
      hilog.error(DOMAIN, TAG, 'startTlsServers failed (tlsRequired=false): %{public}s', String(tlsErr));
      if (ctrlTls !== null) {
        try {
          ctrlTls.off('connect');
          ctrlTls.close().catch(() => {});
        } catch (_ce) {
        }
      }
      if (httpTls !== null) {
        try {
          httpTls.off('connect');
          httpTls.close().catch(() => {});
        } catch (_he) {
        }
      }
      this.tlsServer = null;
      this.tlsCtrlServer = null;
      this.configureTls(0, '', 0);
      return false;
    }
  }

  private async startCtrlStreamServer(ctrlPort: number): Promise<boolean> {
    if (this.ctrlServer !== null) {
      return true;
    }
    try {
      const csrv: socket.TCPSocketServer = socket.constructTCPSocketServerInstance();
      await csrv.listen({ address: '0.0.0.0', port: ctrlPort, family: 1 });
      try {
        await csrv.setExtraOptions({ TCPNoDelay: true });
      } catch (_e) {
      }
      csrv.on('connect', (client: socket.TCPSocketConnection) => {
        this.handleCtrlConnection(new TcpClientWrap(client));
      });
      this.ctrlServer = csrv;
      return true;
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'CtrlStreamServer start failed: %{public}s', String(err));
      return false;
    }
  }

  private handleCtrlConnection(client: StreamClient): void {
        if (this.isTlsActive() && !client.isTls) {
          hilog.warn(DOMAIN, TAG, 'Rejected plaintext control connection while TLS is active');
          try {
            client.send({ data: 'ERR TLS_REQUIRED\n' }).finally(() => {
              client.close().catch(() => {});
            });
          } catch (_rejErr) {
            try {
              client.close().catch(() => {});
            } catch (_ce2) {
            }
          }
          return;
        }
        if (this.activeCtrlConns >= LinkServer.MAX_CTRL_CONNS) {
          hilog.warn(DOMAIN, TAG, 'CtrlStreamServer connection cap reached (%d), dropping', this.activeCtrlConns);
          try {
            client.close().catch(() => {});
          } catch (_capErr) {
          }
          return;
        }
        this.activeCtrlConns++;
        let ctrlDropped: boolean = false;
        const releaseCtrlConn = (): void => {
          if (!ctrlDropped) {
            ctrlDropped = true;
            this.activeCtrlConns = Math.max(0, this.activeCtrlConns - 1);
          }
        };
        let authed: boolean = false;
        let authBuf: string = '';
        let ctrlLineBuf: string = '';
        let boundSess: CtrlSession | null = null;
        const authTimer: number = setTimeout(() => {
          if (!authed) {
            releaseCtrlConn();
            try {
              client.close().catch(() => {});
            } catch (_te) {
            }
          }
        }, 10000);
        client.onMessage((info: socket.SocketMessageInfo) => {
          const chunk: string = this.utf8Decoder.decodeToString(new Uint8Array(info.message));
          if (authed) {
            ctrlLineBuf += chunk;
            if (ctrlLineBuf.length > 4096) {
              ctrlLineBuf = ctrlLineBuf.slice(-1024);
            }
            let lnIdx: number = ctrlLineBuf.indexOf('\n');
            while (lnIdx >= 0) {
              const msgLine: string = ctrlLineBuf.substring(0, lnIdx).trim();
              ctrlLineBuf = ctrlLineBuf.substring(lnIdx + 1);
              if (boundSess !== null && this.ctrlSessions.get(boundSess.peerId) === boundSess &&
                boundSess.udpNonce.length > 0 && msgLine === `UDP_OK ${boundSess.udpNonce}`) {
                boundSess.udpVerified = true;
              }
              lnIdx = ctrlLineBuf.indexOf('\n');
            }
            return;
          }
          authBuf += chunk;
          if (authBuf.length > 4096) {
            clearTimeout(authTimer);
            releaseCtrlConn();
            client.close().catch(() => {});
            return;
          }
          const nl: number = authBuf.indexOf('\n');
          if (nl < 0) {
            return;
          }
          clearTimeout(authTimer);
          const line: string = authBuf.substring(0, nl).trim();
          const leftover: string = authBuf.substring(nl + 1);
          let token: string = '';
          let udpSpec: string = '';
          let udpNonce: string = '';
          let udpMacSpec: string = '';
          if (line.startsWith('AUTH ')) {
            const parts: string[] = line.substring(5).trim().split(' ');
            token = parts.length > 0 ? parts[0].trim() : '';
            for (let i = 1; i < parts.length; i++) {
              if (parts[i].startsWith('UDP=')) {
                udpSpec = parts[i].substring(4).trim();
              } else if (parts[i].startsWith('NONCE=')) {
                udpNonce = parts[i].substring(6).trim();
              } else if (parts[i].startsWith('MAC=')) {
                udpMacSpec = parts[i].substring(4).trim().toLowerCase();
              }
            }
          }
          const peer: PairedPeer | null = token.length > 0 ? this.pairing.findPeerByToken(token) : null;
          if (peer !== null) {
            authed = true;
            if (leftover.length > 0) {
              ctrlLineBuf = leftover;
            }
            const existing: CtrlSession | undefined = this.ctrlSessions.get(peer.id);
            if (existing && existing.client !== client) {
              try {
                existing.client.close().catch(() => {});
              } catch (_e) {
              }
            }
            const sess: CtrlSession = {
              peerId: peer.id,
              peerName: peer.name || 'Device',
              token: token,
              client: client,
              udpTargetHost: '',
              udpTargetPort: 0,
              udpTokenPrefix: '',
              udpNonce: '',
              udpSeq: 0,
              udpVerified: false,
              udpMacMode: udpMacSpec === 'hmac256' ? 'hmac256' : 'sha256_legacy',
              pingMissCount: 0
            };
            boundSess = sess;
            this.ctrlSessions.set(peer.id, sess);
            if (this.activeCtrlPeerId.length === 0) {
              this.activeCtrlPeerId = peer.id;
            }
            this.configureUdpFastPath(sess, udpSpec, udpNonce);
            if (ctrlLineBuf.length > 0) {
              let lnIdx: number = ctrlLineBuf.indexOf('\n');
              while (lnIdx >= 0) {
                const msgLine: string = ctrlLineBuf.substring(0, lnIdx).trim();
                ctrlLineBuf = ctrlLineBuf.substring(lnIdx + 1);
                if (this.ctrlSessions.get(sess.peerId) === sess && sess.udpNonce.length > 0 &&
                  msgLine === `UDP_OK ${sess.udpNonce}`) {
                  sess.udpVerified = true;
                }
                lnIdx = ctrlLineBuf.indexOf('\n');
              }
            }
            this.notifyControlState(this.isControlConnected());
            this.startCtrlHeartbeat();
            client.send({ data: 'OK\n' }).then(() => {
              if (this.activeCtrlPeerId === sess.peerId) {
                this.flushCtrlQueue();
              }
            }).catch(() => {
              if (this.ctrlSessions.get(sess.peerId) === sess) {
                this.removeCtrlSession(sess.peerId);
              }
            });
          } else {
            releaseCtrlConn();
            client.send({ data: 'ERR\n' }).finally(() => {
              client.close().catch(() => {});
            });
          }
        });
        client.onClose(() => {
          releaseCtrlConn();
          clearTimeout(authTimer);
          if (boundSess !== null && this.ctrlSessions.get(boundSess.peerId) === boundSess) {
            this.removeCtrlSession(boundSess.peerId);
          }
        });
        client.onError(() => {
          releaseCtrlConn();
          clearTimeout(authTimer);
          if (boundSess !== null && this.ctrlSessions.get(boundSess.peerId) === boundSess) {
            this.removeCtrlSession(boundSess.peerId);
          }
        });
  }

  private sendUdpProbe(sess: CtrlSession): void {
    if (this.udpCtrl === null || sess.udpTargetPort <= 0 || sess.udpTargetHost.length === 0 ||
      sess.udpNonce.length === 0 || sess.token.length === 0) {
      return;
    }
    const probeCmd: string = `P ${sess.udpNonce}`;
    const mac: string = this.signUdpCommand(sess, 0, probeCmd);
    try {
      this.udpCtrl.send({
        address: { address: sess.udpTargetHost, port: sess.udpTargetPort, family: 1 },
        data: `0 ${mac} ${probeCmd}`
      }).catch(() => {});
    } catch (_e) {
    }
  }

  private isPrivateIpv4(ip: string): boolean {
    const parts: string[] = ip.split('.');
    if (parts.length !== 4) {
      return false;
    }
    const nums: number[] = [];
    for (let i = 0; i < 4; i++) {
      if (!/^\d{1,3}$/.test(parts[i])) {
        return false;
      }
      const n: number = parseInt(parts[i], 10);
      if (isNaN(n) || n < 0 || n > 255) {
        return false;
      }
      nums.push(n);
    }
    if (nums[0] === 10 || nums[0] === 127) {
      return true;
    }
    if (nums[0] === 192 && nums[1] === 168) {
      return true;
    }
    if (nums[0] === 172 && nums[1] >= 16 && nums[1] <= 31) {
      return true;
    }
    if (nums[0] === 169 && nums[1] === 254) {
      return true;
    }
    return false;
  }

  private configureUdpFastPath(sess: CtrlSession, udpSpec: string, nonce: string): void {
    sess.udpVerified = false;
    sess.udpNonce = '';
    if (udpSpec.length === 0 || udpSpec === 'OFF' || nonce.length < 8) {
      sess.udpTargetHost = '';
      sess.udpTargetPort = 0;
      sess.udpTokenPrefix = '';
      return;
    }
    const colon: number = udpSpec.lastIndexOf(':');
    if (colon <= 0) {
      sess.udpTargetHost = '';
      sess.udpTargetPort = 0;
      return;
    }
    const host: string = udpSpec.substring(0, colon).trim();
    const port: number = parseInt(udpSpec.substring(colon + 1).trim(), 10);
    if (!this.isPrivateIpv4(host) || isNaN(port) || port < 1 || port > 65535) {
      sess.udpTargetHost = '';
      sess.udpTargetPort = 0;
      return;
    }
    sess.udpTargetHost = host;
    sess.udpTargetPort = port;
    sess.udpTokenPrefix = sess.token.substring(0, 8);
    sess.udpNonce = nonce;
    sess.udpSeq = 0;
    if (this.udpCtrl === null) {
      try {
        const u: socket.UDPSocket = socket.constructUDPSocketInstance();
        u.bind({ address: '0.0.0.0', port: 0, family: 1 }).then(() => {
          this.sendUdpProbe(sess);
          setTimeout(() => { this.sendUdpProbe(sess); }, 180);
        }).catch(() => {});
        this.udpCtrl = u;
      } catch (_e) {
      }
    } else {
      this.sendUdpProbe(sess);
      setTimeout(() => { this.sendUdpProbe(sess); }, 180);
    }
  }

  public stop(): void {
    this.stopCtrlHeartbeat();
    if (this.moveFlushTimer !== -1) {
      clearTimeout(this.moveFlushTimer);
      this.moveFlushTimer = -1;
    }
    if (this.scrollFlushTimer !== -1) {
      clearTimeout(this.scrollFlushTimer);
      this.scrollFlushTimer = -1;
    }
    this.pendingMoveDx = 0;
    this.pendingMoveDy = 0;
    this.pendingScrollDelta = 0;
    this.remoteHmCmdQueue = [];
    this.remoteHmCmdInFlight = false;
    if (this.udpCtrl !== null) {
      try {
        this.udpCtrl.close();
      } catch (_e) {
      }
      this.udpCtrl = null;
    }
    if (this.pcWaitTimer !== -1) {
      clearTimeout(this.pcWaitTimer);
      this.pcWaitTimer = -1;
    }
    if (this.pcWaitClient !== null) {
      try {
        this.pcWaitClient.close();
      } catch (_e) {
      }
      this.pcWaitClient = null;
      this.pcWaitPeerId = '';
    }
    this.ctrlSessions.forEach((sess: CtrlSession) => {
      try {
        sess.client.close();
      } catch (_e) {
      }
    });
    this.ctrlSessions.clear();
    if (this.tlsCtrlServer !== null) {
      try {
        this.tlsCtrlServer.off('connect');
        this.tlsCtrlServer.close().catch(() => {});
      } catch (_e) {
      }
      this.tlsCtrlServer = null;
    }
    if (this.tlsServer !== null) {
      try {
        this.tlsServer.off('connect');
        this.tlsServer.close().catch(() => {});
      } catch (_e) {
      }
      this.tlsServer = null;
    }
    this.configureTls(0, '');
    if (this.ctrlServer !== null) {
      try {
        this.ctrlServer.off('connect');
        this.ctrlServer.close().catch(() => {});
      } catch (_e) {
      }
      this.ctrlServer = null;
    }
    if (this.server !== null) {
      try {
        this.server.off('connect');
        this.server.close().catch(() => {});
      } catch (_e) {
      }
      this.server = null;
    }
    this.pcCmdQueue = [];
    this.originMap.clear();
    this.notifyControlState(false);
  }

  private getBatteryLevel(): number {
    try {
      return batteryInfo.batterySOC;
    } catch (_e) {
      return -1;
    }
  }

  private isCharging(): boolean {
    try {
      return batteryInfo.chargingStatus === batteryInfo.BatteryChargeState.ENABLE ||
        batteryInfo.chargingStatus === batteryInfo.BatteryChargeState.FULL;
    } catch (_e) {
      return false;
    }
  }

  private handleConnection(client: StreamClient): void {
    if (this.activeConns >= LinkServer.MAX_ACTIVE_CONNS) {
      hilog.warn(DOMAIN, TAG, 'LinkServer connection cap reached (%d), dropping', this.activeConns);
      try {
        client.close().catch(() => {});
      } catch (_capErr) {
      }
      return;
    }
    this.activeConns++;
    let connReleased: boolean = false;
    const releaseConn = (): void => {
      if (!connReleased) {
        connReleased = true;
        this.activeConns = Math.max(0, this.activeConns - 1);
      }
    };
    const st: ConnState = {
      headerDone: false,
      method: '',
      path: '',
      query: '',
      headers: new Map<string, string>(),
      contentLength: 0,
      receivedBodyBytes: 0,
      headerBuf: new Uint8Array(0),
      bodyChunks: [],
      isStreamingUpload: false,
      uploadFd: -1,
      uploadPath: '',
      uploadPartPath: '',
      uploadFilename: '',
      closed: false,
      idleTimer: -1
    };

    const resetIdleTimer = (): void => {
      if (st.idleTimer !== -1) {
        clearTimeout(st.idleTimer);
        st.idleTimer = -1;
      }
      if (st.closed || st.path === '/api/pc_control/wait') {
        return;
      }
      st.idleTimer = setTimeout(() => {
        st.idleTimer = -1;
        if (!st.closed && st.path !== '/api/pc_control/wait') {
          st.closed = true;
          releaseConn();
          this.cleanupUpload(st, false);
          try {
            client.close().catch(() => {});
          } catch (_e) {
          }
        }
      }, 20000);
    };
    resetIdleTimer();

    client.onMessage((info: socket.SocketMessageInfo) => {
      if (st.closed) {
        return;
      }
      resetIdleTimer();
      try {
        const chunk: Uint8Array = new Uint8Array(info.message);
        this.onData(client, st, chunk);
      } catch (_err) {
        this.cleanupUpload(st, false);
        this.sendJson(client, 400, '{"ok":false,"error":"bad request"}');
        st.closed = true;
        releaseConn();
      }
    });

    const onDrop = (): void => {
      releaseConn();
      if (st.idleTimer !== -1) {
        clearTimeout(st.idleTimer);
        st.idleTimer = -1;
      }
      this.cleanupUpload(st, false);
      if (this.pcWaitClient === client) {
        this.pcWaitClient = null;
        this.pcWaitPeerId = '';
        if (this.pcWaitTimer !== -1) {
          clearTimeout(this.pcWaitTimer);
          this.pcWaitTimer = -1;
        }
      }
      st.closed = true;
    };
    client.onClose(onDrop);
    client.onError(onDrop);
  }

  private onData(client: StreamClient, st: ConnState, chunk: Uint8Array): void {
    if (!st.headerDone) {
      st.headerBuf = this.concatBytes(st.headerBuf, chunk);
      const sep: number = this.findHeaderEnd(st.headerBuf);
      if (sep < 0) {
        if (st.headerBuf.length > 32768) {
          this.sendJson(client, 431, '{"ok":false,"error":"headers too large"}');
          st.closed = true;
        }
        return;
      }

      const headerBytes: Uint8Array = st.headerBuf.slice(0, sep);
      const remainder: Uint8Array = st.headerBuf.slice(sep + 4);
      st.headerBuf = new Uint8Array(0);
      st.headerDone = true;

      const headerText: string = this.utf8Decoder.decodeToString(headerBytes);
      const lines: string[] = headerText.split('\r\n');
      if (lines.length === 0) {
        this.sendJson(client, 400, '{"ok":false,"error":"bad request"}');
        st.closed = true;
        return;
      }
      const reqParts: string[] = lines[0].split(' ');
      st.method = reqParts.length > 0 ? reqParts[0].toUpperCase() : 'GET';
      const rawTarget: string = reqParts.length > 1 ? reqParts[1] : '/';
      const qIdx: number = rawTarget.indexOf('?');
      if (qIdx >= 0) {
        st.path = rawTarget.substring(0, qIdx);
        st.query = rawTarget.substring(qIdx + 1);
      } else {
        st.path = rawTarget;
        st.query = '';
      }

      for (let i = 1; i < lines.length; i++) {
        const colon: number = lines[i].indexOf(':');
        if (colon > 0) {
          const k: string = lines[i].substring(0, colon).trim().toLowerCase();
          const v: string = lines[i].substring(colon + 1).trim();
          if (k === 'content-length' && st.headers.has(k)) {
            this.sendJson(client, 400, '{"ok":false,"error":"duplicate content-length"}');
            st.closed = true;
            return;
          }
          st.headers.set(k, v);
        }
      }

      const teHdr: string = (st.headers.get('transfer-encoding') ?? '').toLowerCase();
      if (teHdr.indexOf('chunked') >= 0) {
        this.sendJson(client, 411, '{"ok":false,"error":"chunked transfer-encoding not supported"}');
        st.closed = true;
        return;
      }

      const rawCl: string | undefined = st.headers.get('content-length');
      if (st.method === 'POST' && st.path === '/api/files/upload' && (rawCl === undefined || rawCl.trim().length === 0)) {
        this.sendJson(client, 411, '{"ok":false,"error":"length required"}');
        st.closed = true;
        return;
      }
      const clTrim: string = (rawCl ?? '0').trim();
      const parsedCl: number = /^\d+$/.test(clTrim) ? parseInt(clTrim, 10) : -1;
      if (isNaN(parsedCl) || parsedCl < 0) {
        this.sendJson(client, 400, '{"ok":false,"error":"invalid content-length"}');
        st.closed = true;
        return;
      }
      st.contentLength = parsedCl;

      if (st.method === 'POST' && st.path === '/api/files/upload') {
        if (this.isTlsActive() && !client.isTls) {
          this.sendJson(client, 426, JSON.stringify({
            ok: false,
            error: 'tls_required',
            tlsPort: this.tlsPort,
            tlsCtrlPort: this.tlsCtrlPort,
            tlsCertSha256: this.tlsCertSha256,
            tlsRequired: true
          }));
          st.closed = true;
          return;
        }
        if (!this.isAuthorized(st)) {
          this.sendJson(client, 401, '{"ok":false,"error":"unauthorized"}');
          st.closed = true;
          return;
        }
        const MAX_UPLOAD_BYTES: number = 5 * 1024 * 1024 * 1024;
        if (st.contentLength > MAX_UPLOAD_BYTES) {
          this.sendJson(client, 413, '{"ok":false,"error":"file too large"}');
          st.closed = true;
          return;
        }
        const rawName: string = st.headers.get('x-filename') ?? `file_${Date.now()}.bin`;
        const safeName: string = this.uniqueFilename(this.sanitizeFilename(this.safeDecodeURIComponent(rawName)));
        const dest: string = `${this.baseDir}/${safeName}`;
        const partDest: string = `${dest}.part`;
        this.activeUploadNames.add(safeName);
        try {
          const f: fileIo.File = fileIo.openSync(
            partDest,
            fileIo.OpenMode.CREATE | fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC
          );
          st.isStreamingUpload = true;
          st.uploadFd = f.fd;
          st.uploadPath = dest;
          st.uploadPartPath = partDest;
          st.uploadFilename = safeName;
        } catch (err) {
          this.activeUploadNames.delete(safeName);
          this.sendJson(client, 500, JSON.stringify({ ok: false, error: `open failed: ${String(err)}` }));
          st.closed = true;
          return;
        }
      }

      if (remainder.length > 0) {
        this.consumeBody(client, st, remainder);
      } else if (st.contentLength === 0) {
        this.finishRequest(client, st);
      }
      return;
    }

    this.consumeBody(client, st, chunk);
  }

  private consumeBody(client: StreamClient, st: ConnState, chunk: Uint8Array): void {
    const remaining: number = st.contentLength - st.receivedBodyBytes;
    const slice: Uint8Array = chunk.length > remaining ? chunk.slice(0, remaining) : chunk;
    if (st.isStreamingUpload && st.uploadFd >= 0) {
      try {
        fileIo.writeSync(st.uploadFd, slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength));
      } catch (err) {
        this.cleanupUpload(st, false);
        this.sendJson(client, 500, JSON.stringify({ ok: false, error: `write failed: ${String(err)}` }));
        st.closed = true;
        return;
      }
    } else {
      if (st.receivedBodyBytes + slice.length > 2 * 1024 * 1024) {
        this.sendJson(client, 413, '{"ok":false,"error":"payload too large"}');
        st.closed = true;
        return;
      }
      st.bodyChunks.push(slice);
    }

    st.receivedBodyBytes += slice.length;
    if (st.receivedBodyBytes >= st.contentLength) {
      this.finishRequest(client, st);
    }
  }

  private finishRequest(client: StreamClient, st: ConnState): void {
    if (st.closed) {
      return;
    }
    if (st.method === 'OPTIONS') {
      this.sendJson(client, 200, '{"ok":true}');
      st.closed = true;
      return;
    }

    if (st.isStreamingUpload) {
      const savedOk: boolean = this.cleanupUpload(st, true);
      if (!savedOk) {
        this.sendJson(client, 500, '{"ok":false,"error":"save_failed"}');
        st.closed = true;
        return;
      }
      if (this.originMap.size > 500) {
        this.originMap.clear();
      }
      this.originMap.set(st.uploadFilename, 'from_pc');
      this.emitLog(`收到电脑文件: ${st.uploadFilename} (${st.receivedBodyBytes} B)`);
      if (this.events) {
        this.events.onFileListChange(this.listFiles());
      }
      this.sendJson(client, 200, JSON.stringify({
        ok: true,
        name: st.uploadFilename,
        size: st.receivedBodyBytes
      }));
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/info') {
      if (!this.isAuthorized(st)) {
        const unauthInfo: Record<string, Object> = {
          'ok': true,
          'service': 'pivotlink',
          'version': '2.2.4'
        };
        if (this.isTlsActive()) {
          unauthInfo['tlsPort'] = this.tlsPort;
          unauthInfo['tlsCtrlPort'] = this.tlsCtrlPort;
          unauthInfo['tlsCertSha256'] = this.tlsCertSha256;
          unauthInfo['tlsRequired'] = true;
        } else {
          unauthInfo['tlsRequired'] = false;
        }
        this.sendJson(client, 200, JSON.stringify(unauthInfo));
        st.closed = true;
        return;
      }
      if (this.isTlsActive() && !client.isTls) {
        this.sendJson(client, 200, JSON.stringify({
          ok: true,
          service: 'pivotlink',
          version: '2.2.4',
          tlsPort: this.tlsPort,
          tlsCtrlPort: this.tlsCtrlPort,
          tlsCertSha256: this.tlsCertSha256,
          tlsRequired: true
        }));
        st.closed = true;
        return;
      }
      const authInfo: Record<string, Object> = {
        'ok': true,
        'service': 'pivotlink',
        'version': '2.2.4',
        'device': this.deviceName,
        'battery': this.getBatteryLevel(),
        'charging': this.isCharging(),
        'geekMode': this.geekMode,
        'pairedCount': this.pairing.getPeers().length,
        'ringing': this.ring.isRinging(),
        'ringSilentDefault': this.ring.getDefaultSilent(),
        'uinputReady': this.uinput !== null ? this.uinput.isConnected() : false
      };
      if (this.isTlsActive()) {
        authInfo['tlsPort'] = this.tlsPort;
        authInfo['tlsCtrlPort'] = this.tlsCtrlPort;
        authInfo['tlsCertSha256'] = this.tlsCertSha256;
        authInfo['tlsRequired'] = true;
      } else {
        authInfo['tlsRequired'] = false;
      }
      this.sendJson(client, 200, JSON.stringify(authInfo));
      st.closed = true;
      return;
    }

    if (st.method === 'POST' && st.path === '/api/pair') {
      const bodyStr: string = this.decodeBody(st.bodyChunks);
      let req: PairRequest = {};
      try {
        req = JSON.parse(bodyStr) as PairRequest;
      } catch (_e) {
      }
      const pinVal: string = (typeof req.pin === 'string') ? req.pin : '';
      const nameVal: string = (typeof req.name === 'string') ? req.name : 'Desktop';
      st.closed = true;
      const runPair = (remoteIp: string): void => {
        const pairRes = this.pairing.pairWithPinEx(pinVal, nameVal, remoteIp);
        const peer: PairedPeer | null = pairRes.peer;
        if (pairRes.locked) {
          this.sendJson(client, 429, JSON.stringify({
            ok: false,
            error: 'too many failed attempts',
            retryAfter: pairRes.retryAfter
          }));
        } else if (peer === null) {
          this.sendJson(client, 403, '{"ok":false,"error":"invalid pin"}');
        } else {
          this.emitLog(`新设备已配对: ${peer.name}`);
          this.setActiveCtrlPeer(peer.id);
          if (this.events) {
            this.events.onPeerCountChange(this.pairing.getPeers().length);
          }
          if (this.isTlsActive()) {
            this.sendJson(client, 200, JSON.stringify({
              ok: true,
              token: peer.token,
              device: this.deviceName,
              tlsPort: this.tlsPort,
              tlsCtrlPort: this.tlsCtrlPort,
              tlsCertSha256: this.tlsCertSha256,
              tlsRequired: true
            }));
          } else {
            this.sendJson(client, 200, JSON.stringify({
              ok: true,
              token: peer.token,
              device: this.deviceName,
              tlsRequired: false
            }));
          }
        }
      };
      client.getRemoteAddress().then((addr: socket.NetAddress) => {
        const ip: string = (addr && addr.address) ? (String(addr.address).trim() || 'global') : 'global';
        runPair(ip);
      }).catch(() => {
        runPair('global');
      });
      return;
    }

    if (this.isTlsActive() && !client.isTls) {
      this.sendJson(client, 426, JSON.stringify({
        ok: false,
        error: 'tls_required',
        tlsPort: this.tlsPort,
        tlsCtrlPort: this.tlsCtrlPort,
        tlsCertSha256: this.tlsCertSha256,
        tlsRequired: true
      }));
      st.closed = true;
      return;
    }

    if (!this.isAuthorized(st)) {
      this.sendJson(client, 401, '{"ok":false,"error":"unauthorized"}');
      st.closed = true;
      return;
    }

    if (st.method === 'POST' && st.path === '/api/clipboard') {
      const bodyStr: string = this.decodeBody(st.bodyChunks);
      let req: ClipboardRequest = {};
      try {
        req = JSON.parse(bodyStr) as ClipboardRequest;
      } catch (_e) {
      }
      const text: string = req.text ?? '';
      try {
        const data: pasteboard.PasteData = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, text);
        const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
        pb.setDataSync(data);
        this.emitLog(`已同步电脑剪贴板 (${text.length} 字)`);
        if (this.events) {
          this.events.onClipboardReceived(text);
        }
        this.sendJson(client, 200, JSON.stringify({ ok: true, length: text.length }));
      } catch (err) {
        this.sendJson(client, 500, JSON.stringify({ ok: false, error: String(err) }));
      }
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/pc_control/wait') {
      const reqTok: string = this.extractAuthToken(st);
      const reqPeer: PairedPeer | null = this.pairing.findPeerByToken(reqTok);
      const reqPeerId: string = reqPeer !== null ? reqPeer.id : '';
      const isTarget: boolean = this.activeCtrlPeerId.length === 0 || reqPeerId === this.activeCtrlPeerId;
      if (isTarget && this.pcCmdQueue.length > 0) {
        const batch: string[] = this.pcCmdQueue.splice(0, this.pcCmdQueue.length);
        this.sendJson(client, 200, `{"ok":true,"commands":[${batch.join(',')}]}`);
        st.closed = true;
        return;
      }
      if (this.pcWaitClient !== null) {
        const prev: StreamClient = this.pcWaitClient;
        this.pcWaitClient = null;
        this.pcWaitPeerId = '';
        if (this.pcWaitTimer !== -1) {
          clearTimeout(this.pcWaitTimer);
          this.pcWaitTimer = -1;
        }
        this.sendJson(prev, 200, '{"ok":true,"commands":[]}');
      }
      this.pcWaitClient = client;
      this.pcWaitPeerId = reqPeerId;
      this.pcWaitTimer = setTimeout(() => {
        if (this.pcWaitClient === client) {
          this.pcWaitClient = null;
          this.pcWaitPeerId = '';
          this.pcWaitTimer = -1;
          this.sendJson(client, 200, '{"ok":true,"commands":[]}');
        }
      }, 8000);
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/clipboard/latest') {
      this.sendJson(client, 200, JSON.stringify({
        ok: true,
        text: this.phoneClipboard.text,
        updatedAt: this.phoneClipboard.updatedAt,
        seq: this.phoneClipboard.seq,
        filesSeq: this.filesSeq,
        battery: this.getBatteryLevel(),
        charging: this.isCharging()
      }));
      st.closed = true;
      return;
    }

    if (st.method === 'POST' && st.path === '/api/ring') {
      const bodyStr: string = this.decodeBody(st.bodyChunks);
      let req: RingRequest | null = null;
      try {
        const parsed: Object = JSON.parse(bodyStr) as Object;
        if (parsed !== null && typeof parsed === 'object') {
          req = parsed as RingRequest;
        }
      } catch (_e) {
        req = null;
      }
      if (req === null || (req.action !== 'start' && req.action !== 'stop')) {
        this.sendJson(client, 400, '{"ok":false,"error":"invalid ring request"}');
        st.closed = true;
        return;
      }
      if (req.action === 'stop') {
        this.ring.stopRing();
        this.emitLog('查找提醒已停止');
      } else {
        const dur: number = (typeof req.duration === 'number' && Number.isFinite(req.duration)) ? req.duration : 25;
        const useSilent: boolean = (typeof req.silent === 'boolean') ? req.silent : this.ring.getDefaultSilent();
        this.ring.startRing(dur, useSilent);
        this.emitLog(useSilent ? '远程触发了静音震动查找' : '远程触发了声音+震动响铃查找');
      }
      this.sendJson(client, 200, JSON.stringify({
        ok: true,
        ringing: this.ring.isRinging(),
        silent: this.ring.isSilent()
      }));
      st.closed = true;
      return;
    }

    if (st.method === 'POST' && st.path === '/api/cmd') {
      if (this.uinput === null || !this.uinput.isConnected()) {
        this.sendJson(client, 503, JSON.stringify({
          ok: false,
          code: 'uinput_not_ready',
          error: '鸿蒙电脑未连接本机无线调试（请先在鸿蒙电脑端开启开发者模式与无线调试并点击连接）'
        }));
        st.closed = true;
        return;
      }
      const bodyStr: string = this.decodeBody(st.bodyChunks);
      const batchCmds: RemoteCmdPayload[] = [];
      let payload: RemoteCmdPayload | null = null;
      try {
        const parsed: Object = JSON.parse(bodyStr) as Object;
        if (parsed !== null && typeof parsed === 'object') {
          const obj = parsed as Record<string, Object>;
          if (Array.isArray(obj['cmds'])) {
            const rawList = obj['cmds'] as Object[];
            const limit: number = Math.min(rawList.length, 16);
            for (let i = 0; i < limit; i++) {
              const item = rawList[i];
              if (item !== null && typeof item === 'object') {
                const candidate = item as RemoteCmdPayload;
                if (typeof candidate.type === 'string' && candidate.type.length > 0) {
                  batchCmds.push(candidate);
                }
              }
            }
          } else {
            payload = parsed as RemoteCmdPayload;
          }
        }
      } catch (_e) {
        payload = null;
      }
      if (batchCmds.length > 0) {
        const runBatch = async (): Promise<boolean> => {
          const injector = this.uinput;
          if (!injector) {
            return false;
          }
          let allOk: boolean = true;
          for (let i = 0; i < batchCmds.length; i++) {
            const ok = await injector.dispatchCommand(batchCmds[i]);
            if (!ok) {
              allOk = false;
            }
          }
          return allOk;
        };
        runBatch().then((ok: boolean) => {
          this.sendJson(client, ok ? 200 : 500, JSON.stringify({ ok: ok, count: batchCmds.length }));
        }).catch(() => {
          this.sendJson(client, 500, '{"ok":false,"error":"uinput batch exec failed"}');
        });
        st.closed = true;
        return;
      }
      if (payload === null || typeof payload.type !== 'string' || payload.type.length === 0) {
        this.sendJson(client, 400, '{"ok":false,"error":"invalid cmd"}');
        st.closed = true;
        return;
      }
      const targetCmd: RemoteCmdPayload = payload;
      this.uinput.dispatchCommand(targetCmd).then((ok: boolean) => {
        this.sendJson(client, ok ? 200 : 500, JSON.stringify({ ok: ok }));
      }).catch(() => {
        this.sendJson(client, 500, '{"ok":false,"error":"uinput exec failed"}');
      });
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/files/list') {
      this.sendJson(client, 200, JSON.stringify({ ok: true, files: this.listFiles() }));
      st.closed = true;
      return;
    }

    if (st.method === 'POST' && st.path === '/api/files/delete') {
      const bodyStr: string = this.decodeBody(st.bodyChunks);
      let req: DeleteFileRequest = {};
      try {
        req = JSON.parse(bodyStr) as DeleteFileRequest;
      } catch (_e) {
      }
      const ok: boolean = this.deleteLocalFile(req.name ?? '');
      this.sendJson(client, ok ? 200 : 404, JSON.stringify({ ok: ok }));
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/files/download') {
      const name: string = this.sanitizeFilename(this.getQueryParam(st.query, 'name'));
      if (name.toLowerCase().endsWith('.part') || this.activeUploadNames.has(name)) {
        this.sendJson(client, 404, '{"ok":false,"error":"file unavailable"}');
        st.closed = true;
        return;
      }
      const full: string = `${this.baseDir}/${name}`;
      this.sendFile(client, full, name);
      st.closed = true;
      return;
    }

    if (st.method === 'GET' && st.path === '/api/media/list') {
      if (!this.geekMode) {
        this.sendJson(client, 403, JSON.stringify({
          ok: false,
          code: 'geek_mode_required',
          error: '请在手机端开启「极客增强模式」以启用无感相册增量同步'
        }));
      } else {
        this.sendJson(client, 200, JSON.stringify({
          ok: true,
          geekMode: true,
          items: []
        }));
      }
      st.closed = true;
      return;
    }

    this.sendJson(client, 404, '{"ok":false,"error":"not found"}');
    st.closed = true;
  }

  private sendFile(client: StreamClient, fullPath: string, name: string): void {
    try {
      const st: fileIo.Stat = fileIo.statSync(fullPath);
      if (!st.isFile()) {
        this.sendJson(client, 404, '{"ok":false,"error":"not a file"}');
        return;
      }
      const size: number = st.size;
      const asciiFallback: string = name.replace(/[^A-Za-z0-9._-]/g, '_') || 'download.bin';
      const encodedName: string = encodeURIComponent(name)
        .replace(/[!'()*]/g, (c: string) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
      const head: string =
        `HTTP/1.1 200 OK\r\n` +
        `Content-Type: application/octet-stream\r\n` +
        `Content-Disposition: attachment; filename="${asciiFallback}"; filename*=UTF-8''${encodedName}\r\n` +
        `Content-Length: ${size}\r\n` +
        `Connection: close\r\n\r\n`;
      const f: fileIo.File = fileIo.openSync(fullPath, fileIo.OpenMode.READ_ONLY);
      client.send({ data: head }).then(async () => {
        try {
          const buf: ArrayBuffer = new ArrayBuffer(65536);
          let offset: number = 0;
          while (offset < size) {
            const readLen: number = fileIo.readSync(f.fd, buf, { offset: offset });
            if (readLen <= 0) {
              break;
            }
            await client.send({ data: buf.slice(0, readLen) });
            offset += readLen;
          }
        } finally {
          fileIo.closeSync(f.fd);
          client.close().catch(() => {});
        }
      }).catch(() => {
        try {
          fileIo.closeSync(f.fd);
        } catch (_e) {
        }
        client.close().catch(() => {});
      });
    } catch (_err) {
      this.sendJson(client, 404, '{"ok":false,"error":"file not found"}');
    }
  }

  private sendJson(client: StreamClient, status: number, body: string): void {
    const bodyBytes: Uint8Array = this.utf8Encoder.encodeInto(body);
    let reason: string = 'Error';
    if (status === 200) {
      reason = 'OK';
    } else if (status === 400) {
      reason = 'Bad Request';
    } else if (status === 401) {
      reason = 'Unauthorized';
    } else if (status === 403) {
      reason = 'Forbidden';
    } else if (status === 404) {
      reason = 'Not Found';
    } else if (status === 411) {
      reason = 'Length Required';
    } else if (status === 413) {
      reason = 'Payload Too Large';
    } else if (status === 426) {
      reason = 'Upgrade Required';
    } else if (status === 429) {
      reason = 'Too Many Requests';
    } else if (status === 431) {
      reason = 'Request Header Fields Too Large';
    } else if (status === 500) {
      reason = 'Internal Server Error';
    } else if (status === 503) {
      reason = 'Service Unavailable';
    }
    const resp: string =
      `HTTP/1.1 ${status} ${reason}\r\n` +
      `Content-Type: application/json; charset=utf-8\r\n` +
      `Content-Length: ${bodyBytes.length}\r\n` +
      `Connection: close\r\n\r\n` +
      body;
    client.send({ data: resp }).then(() => {
      client.close().catch(() => {});
    }).catch(() => {
      client.close().catch(() => {});
    });
  }

  private extractAuthToken(st: ConnState): string {
    return st.headers.get('x-mycomputer-token')
      ?? st.headers.get('x-pivotlink-token')
      ?? st.headers.get('x-tablet-token')
      ?? '';
  }

  private isAuthorized(st: ConnState): boolean {
    const tok: string = this.extractAuthToken(st);
    return this.pairing.verifyToken(tok);
  }

  private cleanupUpload(st: ConnState, keepFile: boolean): boolean {
    let ok: boolean = true;
    if (st.uploadFilename.length > 0) {
      this.activeUploadNames.delete(st.uploadFilename);
    }
    if (st.uploadFd >= 0) {
      try {
        fileIo.closeSync(st.uploadFd);
      } catch (_e) {
      }
      st.uploadFd = -1;
      const targetPart: string = st.uploadPartPath.length > 0 ? st.uploadPartPath : st.uploadPath;
      if (keepFile) {
        if (st.uploadPartPath.length > 0 && st.uploadPath.length > 0 && st.uploadPartPath !== st.uploadPath) {
          try {
            fileIo.renameSync(st.uploadPartPath, st.uploadPath);
          } catch (_re) {
            ok = false;
          }
        }
      } else if (targetPart.length > 0) {
        try {
          fileIo.unlinkSync(targetPart);
        } catch (_e) {
        }
      }
    }
    return ok;
  }

  private findHeaderEnd(buf: Uint8Array): number {
    for (let i = 0; i <= buf.length - 4; i++) {
      if (buf[i] === 13 && buf[i + 1] === 10 && buf[i + 2] === 13 && buf[i + 3] === 10) {
        return i;
      }
    }
    return -1;
  }

  private concatBytes(a: Uint8Array, b: Uint8Array): Uint8Array {
    const out: Uint8Array = new Uint8Array(a.length + b.length);
    out.set(a, 0);
    out.set(b, a.length);
    return out;
  }

  private decodeBody(chunks: Uint8Array[]): string {
    let total: number = 0;
    for (let i = 0; i < chunks.length; i++) {
      total += chunks[i].length;
    }
    const merged: Uint8Array = new Uint8Array(total);
    let offset: number = 0;
    for (let i = 0; i < chunks.length; i++) {
      merged.set(chunks[i], offset);
      offset += chunks[i].length;
    }
    return this.utf8Decoder.decodeToString(merged);
  }

  private getQueryParam(query: string, key: string): string {
    const pairs: string[] = query.split('&');
    for (let i = 0; i < pairs.length; i++) {
      const idx: number = pairs[i].indexOf('=');
      if (idx > 0 && pairs[i].substring(0, idx) === key) {
        const rawVal: string = pairs[i].substring(idx + 1).replace(/\+/g, '%20');
        return this.safeDecodeURIComponent(rawVal);
      }
    }
    return '';
  }

  private safeDecodeURIComponent(s: string): string {
    try {
      return decodeURIComponent(s);
    } catch (_e) {
      return s;
    }
  }

  private uniqueFilename(cleanName: string): string {
    if (this.baseDir.length === 0) {
      return cleanName;
    }
    let candidate: string = cleanName;
    const dot: number = cleanName.lastIndexOf('.');
    const stem: string = dot > 0 ? cleanName.substring(0, dot) : cleanName;
    const ext: string = dot > 0 ? cleanName.substring(dot) : '';
    for (let i = 1; i <= 999; i++) {
      if (!this.activeUploadNames.has(candidate)) {
        try {
          if (!fileIo.accessSync(`${this.baseDir}/${candidate}`)) {
            return candidate;
          }
        } catch (_e) {
          return candidate;
        }
      }
      candidate = `${stem}_${i}${ext}`;
    }
    return `${stem}_${Date.now()}${ext}`;
  }

  private sanitizeFilename(name: string): string {
    const cleaned: string = name
      .replace(/[\x00-\x1f\x7f]/g, '')
      .replace(/[\\/:*?"<>|]/g, '_')
      .replace(/\.\./g, '_')
      .trim();
    return cleaned.length > 0 ? cleaned : `file_${Date.now()}.bin`;
  }

  private emitLog(msg: string): void {
    hilog.info(DOMAIN, TAG, '%{public}s', msg);
    if (this.events) {
      this.events.onLog(msg);
    }
  }
}
