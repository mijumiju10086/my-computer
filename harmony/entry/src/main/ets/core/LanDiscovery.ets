import { socket } from '@kit.NetworkKit';
import { util } from '@kit.ArkTS';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkUDP';
export const DISCOVERY_PORT: number = 19811;

/**
 * Zero-config LAN discovery responder (UDP 19811).
 * Replies to "PIVOTLINK_DISCOVER" probes with JSON metadata so desktop clients find the phone automatically.
 */
export class LanDiscovery {
  private udp: socket.UDPSocket | null = null;
  private deviceName: string = 'HarmonyOS Phone';
  private httpPort: number = 19810;
  private geekMode: boolean = false;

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
      return true;
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'UDP discovery start failed: %{public}s', String(err));
      return false;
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
        version: '1.6.4',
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
