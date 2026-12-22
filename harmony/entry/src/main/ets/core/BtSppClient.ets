import { connection, socket } from '@kit.ConnectivityKit';
import { util } from '@kit.ArkTS';
import { BusinessError } from '@kit.BasicServicesKit';

export const SPP_UUID: string = '00001101-0000-1000-8000-00805F9B34FB';

export interface BtDeviceItem {
  name: string;
  address: string;
}

export class BtSppClient {
  private clientId: number = -1;
  private connected: boolean = false;
  private connectedName: string = '';
  private connectedAddr: string = '';
  private encoder: util.TextEncoder = new util.TextEncoder();

  public isSupported(): boolean {
    return canIUse('SystemCapability.Communication.Bluetooth.Core');
  }

  public isConnected(): boolean {
    return this.connected && this.clientId >= 0;
  }

  public getConnectedName(): string {
    return this.connectedName;
  }

  public getConnectedAddress(): string {
    return this.connectedAddr;
  }

  public listPairedDevices(): BtDeviceItem[] {
    if (!this.isSupported()) {
      return [];
    }
    const items: BtDeviceItem[] = [];
    try {
      const addrs: Array<string> = connection.getPairedDevices();
      for (let i = 0; i < addrs.length; i++) {
        const addr: string = addrs[i];
        let name: string = addr;
        try {
          const remoteName: string = connection.getRemoteDeviceName(addr);
          if (remoteName && remoteName.trim().length > 0) {
            name = remoteName.trim();
          }
        } catch (_ne) {
        }
        items.push({ name: name, address: addr });
      }
    } catch (_e) {
    }
    return items;
  }

  public connect(address: string, name: string, token: string): Promise<string> {
    return new Promise<string>((resolve) => {
      if (!this.isSupported()) {
        resolve('ERR:当前设备不支持蓝牙 SPP');
        return;
      }
      this.disconnect();
      const opts: socket.SppOptions = {
        uuid: SPP_UUID,
        secure: false,
        type: socket.SppType.SPP_RFCOMM
      };
      try {
        socket.sppConnect(address, opts, (err: BusinessError, sockId: number) => {
          if (err && err.code !== 0) {
            resolve(`ERR:蓝牙连接失败 (${err.code})`);
            return;
          }
          this.clientId = sockId;
          this.connected = true;
          this.connectedName = name.length > 0 ? name : address;
          this.connectedAddr = address;
          const pingLine: string = JSON.stringify({ token: token, type: 'ping' }) + '\n';
          const ok: boolean = this.sendRawLine(pingLine);
          if (!ok) {
            this.disconnect();
            resolve('ERR:蓝牙通道写入握手失败');
            return;
          }
          resolve(`OK:${this.connectedName}`);
        });
      } catch (e) {
        resolve(`ERR:蓝牙连接异常 (${String(e)})`);
      }
    });
  }

  public sendRawLine(line: string): boolean {
    if (!this.connected || this.clientId < 0) {
      return false;
    }
    try {
      const payload: string = line.endsWith('\n') ? line : (line + '\n');
      const bytes: Uint8Array = this.encoder.encodeInto(payload);
      const ab: ArrayBuffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
      socket.sppWrite(this.clientId, ab);
      return true;
    } catch (_e) {
      this.disconnect();
      return false;
    }
  }

  public sendClipboard(token: string, text: string): boolean {
    return this.sendRawLine(JSON.stringify({ token: token, type: 'clipboard', text: text }));
  }

  public sendCmd(token: string, cmdJson: string): boolean {
    return this.sendRawLine(`{"token":${JSON.stringify(token)},"type":"cmd","cmd":${cmdJson}}`);
  }

  public disconnect(): void {
    const id: number = this.clientId;
    this.clientId = -1;
    this.connected = false;
    this.connectedName = '';
    this.connectedAddr = '';
    if (id >= 0) {
      try {
        socket.sppCloseClientSocket(id);
      } catch (_e) {
      }
    }
  }
}
