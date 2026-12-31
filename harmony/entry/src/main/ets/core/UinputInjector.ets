import { common } from '@kit.AbilityKit';
import { pasteboard } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { LocalHdcClient } from './LocalHdcClient';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkUinput';

export interface UinputStatus {
  connected: boolean;
  port: number;
  status: string;
}

export interface RemoteCmdPayload {
  type?: string;
  dx?: number;
  dy?: number;
  delta?: number;
  button?: string;
  state?: string;
  key?: string;
  vk?: number;
  mod?: string;
  mods?: string[];
  text?: string;
  action?: string;
  name?: string;
}

/**
 * HarmonyOS PC (2in1) / Wireless-Debugging local uinput mouse & keyboard injector.
 * Uses LocalHdcClient (pure-ArkTS 127.0.0.1 hdcd handshake) to execute `uinput -M` / `uinput -K`.
 */
export class UinputInjector {
  private ctx: common.Context | null = null;
  private connected: boolean = false;
  private port: number = 0;
  private statusText: string = '未连接本机无线调试';
  private pendingMoveDx: number = 0;
  private pendingMoveDy: number = 0;
  private moveFlushing: boolean = false;

  public init(ctx: common.Context): void {
    this.ctx = ctx;
  }

  public isConnected(): boolean {
    return this.connected && LocalHdcClient.isAlive();
  }

  public getStatus(): UinputStatus {
    const alive: boolean = this.connected && LocalHdcClient.isAlive();
    if (this.connected && !alive) {
      this.connected = false;
      this.statusText = '无线调试连接已断开';
    }
    return {
      connected: alive,
      port: this.port,
      status: this.statusText
    };
  }

  public async connectLocal(manualPort: number = 0): Promise<UinputStatus> {
    if (this.ctx === null) {
      this.statusText = '上下文未初始化';
      return this.getStatus();
    }
    try {
      if (manualPort > 0 && manualPort <= 65535) {
        this.port = Math.floor(manualPort);
        await LocalHdcClient.setManualPort(this.ctx, this.port);
      }
      this.statusText = this.port > 0 ? `正在连接 127.0.0.1:${this.port}...` : '正在自动探测本机无线调试端口...';
      const ok: boolean = await LocalHdcClient.reconnect(this.ctx, false);
      if (!ok) {
        this.connected = false;
        this.statusText = LocalHdcClient.lastError.length > 0
          ? `连接失败: ${LocalHdcClient.lastError}`
          : '未找到本机无线调试端口，请在系统设置开启「开发者模式 + 无线调试」';
        return this.getStatus();
      }
      if (LocalHdcClient.port > 0) {
        this.port = LocalHdcClient.port;
      }
      const probe: string = await LocalHdcClient.exec(this.ctx, 'echo MYCOMPUTER_HDC_OK', 3000);
      if (probe.indexOf('MYCOMPUTER_HDC_OK') >= 0) {
        this.connected = true;
        this.statusText = `已接管本机键鼠 (127.0.0.1:${this.port})`;
      } else {
        this.connected = LocalHdcClient.isAlive();
        this.statusText = this.connected
          ? `已连接无线调试 (127.0.0.1:${this.port})`
          : '握手成功但 shell 探测无响应，请确认系统弹窗已点击「始终允许」';
      }
    } catch (err) {
      this.connected = false;
      this.statusText = `连接异常: ${String(err)}`;
      hilog.warn(DOMAIN, TAG, 'connectLocal error: %{public}s', String(err));
    }
    return this.getStatus();
  }

  public disconnect(): UinputStatus {
    LocalHdcClient.close();
    this.connected = false;
    this.pendingMoveDx = 0;
    this.pendingMoveDy = 0;
    this.statusText = '已断开本机无线调试';
    return this.getStatus();
  }

  private async runShell(shellCmd: string, timeoutMs: number = 1800): Promise<boolean> {
    if (this.ctx === null || !this.isConnected()) {
      return false;
    }
    try {
      await LocalHdcClient.exec(this.ctx, shellCmd, timeoutMs);
      return true;
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'uinput shell failed: %{public}s', String(err));
      if (!LocalHdcClient.isAlive()) {
        this.connected = false;
        this.statusText = '无线调试连接已断开';
      }
      return false;
    }
  }

  private flushPendingMove(): void {
    if (this.moveFlushing || !this.isConnected()) {
      return;
    }
    const dx: number = Math.round(this.pendingMoveDx);
    const dy: number = Math.round(this.pendingMoveDy);
    if (dx === 0 && dy === 0) {
      return;
    }
    this.pendingMoveDx = 0;
    this.pendingMoveDy = 0;
    this.moveFlushing = true;
    const clampedDx: number = Math.max(-600, Math.min(600, dx));
    const clampedDy: number = Math.max(-600, Math.min(600, dy));
    this.runShell(`uinput -M -m ${clampedDx} ${clampedDy}`, 1200).finally(() => {
      this.moveFlushing = false;
      if (Math.round(this.pendingMoveDx) !== 0 || Math.round(this.pendingMoveDy) !== 0) {
        this.flushPendingMove();
      }
    });
  }

  private mapKeyCode(rawKey: string): number {
    const k: string = rawKey.trim().toLowerCase();
    if (k.length === 1) {
      const code: number = k.charCodeAt(0);
      if (code >= 97 && code <= 122) {
        return 2017 + (code - 97); // KEYCODE_A..Z
      }
      if (code >= 48 && code <= 57) {
        return 2000 + (code - 48); // KEYCODE_0..9
      }
    }
    switch (k) {
      case 'enter':
      case 'return':
        return 2054;
      case 'backspace':
      case 'back':
        return 2055;
      case 'tab':
        return 2049;
      case 'space':
        return 2050;
      case 'esc':
      case 'escape':
        return 2070;
      case 'delete':
      case 'del':
        return 2071;
      case 'up':
      case 'arrowup':
        return 2012;
      case 'down':
      case 'arrowdown':
        return 2013;
      case 'left':
      case 'arrowleft':
        return 2014;
      case 'right':
      case 'arrowright':
        return 2015;
      case 'home':
        return 2081;
      case 'end':
        return 2082;
      case 'pageup':
      case 'pgup':
        return 2068;
      case 'pagedown':
      case 'pgdn':
        return 2069;
      case 'ctrl':
      case 'control':
        return 2072;
      case 'shift':
        return 2047;
      case 'alt':
        return 2045;
      case 'win':
      case 'meta':
      case 'super':
      case 'cmd':
        return 2076;
      case 'vol_up':
      case 'volume_up':
        return 16;
      case 'vol_down':
      case 'volume_down':
        return 17;
      case 'mute':
      case 'volume_mute':
        return 22;
      case 'play_pause':
      case 'media_play_pause':
        return 10;
      case 'next':
      case 'media_next':
        return 12;
      case 'prev':
      case 'media_previous':
        return 13;
      case 'f1': return 2090;
      case 'f2': return 2091;
      case 'f3': return 2092;
      case 'f4': return 2093;
      case 'f5': return 2094;
      case 'f6': return 2095;
      case 'f7': return 2096;
      case 'f8': return 2097;
      case 'f9': return 2098;
      case 'f10': return 2099;
      case 'f11': return 2100;
      case 'f12': return 2101;
      default:
        return -1;
    }
  }

  private mapVkToKeyCode(vk: number): number {
    if (vk >= 0x41 && vk <= 0x5A) {
      return 2017 + (vk - 0x41); // A..Z
    }
    if (vk >= 0x30 && vk <= 0x39) {
      return 2000 + (vk - 0x30); // 0..9
    }
    if (vk >= 0x70 && vk <= 0x7B) {
      return 2090 + (vk - 0x70); // F1..F12
    }
    switch (vk) {
      case 0x08: return 2055; // Backspace
      case 0x09: return 2049; // Tab
      case 0x0D: return 2054; // Enter
      case 0x10: return 2047; // Shift
      case 0x11: return 2072; // Ctrl
      case 0x12: return 2045; // Alt
      case 0x1B: return 2070; // Esc
      case 0x20: return 2050; // Space
      case 0x21: return 2068; // PageUp
      case 0x22: return 2069; // PageDown
      case 0x23: return 2082; // End
      case 0x24: return 2081; // Home
      case 0x25: return 2014; // Left
      case 0x26: return 2012; // Up
      case 0x27: return 2015; // Right
      case 0x28: return 2013; // Down
      case 0x2E: return 2071; // Delete
      case 0x5B:
      case 0x5C: return 2076; // Win/Meta
      case 0xAD: return 22;   // Mute
      case 0xAE: return 17;   // VolDown
      case 0xAF: return 16;   // VolUp
      default: return -1;
    }
  }

  private buildKeyComboFromCode(mainCode: number, modList: string[]): string {
    if (mainCode < 0) {
      return '';
    }
    const modCodes: number[] = [];
    for (let i = 0; i < modList.length; i++) {
      const mc: number = this.mapKeyCode(modList[i]);
      if (mc >= 0 && modCodes.indexOf(mc) < 0) {
        modCodes.push(mc);
      }
    }
    let cmd: string = 'uinput -K';
    for (let i = 0; i < modCodes.length; i++) {
      cmd += ` -d ${modCodes[i]}`;
    }
    cmd += ` -d ${mainCode} -u ${mainCode}`;
    for (let i = modCodes.length - 1; i >= 0; i--) {
      cmd += ` -u ${modCodes[i]}`;
    }
    return cmd;
  }

  private buildKeyComboCmd(keyName: string, modStr: string): string {
    const mainCode: number = this.mapKeyCode(keyName);
    const parts: string[] = modStr.trim().length > 0 ? modStr.toLowerCase().split('+') : [];
    return this.buildKeyComboFromCode(mainCode, parts);
  }

  private mapButtonCode(btn: string): number {
    const b: string = btn.trim().toLowerCase();
    if (b === 'right' || b === '1') {
      return 1;
    }
    if (b === 'middle' || b === '2') {
      return 2;
    }
    return 0;
  }

  private shellQuote(text: string): string {
    return `'${text.replace(/'/g, "'\\''")}'`;
  }

  private asStr(v: Object | string | undefined, fallback: string = ''): string {
    return typeof v === 'string' ? v : fallback;
  }

  public async dispatchCommand(cmd: RemoteCmdPayload): Promise<boolean> {
    if (!this.isConnected()) {
      return false;
    }
    const t: string = this.asStr(cmd.type).trim().toLowerCase();
    if (t === 'move') {
      const dx: number = typeof cmd.dx === 'number' && Number.isFinite(cmd.dx) ? cmd.dx : 0;
      const dy: number = typeof cmd.dy === 'number' && Number.isFinite(cmd.dy) ? cmd.dy : 0;
      this.pendingMoveDx += dx;
      this.pendingMoveDy += dy;
      this.flushPendingMove();
      return true;
    }
    if (t === 'click') {
      const btn: number = this.mapButtonCode(this.asStr(cmd.button, 'left'));
      return await this.runShell(`uinput -M -c ${btn}`);
    }
    if (t === 'right_click') {
      return await this.runShell('uinput -M -c 1');
    }
    if (t === 'double_click') {
      return await this.runShell('uinput -M -c 0 -i 50 -c 0');
    }
    if (t === 'mouse_btn') {
      const btn: number = this.mapButtonCode(this.asStr(cmd.button, 'left'));
      const st: string = this.asStr(cmd.state, 'down').trim().toLowerCase();
      return await this.runShell(st === 'up' ? `uinput -M -u ${btn}` : `uinput -M -d ${btn}`);
    }
    if (t === 'mouse_down') {
      const btn: number = this.mapButtonCode(this.asStr(cmd.button, 'left'));
      return await this.runShell(`uinput -M -d ${btn}`);
    }
    if (t === 'mouse_up') {
      const btn: number = this.mapButtonCode(this.asStr(cmd.button, 'left'));
      return await this.runShell(`uinput -M -u ${btn}`);
    }
    if (t === 'scroll' || t === 'hscroll') {
      const raw: number = typeof cmd.delta === 'number' && Number.isFinite(cmd.delta)
        ? cmd.delta
        : (typeof cmd.dy === 'number' && Number.isFinite(cmd.dy)
          ? cmd.dy
          : (typeof cmd.dx === 'number' && Number.isFinite(cmd.dx) ? cmd.dx : 0));
      if (raw === 0) {
        return true;
      }
      const step: number = Math.max(-120, Math.min(120, Math.round(raw * 15)));
      return await this.runShell(`uinput -M -s ${step}`);
    }
    if (t === 'key') {
      let shellCmd: string = '';
      if (typeof cmd.vk === 'number' && Number.isFinite(cmd.vk) && cmd.vk > 0) {
        const code: number = this.mapVkToKeyCode(Math.floor(cmd.vk));
        const modStr: string = this.asStr(cmd.mod);
        const modList: string[] = Array.isArray(cmd.mods)
          ? cmd.mods.filter((m): boolean => typeof m === 'string') as string[]
          : (modStr.trim().length > 0 ? modStr.toLowerCase().split('+') : []);
        shellCmd = this.buildKeyComboFromCode(code, modList);
      } else {
        shellCmd = this.buildKeyComboCmd(this.asStr(cmd.key), this.asStr(cmd.mod));
      }
      if (shellCmd.length === 0) {
        return false;
      }
      return await this.runShell(shellCmd);
    }
    if (t === 'text') {
      const rawText: string = this.asStr(cmd.text).slice(0, 2000);
      if (rawText.length === 0) {
        return true;
      }
      if (/^[\x20-\x7E]+$/.test(rawText) && rawText.length <= 200) {
        return await this.runShell(`uinput -K -t ${this.shellQuote(rawText)}`);
      }
      try {
        const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
        const data: pasteboard.PasteData = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, rawText);
        await pb.setData(data);
        return await this.runShell(this.buildKeyComboCmd('v', 'ctrl'));
      } catch (err) {
        hilog.warn(DOMAIN, TAG, 'unicode text paste fallback failed: %{public}s', String(err));
        return false;
      }
    }
    if (t === 'action') {
      const act: string = (this.asStr(cmd.action) || this.asStr(cmd.name)).trim().toLowerCase();
      let shellCmd: string = '';
      switch (act) {
        case 'copy': shellCmd = this.buildKeyComboCmd('c', 'ctrl'); break;
        case 'paste': shellCmd = this.buildKeyComboCmd('v', 'ctrl'); break;
        case 'cut': shellCmd = this.buildKeyComboCmd('x', 'ctrl'); break;
        case 'undo': shellCmd = this.buildKeyComboCmd('z', 'ctrl'); break;
        case 'redo': shellCmd = this.buildKeyComboCmd('y', 'ctrl'); break;
        case 'select_all': shellCmd = this.buildKeyComboCmd('a', 'ctrl'); break;
        case 'save': shellCmd = this.buildKeyComboCmd('s', 'ctrl'); break;
        case 'find': shellCmd = this.buildKeyComboCmd('f', 'ctrl'); break;
        case 'close_tab': shellCmd = this.buildKeyComboCmd('w', 'ctrl'); break;
        case 'alt_tab': shellCmd = this.buildKeyComboCmd('tab', 'alt'); break;
        case 'alt_shift_tab': shellCmd = this.buildKeyComboCmd('tab', 'alt+shift'); break;
        case 'task_view': shellCmd = this.buildKeyComboCmd('tab', 'win'); break;
        case 'desk_left': shellCmd = this.buildKeyComboCmd('left', 'ctrl+win'); break;
        case 'desk_right': shellCmd = this.buildKeyComboCmd('right', 'ctrl+win'); break;
        case 'win_search': shellCmd = this.buildKeyComboCmd('s', 'win'); break;
        case 'desktop': shellCmd = this.buildKeyComboCmd('d', 'win'); break;
        case 'lock': shellCmd = this.buildKeyComboCmd('l', 'win'); break;
        case 'screenshot': shellCmd = this.buildKeyComboCmd('s', 'ctrl+shift'); break;
        case 'vol_up': shellCmd = this.buildKeyComboCmd('vol_up', ''); break;
        case 'vol_down': shellCmd = this.buildKeyComboCmd('vol_down', ''); break;
        case 'mute': shellCmd = this.buildKeyComboCmd('mute', ''); break;
        case 'play_pause': shellCmd = this.buildKeyComboCmd('play_pause', ''); break;
        case 'next': shellCmd = this.buildKeyComboCmd('next', ''); break;
        case 'prev': shellCmd = this.buildKeyComboCmd('prev', ''); break;
        default: break;
      }
      if (shellCmd.length === 0) {
        return false;
      }
      return await this.runShell(shellCmd);
    }
    return false;
  }
}
