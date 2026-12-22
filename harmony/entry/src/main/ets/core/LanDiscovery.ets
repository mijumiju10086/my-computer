import { socket } from '@kit.NetworkKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkUDP';
export const DISCOVERY_PORT: number = 19811;
export const PC_DISCOVERY_PORT: number = 19812;

export interface DiscoveredPc {
  pcName: string;
  host: string;
  port: number;
  version: string;
  seenAt: number;
}

/**
 * Zero-config LAN discovery responder (UDP 19811) + PC beacon listener (UDP 19812).
 * - Replies to "PIVOTLINK_DISCOVER" probes on 19811 so desktop clients find the phone.
 * - Listens on 19812 for Windows PC beacons ("service":"mycomputer_pc") so phone finds nearby PCs.
 */
export class LanDiscovery {
  private udp: socket.UDPSocket | null = null;
  private pcUdp: socket.UDPSocket | null = null;
  private deviceName: string = 'HarmonyOS Phone';
  private httpPort: number = 19810;
  private geekMode: boolean = false;
  private onPcDiscovered: ((pc: DiscoveredPc) => void) | null = null;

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
      data: 'MYCOMPUTER_DISCOVER',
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
      const pcName: string = String(parsed['pcName'] ?? 'Windows PC').trim() || 'Windows PC';
      const portNum: number = Number(parsed['port'] ?? 19801) || 19801;
      const version: string = String(parsed['version'] ?? '');
      if (this.onPcDiscovered !== null) {
        this.onPcDiscovered({
          pcName: pcName,
          host: host,
          port: portNum,
          version: version,
          seenAt: Date.now()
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
      const reply: string = JSON.stringify({
        service: 'pivotlink',
        version: '1.9.1',
        device: this.deviceName,
        port: this.httpPort,
        geekMode: this.geekMode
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
