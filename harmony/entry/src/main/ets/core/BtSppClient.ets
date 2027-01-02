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
  private decoder: util.TextDecoder = util.TextDecoder.create('utf-8', { ignoreBOM: true });
  private readBuf: string = '';
  private onMessageCb: ((line: string) => void) | null = null;
  private onDisconnectCb: (() => void) | null = null;
  private handshakeResolver: ((res: string) => void) | null = null;
  private handshakeTimer: number = -1;
  private readListener: ((data: ArrayBuffer) => void) | null = null;

  public setOnMessage(cb: ((line: string) => void) | null): void {
    this.onMessageCb = cb;
  }

  public setOnDisconnect(cb: (() => void) | null): void {
    this.onDisconnectCb = cb;
  }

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

  private tryConnectOnce(address: string, secure: boolean): Promise<number> {
    return new Promise<number>((resolve, reject) => {
      const opts: socket.SppOptions = {
        uuid: SPP_UUID,
        secure: secure,
        type: socket.SppType.SPP_RFCOMM
      };
      try {
        socket.sppConnect(address, opts, (err: BusinessError, sockId: number) => {
          if (err && err.code !== 0) {
            reject(err);
            return;
          }
          resolve(sockId);
        });
      } catch (e) {
        reject(e);
      }
    });
  }

  private attachReadListener(sockId: number): void {
    const listener = (dataBuffer: ArrayBuffer): void => {
      try {
        const chunk: string = this.decoder.decodeToString(new Uint8Array(dataBuffer), { stream: true });
        this.readBuf += chunk;
        let nlIdx: number = this.readBuf.indexOf('\n');
        while (nlIdx >= 0) {
          const line: string = this.readBuf.substring(0, nlIdx).trim();
          this.readBuf = this.readBuf.substring(nlIdx + 1);
          if (line.length > 0) {
            this.handleIncomingLine(line);
          }
          nlIdx = this.readBuf.indexOf('\n');
        }
      } catch (_e) {
      }
    };
    this.readListener = listener;
    try {
      socket.on('sppRead', sockId, listener);
    } catch (_e) {
    }
  }

  private handleIncomingLine(line: string): void {
    if (this.handshakeResolver !== null) {
      const resFn = this.handshakeResolver;
      this.handshakeResolver = null;
      if (this.handshakeTimer >= 0) {
        clearTimeout(this.handshakeTimer);
        this.handshakeTimer = -1;
      }
      try {
        const obj = JSON.parse(line) as Record<string, Object>;
        if (obj && obj['ok'] === true) {
          resFn(`OK:${this.connectedName}`);
          return;
        }
      } catch (_e) {
      }
      this.disconnect();
      resFn('ERR:蓝牙握手认证失败，请重新 Wi-Fi 配对');
      return;
    }
    if (this.onMessageCb !== null) {
      try {
        this.onMessageCb(line);
      } catch (_e) {
      }
    }
  }

  public connect(address: string, name: string, token: string): Promise<string> {
    return new Promise<string>(async (resolve) => {
      if (!this.isSupported()) {
        resolve('ERR:当前设备不支持蓝牙 SPP');
        return;
      }
      this.disconnect();
      let sockId: number = -1;
      try {
        sockId = await this.tryConnectOnce(address, true);
      } catch (_secErr) {
        try {
          sockId = await this.tryConnectOnce(address, false);
        } catch (err) {
          const be = err as BusinessError;
          const code = be && be.code !== undefined ? be.code : -1;
          resolve(`ERR:蓝牙连接失败 (${code})`);
          return;
        }
      }
      this.clientId = sockId;
      this.connected = true;
      this.connectedName = name.length > 0 ? name : address;
      this.connectedAddr = address;
      this.readBuf = '';
      this.attachReadListener(sockId);

      this.handshakeResolver = resolve;
      this.handshakeTimer = setTimeout(() => {
        if (this.handshakeResolver !== null) {
          const resFn = this.handshakeResolver;
          this.handshakeResolver = null;
          this.handshakeTimer = -1;
          this.disconnect();
          resFn('ERR:蓝牙握手超时，请确认电脑端已开启蓝牙无网通道');
        }
      }, 4000);

      const pingLine: string = JSON.stringify({ token: token, type: 'ping' }) + '\n';
      const ok: boolean = this.sendRawLine(pingLine);
      if (!ok) {
        if (this.handshakeTimer >= 0) {
          clearTimeout(this.handshakeTimer);
          this.handshakeTimer = -1;
        }
        this.handshakeResolver = null;
        this.disconnect();
        resolve('ERR:蓝牙通道写入握手失败');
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

  public requestClipboard(token: string): boolean {
    return this.sendRawLine(JSON.stringify({ token: token, type: 'clipboard_get' }));
  }

  public sendCmd(token: string, cmdJson: string): boolean {
    return this.sendRawLine(`{"token":${JSON.stringify(token)},"type":"cmd","cmd":${cmdJson}}`);
  }

  public disconnect(): void {
    if (this.handshakeTimer >= 0) {
      clearTimeout(this.handshakeTimer);
      this.handshakeTimer = -1;
    }
    const wasConnected: boolean = this.connected && this.handshakeResolver === null;
    this.handshakeResolver = null;
    const id: number = this.clientId;
    const listener = this.readListener;
    this.clientId = -1;
    this.connected = false;
    this.connectedName = '';
    this.connectedAddr = '';
    this.readBuf = '';
    this.readListener = null;
    if (id >= 0) {
      if (listener !== null) {
        try {
          socket.off('sppRead', id, listener);
        } catch (_e) {
        }
      }
      try {
        socket.sppCloseClientSocket(id);
      } catch (_e) {
      }
    }
    if (wasConnected && this.onDisconnectCb !== null) {
      try {
        this.onDisconnectCb();
      } catch (_e) {
      }
    }
  }
}
