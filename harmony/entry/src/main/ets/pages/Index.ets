import { common, abilityAccessCtrl } from '@kit.AbilityKit';
import { window, display } from '@kit.ArkUI';
import { pasteboard, deviceInfo } from '@kit.BasicServicesKit';
import { picker, fileIo } from '@kit.CoreFileKit';
import { photoAccessHelper } from '@kit.MediaLibraryKit';
import { wifiManager } from '@kit.ConnectivityKit';
import { vibrator } from '@kit.SensorServiceKit';
import { preferences } from '@kit.ArkData';
import { http } from '@kit.NetworkKit';
import { scanBarcode, scanCore } from '@kit.ScanKit';
import { webview } from '@kit.ArkWeb';
import { inputConsumer, KeyCode, KeyEvent as InputKeyEvent } from '@kit.InputKit';
import { PairingManager, PairedPeer } from '../core/PairingManager';
import { RingManager } from '../core/RingManager';
import { KeepAliveManager } from '../core/KeepAliveManager';
import { LanDiscovery, DiscoveredPc } from '../core/LanDiscovery';
import { LinkServer, SharedFileItem, DEFAULT_HTTP_PORT, PinnedTlsHttpResponse } from '../core/LinkServer';
import { BtSppClient, BtDeviceItem } from '../core/BtSppClient';
import { UinputInjector, UinputStatus } from '../core/UinputInjector';
import { AccelMouseTracker, GyroMouseTracker, ImuMouseTelemetry } from '../core/ImuMouseTracker';
import { PcKeyDef, BtnDragState, PC_KB_ROW1, PC_KB_ROW2, PC_KB_ROW3, PC_KB_ROW4, PC_KB_ROW5, HarmonyPairResp, HarmonyClipResp, HarmonyFilesResp } from './IndexModels';

@Entry
@Component
struct Index {
  @State lanIp: string = '获取中...';
  @State pinCode: string = '------';
  @State serverRunning: boolean = false;
  @State keepAliveOn: boolean = false;
  @State geekMode: boolean = false;
  @State ringing: boolean = false;
  @State ringSilent: boolean = false;
  @State ringSilentDefault: boolean = false;
  @State hdcPortInput: string = '';
  @State hdcConnected: boolean = false;
  @State hdcBusy: boolean = false;
  @State hdcStatusMsg: string = '未连接本机无线调试（鸿蒙电脑开启开发者模式 + 无线调试后可接管全局键鼠）';
  @State hmControlActive: boolean = false;
  @State peerCount: number = 0;
  @State pcConnected: boolean = false;
  @State statusMsg: string = '正在启动局域网服务...';
  @State lastClipboard: string = '';
  @State sharedFiles: SharedFileItem[] = [];
  @State pcTextInput: string = '';
  @State landscapePadOpen: boolean = false;
  @State showKbBar: boolean = false;
  @State showMoreMenu: boolean = false;
  @State modCtrl: boolean = false;
  @State modShift: boolean = false;
  @State modAlt: boolean = false;
  @State modWin: boolean = false;
  @State pressedKeyLabel: string = '';
  @State leftBtnDown: boolean = false;
  @State rightBtnDown: boolean = false;
  @State padHudText: string = '';
  @State zoomKnobX: number = 0;
  @State zoomKnobY: number = 0;
  @State zoomDragging: boolean = false;
  @State transferBannerVisible: boolean = false;
  @State transferBannerOk: boolean = true;
  @State transferBannerTitle: string = '';
  @State transferBannerDetail: string = '';
  @State transferBannerTime: string = '';
  @State darkMode: boolean = false;
  @State bgPreset: string = 'aurora';
  @State bgColor1: string = '#1e3a8a';
  @State bgColor2: string = '#6d28d9';
  @State bgColor3: string = '#0f172a';
  @State bgAngle: number = 135;
  @State bgUpdatedAt: number = 0;
  @State bgSaveBusy: boolean = false;
  private bgEditingDirty: boolean = false;
  private bgSyncTimer: number = -1;
  @State showSettings: boolean = false;
  @State pairedPeers: PairedPeer[] = [];
  @State selectedPeerId: string = '';
  @State gamepadOpen: boolean = false;
  @State opticalMouseOpen: boolean = false;
  @State opticalEngine: 'accel' | 'gyro' = 'gyro';
  @State opticalMetricText: string = '';
  @State opticalRunning: boolean = false;
  @State opticalPaused: boolean = false;
  @State opticalInvertAxes: boolean = false;
  @State opticalDpi: number = 1.2;
  private opticalFps: number = 0;
  @State opticalTrackingOk: boolean = false;
  @State opticalStatusText: string = '准备就绪';
  @State opticalErrorText: string = '';
  @State opticalLeftDown: boolean = false;
  @State opticalRightDown: boolean = false;
  @State opticalWheelActive: boolean = false;
  @State opticalWheelOffset: number = 0;
  private opticalLastDx: number = 0;
  private opticalLastDy: number = 0;
  @State mouseMoreMenuOpen: boolean = false;
  @State mouseMoreRingProgress: number = 0;
  @State mouseVolKeyReady: boolean = false;
  @State mouseVolKeyHint: string = '';
  @State mouseBtnsCollapsed: boolean = false;
  @State padIsPortrait: boolean = false;
  @State padPortraitTextInput: string = '';
  private accelTracker: AccelMouseTracker = new AccelMouseTracker();
  private gyroTracker: GyroMouseTracker = new GyroMouseTracker();
  private displayChangeCb: ((_id: number) => void) | null = null;
  private opticalEngineGen: number = 0;
  private opticalPausedByBg: boolean = false;
  private opticalLeftFingerId: number = -1;
  private opticalRightFingerId: number = -1;
  private opticalWheelFingerId: number = -1;
  private lastOpticalWheelFingerId: number = -1;
  private lastOpticalWheelUpMs: number = 0;
  @State portraitWheelTopVp: number = 122;
  @State portraitWheelRightVp: number = 0;
  @State portraitWheelDragging: boolean = false;
  private padViewportWidthVp: number = 366;
  private padViewportHeightVp: number = 800;
  private wheelDragTimer: number = -1;
  private wheelDragFingerId: number = -1;
  private wheelDragLastFingerId: number = -1;
  private wheelDragLastUpMs: number = 0;
  private wheelDragStartX: number = 0;
  private wheelDragStartY: number = 0;
  private wheelDragStartRightVp: number = 0;
  private wheelDragStartTopVp: number = 122;
  private opticalWheelLastY: number = 0;
  private opticalWheelStartY: number = 0;
  private opticalWheelMoved: number = 0;
  private opticalWheelAcc: number = 0;
  private opticalWheelHapticAcc: number = 0;
  private mouseRingFingerId: number = -1;
  private mouseRingLastAngle: number = 0;
  private mouseRingCumAngle: number = 0;
  private mouseRingHapticStep: number = 0;
  private mouseRingTriggered: boolean = false;
  private gyroVolKeysBound: boolean = false;
  private gyroVolUpCb: ((ev: InputKeyEvent) => void) | null = null;
  private gyroVolDownCb: ((ev: InputKeyEvent) => void) | null = null;
  @State pcMirrorOpen: boolean = false;
  @State pcMirrorIsTabletView: boolean = false;
  @State pcMirrorUrl: string = '';
  @State pcMirrorQuality: string = 'fast';
  @State pcMirrorLoading: boolean = false;
  @State pcMirrorMenuOpen: boolean = false;
  @State pcMirrorCtrlMode: string = 'direct';
  @State pcMirrorFitMode: string = 'contain';
  private pcMirrorWebCtrl: webview.WebviewController = new webview.WebviewController();
  private pcMirrorReconnectTimer: number = -1;
  private pcMirrorReconnectAttempts: number = 0;
  private wifiConnChangeCb: ((state: number) => void) | null = null;
  private wifiRecoverTimer: number = -1;
  @State gpLeftKnobX: number = 0;
  @State gpLeftKnobY: number = 0;
  @State gpRightKnobX: number = 0;
  @State gpRightKnobY: number = 0;
  @State gpActiveBtns: string = '';
  @State pcHostInput: string = '';
  @State pcPinInput: string = '';
  @State pcPairBusy: boolean = false;
  @State showAddPcModal: boolean = false;
  @State hmPeerHost: string = '';
  @State hmPeerPin: string = '';
  @State hmPeerName: string = '';
  @State hmPeerToken: string = '';
  private hmPeerTlsPort: number = 0;
  private hmPeerTlsSha256: string = '';
  @State hmPeerBusy: boolean = false;
  @State hmPeerMsg: string = '';
  @State hmPeerFiles: SharedFileItem[] = [];
  @State pcHttpsPort: number = 0;
  @State pcTlsFp: string = '';
  @State pcTlsActive: boolean = false;
  @State btConnected: boolean = false;
  @State btDeviceName: string = '';
  @State btDevices: BtDeviceItem[] = [];
  @State btBusy: boolean = false;
  private btClient: BtSppClient = new BtSppClient();
  @State connectedPcName: string = '';
  @State activePeerId: string = '';
  @State connectedPeerIds: string[] = [];
  @State discoveredPcs: DiscoveredPc[] = [];
  @State showManualIpInput: boolean = false;
  @StorageProp('incomingShareSeq') @Watch('onIncomingShare') incomingShareSeq: number = 0;
  @StorageProp('bgReleaseSeq') @Watch('onAppBackground') bgReleaseSeq: number = 0;
  @StorageProp('fgResumeSeq') @Watch('onAppForeground') fgResumeSeq: number = 0;
  @StorageProp('statusBarHeightPx') statusBarHeightPx: number = 0;
  @StorageProp('navBarHeightPx') navBarHeightPx: number = 0;

  private lastProcessedShareSeq: number = 0;
  private lastTouchX: number = 0;
  private lastTouchY: number = 0;
  private downTouchX: number = 0;
  private downTouchY: number = 0;
  private downTouchTs: number = 0;
  private maxTouchCount: number = 0;
  private movedDist: number = 0;
  private lastMoveTs: number = 0;
  private accDx: number = 0;
  private accDy: number = 0;
  private multiStartX: number = 0;
  private multiStartY: number = 0;
  private multiLastX: number = 0;
  private multiLastY: number = 0;
  private lastPinchDist: number = 0;
  private accScrollX: number = 0;
  private accScrollY: number = 0;
  private accPinch: number = 0;
  private twoFingerMode: string = 'none';
  private zoomLastPos: number = 0;
  private zoomStartPos: number = 0;
  private zoomAcc: number = 0;
  private multiGestureFired: boolean = false;
  private lastTapUpTs: number = 0;
  private padDragArmed: boolean = false;
  private padDragActive: boolean = false;

  // Independent Left/Right button drag tracking (P0-08: supports simultaneous L+R press)
  private leftBtnDrag: BtnDragState = new BtnDragState();
  private rightBtnDrag: BtnDragState = new BtnDragState();
  private leftHoldCount: number = 0;

  // Built-in PC keyboard hold-modifier & auto-repeat timers (P0-09: fingerId + slide-out + watchdog)
  private modComboUsed: boolean = false;
  private modWinComboUsed: boolean = false;
  private modCtrlFinger: number = -1;
  private modShiftFinger: number = -1;
  private modAltFinger: number = -1;
  private modWinFinger: number = -1;
  private repeatDelayTimer: number = -1;
  private repeatIntervalTimer: number = -1;
  private activeRepeatVk: number = -1;
  private activeRepeatFinger: number = -1;
  private repeatTickCount: number = 0;
  private repeatStartTs: number = 0;
  private padHudTimer: number = -1;
  private inputHeartbeatTimer: number = -1;

  private pairing: PairingManager = new PairingManager();
  private ring: RingManager = new RingManager();
  private uinput: UinputInjector = new UinputInjector();
  private keepAlive: KeepAliveManager = new KeepAliveManager();
  private discovery: LanDiscovery = new LanDiscovery();
  private server: LinkServer = new LinkServer(this.pairing, this.ring);
  private themePrefs: preferences.Preferences | undefined = undefined;
  private pcOutboundToken: string = '';
  private gpLeftFinger: number = -1;
  private gpRightFinger: number = -1;
  private gpLastLeftStickTs: number = 0;
  private gpLastRightStickTs: number = 0;
  private gpActiveSet: Set<string> = new Set<string>();
  private gpBtnFingers: Map<string, number> = new Map<string, number>();

  private hasActiveHeldInputs(): boolean {
    return this.modCtrl || this.modShift || this.modAlt || this.modWin ||
      this.activeRepeatVk !== -1 || this.gpActiveSet.size > 0 ||
      this.gpLeftFinger !== -1 || this.gpRightFinger !== -1 ||
      this.opticalLeftDown || this.opticalRightDown;
  }

  private startInputHeartbeat(): void {
    if (this.inputHeartbeatTimer !== -1) {
      clearInterval(this.inputHeartbeatTimer);
    }
    this.inputHeartbeatTimer = setInterval(() => {
      if (this.isPcControlReady() && this.hasActiveHeldInputs()) {
        this.server.enqueuePcCommand('{"type":"heartbeat"}');
      }
    }, 1000);
  }

  private stopInputHeartbeat(): void {
    if (this.inputHeartbeatTimer !== -1) {
      clearInterval(this.inputHeartbeatTimer);
      this.inputHeartbeatTimer = -1;
    }
  }

  aboutToAppear(): void {
    this.pinCode = this.pairing.getPin();
    this.lanIp = this.detectLanIp();
    this.loadThemePreference();
    this.pairing.setOnPinChange((pin: string) => {
      this.pinCode = pin;
    });
    this.startInputHeartbeat();
    this.ring.setListener((isRinging: boolean, isSilent: boolean) => {
      this.ringing = isRinging;
      this.ringSilent = isSilent;
    });
    this.server.setEvents({
      onPeerCountChange: (count: number) => {
        this.peerCount = count;
        this.pairedPeers = this.pairing.getPeers();
        this.pinCode = this.pairing.getPin();
      },
      onFileListChange: (files: SharedFileItem[]) => {
        this.sharedFiles = files;
      },
      onClipboardReceived: (text: string) => {
        this.lastClipboard = text;
      },
      onLog: (msg: string) => {
        this.statusMsg = msg;
      },
      onControlStateChange: (connected: boolean) => {
        this.pcConnected = connected;
        this.connectedPeerIds = this.server.getConnectedPeerIds();
        const curId: string = this.server.getActiveCtrlPeerId();
        if (curId.length > 0 && curId !== this.activePeerId) {
          this.activePeerId = curId;
          const p: PairedPeer | null = this.pairing.findPeerById(curId);
          if (p !== null && p.name.length > 0) {
            this.connectedPcName = p.name;
          }
        }
        if (connected) {
          this.statusMsg = this.connectedPcName.length > 0
            ? `已连接：${this.connectedPcName}`
            : '控制通道已连接';
        } else if (this.peerCount > 0) {
          this.statusMsg = this.connectedPcName.length > 0
            ? `等待 ${this.connectedPcName} 连接...`
            : '控制通道已断开，等待重连';
        }
      },
      onActiveTargetChange: (peerId: string, peerName: string, connected: boolean) => {
        this.activePeerId = peerId;
        if (peerName.length > 0) {
          this.connectedPcName = peerName;
        }
        this.pcConnected = connected;
        this.connectedPeerIds = this.server.getConnectedPeerIds();
        if (this.themePrefs && peerId.length > 0) {
          try {
            this.themePrefs.putSync('lastPeerId', peerId);
            if (peerName.length > 0) {
              this.themePrefs.putSync('lastPcName', peerName);
            }
            this.themePrefs.flush();
          } catch (_e) {}
        }
      }
    });
    this.bootServices().catch(() => {
      this.serverRunning = false;
      this.statusMsg = '本地服务启动失败，请重启应用或检查网络权限';
    });
  }

  onPageShow(): void {
    this.lanIp = this.detectLanIp();
    this.refreshPeers();
    this.pullBgThemeFromPc();
    if (this.opticalMouseOpen && this.opticalPausedByBg) {
      this.opticalPausedByBg = false;
      if (!this.opticalRunning) {
        this.startActiveMouseEngine(this.opticalEngine);
      }
    } else if (!this.opticalMouseOpen) {
      this.opticalPausedByBg = false;
    }
    this.syncVolumeMouseKeys();
  }

  onPageHide(): void {
    this.stopVolumeMouseKeys();
    this.releaseAllTouchpadInputs();
    this.releaseOpticalButtons();
    if (this.opticalMouseOpen) {
      this.opticalPausedByBg = true;
      this.opticalEngineGen++;
      this.stopAllMouseEngines();
    }
    if (this.gamepadOpen) {
      this.gpLeftFinger = -1;
      this.gpRightFinger = -1;
      this.gpLeftKnobX = 0;
      this.gpLeftKnobY = 0;
      this.gpRightKnobX = 0;
      this.gpRightKnobY = 0;
      this.gpActiveSet.clear();
      this.gpBtnFingers.clear();
      this.gpActiveBtns = '';
      this.server.enqueuePcCommand('{"type":"gamepad","reset":true}');
    }
  }

  onAppBackground(): void {
    this.onPageHide();
    this.keepAlive.requestShortDelay();
    const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
    if (ctx && !this.keepAlive.isActive()) {
      this.keepAlive.start(ctx).then((ok: boolean) => {
        this.keepAliveOn = ok;
      }).catch(() => {});
    }
  }

  onAppForeground(): void {
    const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
    if (ctx) {
      this.keepAlive.ensureActive(ctx).then((ok: boolean) => {
        this.keepAliveOn = ok;
      }).catch(() => {});
    }
    if (this.opticalMouseOpen && this.opticalPausedByBg) {
      this.opticalPausedByBg = false;
      if (!this.opticalRunning) {
        this.startActiveMouseEngine(this.opticalEngine);
      }
    } else if (!this.opticalMouseOpen) {
      this.opticalPausedByBg = false;
    }
    this.syncVolumeMouseKeys();
  }

  aboutToDisappear(): void {
    this.clearPcMirrorReconnectTimer();
    this.stopWifiNetMonitor();
    this.stopVolumeMouseKeys();
    this.stopInputHeartbeat();
    if (this.bgSyncTimer >= 0) {
      clearInterval(this.bgSyncTimer);
      this.bgSyncTimer = -1;
    }
    this.releaseAllTouchpadInputs();
    if (this.gamepadOpen) {
      this.server.enqueuePcCommand('{"type":"gamepad","disconnect":true}');
    }
    if (this.opticalMouseOpen) {
      this.setOpticalMouseMode(false);
    } else {
      this.releaseOpticalButtons();
      this.stopAllMouseEngines();
    }
    this.ring.stopRing();
    this.uinput.disconnect();
    this.server.setBtCommandSender(null);
    this.btClient.setOnDisconnect(null);
    this.btClient.disconnect();
    this.discovery.stop();
    this.server.stop();
    const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
    if (ctx) {
      this.keepAlive.stop(ctx).catch(() => {});
    }
  }

  private async bootServices(): Promise<void> {
    const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
    if (ctx) {
      this.uinput.init(ctx);
      this.server.setUinputInjector(this.uinput);
    }
    const filesDir: string = ctx ? ctx.filesDir : '/data/storage/el2/base/haps/entry/files';
    const devName: string = deviceInfo.marketName || this.defaultHarmonyDeviceName();

    const ok: boolean = await this.server.start(filesDir, devName, DEFAULT_HTTP_PORT);
    this.serverRunning = ok;
    this.sharedFiles = this.server.listFiles();
    this.refreshPeers();

    this.discovery.configure(devName, DEFAULT_HTTP_PORT, this.geekMode);
    this.discovery.setOnPcDiscovered((pc: DiscoveredPc) => {
      const now: number = Date.now();
      const next: DiscoveredPc[] = this.discoveredPcs.filter(
        (x: DiscoveredPc) => x.host !== pc.host && (now - x.seenAt) < 60000
      );
      next.unshift(pc);
      this.discoveredPcs = next.slice(0, 6);
      if (this.pcHostInput.trim().length === 0) {
        this.pcHostInput = pc.host;
      }
    });
    await this.discovery.start();
    this.startWifiNetMonitor();

    this.keepAlive.setOnStateChange((active: boolean) => {
      this.keepAliveOn = active;
    });
    if (ctx) {
      this.keepAliveOn = await this.keepAlive.start(ctx);
    }
    this.processIncomingShares();
  }

  private formatNowHm(): string {
    const d: Date = new Date();
    const hh: string = d.getHours() < 10 ? `0${d.getHours()}` : `${d.getHours()}`;
    const mm: string = d.getMinutes() < 10 ? `0${d.getMinutes()}` : `${d.getMinutes()}`;
    const ss: string = d.getSeconds() < 10 ? `0${d.getSeconds()}` : `${d.getSeconds()}`;
    return `${hh}:${mm}:${ss}`;
  }

  private showTransferFeedback(ok: boolean, title: string, detail: string): void {
    this.transferBannerOk = ok;
    this.transferBannerTitle = title;
    this.transferBannerDetail = detail;
    this.transferBannerTime = this.formatNowHm();
    this.transferBannerVisible = true;
    this.hapticBubble('key');
  }

  private onIncomingShare(): void {
    this.processIncomingShares();
  }

  private processIncomingShares(): void {
    const seq: number = AppStorage.get<number>('incomingShareSeq') ?? 0;
    if (seq <= 0 || seq === this.lastProcessedShareSeq || !this.serverRunning) {
      return;
    }
    const uris: string[] | undefined = AppStorage.get<string[]>('incomingShareUris');
    if (!uris || uris.length === 0) {
      return;
    }
    this.lastProcessedShareSeq = seq;
    if (this.landscapePadOpen) {
      this.setLandscapeMode(false);
    }
    this.copyUrisToSharedDir(uris, 'from_phone_desktop').then((names: string[]) => {
      if (names.length > 0) {
        this.sharedFiles = this.server.listFiles();
        this.server.notifyFilesChanged();
        const summary: string = names.length === 1 ? names[0] : `${names[0]} 等 ${names.length} 个文件`;
        this.statusMsg = `已接收分享：${summary}`;
        if (this.peerCount > 0) {
          this.showTransferFeedback(true, '已发送到电脑', `${summary} · 电脑端将自动保存至接收目录`);
        } else {
          this.showTransferFeedback(true, '文件已就绪，等待电脑连接', `${summary} · 电脑连上局域网后会自动接收`);
        }
      } else {
        this.statusMsg = '无法读取该分享文件';
        this.showTransferFeedback(false, '接收分享文件失败', '未能读取外部应用传入的文件，请尝试在应用内点击「发送文件」重新选择');
      }
    });
  }

  private loadThemePreference(): void {
    try {
      const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
      if (ctx) {
        this.themePrefs = preferences.getPreferencesSync(ctx, { name: 'my_computer_ui' });
        const saved: preferences.ValueType = this.themePrefs.getSync('darkMode', false);
        this.darkMode = Boolean(saved);
        const savedHost: string = String(this.themePrefs.getSync('lastPcHost', '') ?? '');
        const savedName: string = String(this.themePrefs.getSync('lastPcName', '') ?? '');
        const savedPeerId: string = String(this.themePrefs.getSync('lastPeerId', '') ?? '');
        const savedOutTok: string = String(this.themePrefs.getSync('pcOutboundToken', '') ?? '');
        if (savedHost.length > 0) {
          this.pcHostInput = savedHost;
        }
        if (savedName.length > 0) {
          this.connectedPcName = savedName;
        }
        if (savedPeerId.length > 0) {
          this.activePeerId = savedPeerId;
          this.server.setActiveCtrlPeer(savedPeerId);
        }
        if (savedOutTok.length > 0) {
          this.pcOutboundToken = savedOutTok;
        }
        const savedHmHost: string = String(this.themePrefs.getSync('hmPeerHost', '') ?? '');
        const savedHmName: string = String(this.themePrefs.getSync('hmPeerName', '') ?? '');
        const savedHmTok: string = String(this.themePrefs.getSync('hmPeerToken', '') ?? '');
        const savedHmTlsPort: number = Number(this.themePrefs.getSync('hmPeerTlsPort', 0) ?? 0);
        const savedHmTlsSha256: string = String(this.themePrefs.getSync('hmPeerTlsSha256', '') ?? '');
        if (savedHmHost.length > 0) {
          this.hmPeerHost = savedHmHost;
        }
        if (savedHmName.length > 0) {
          this.hmPeerName = savedHmName;
        }
        if (savedHmTok.length > 0) {
          this.hmPeerToken = savedHmTok;
        }
        if (Number.isFinite(savedHmTlsPort) && savedHmTlsPort > 0 && savedHmTlsPort <= 65535 && savedHmTlsSha256.length === 64) {
          this.hmPeerTlsPort = Math.floor(savedHmTlsPort);
          this.hmPeerTlsSha256 = savedHmTlsSha256.toLowerCase();
        }
        const savedRingSilent: boolean = Boolean(this.themePrefs.getSync('ringSilentDefault', false));
        this.ringSilentDefault = savedRingSilent;
        this.ring.setDefaultSilent(savedRingSilent);
        const savedHdcPort: string = String(this.themePrefs.getSync('hdcPortInput', '') ?? '');
        if (savedHdcPort.length > 0) {
          this.hdcPortInput = savedHdcPort;
        }
        const savedFlyDpi: number = Number(this.themePrefs.getSync('flyMouseDpi', 1.2) ?? 1.2);
        if (Number.isFinite(savedFlyDpi) && savedFlyDpi >= 0.4 && savedFlyDpi <= 6.0) {
          this.opticalDpi = Math.round(savedFlyDpi * 10) / 10;
        }
        const savedFlyInvert: boolean = Boolean(this.themePrefs.getSync('flyMouseInvertAxes', false));
        this.opticalInvertAxes = savedFlyInvert;
        this.accelTracker.setDpiScale(this.opticalDpi);
        this.gyroTracker.setDpiScale(this.opticalDpi);
        this.accelTracker.setInvertAxes(this.opticalInvertAxes);
        this.gyroTracker.setInvertAxes(this.opticalInvertAxes);
        const savedPreset: string = String(this.themePrefs.getSync('bgPreset', 'aurora') ?? 'aurora');
        const savedC1: string = String(this.themePrefs.getSync('bgColor1', '#1e3a8a') ?? '#1e3a8a');
        const savedC2: string = String(this.themePrefs.getSync('bgColor2', '#6d28d9') ?? '#6d28d9');
        const savedC3: string = String(this.themePrefs.getSync('bgColor3', '#0f172a') ?? '#0f172a');
        const savedAng: number = Number(this.themePrefs.getSync('bgAngle', 135) ?? 135);
        const savedTs: number = Number(this.themePrefs.getSync('bgUpdatedAt', 0) ?? 0);
        if (this.isValidHex(savedC1) && this.isValidHex(savedC2) && this.isValidHex(savedC3)) {
          this.bgPreset = savedPreset;
          this.bgColor1 = savedC1;
          this.bgColor2 = savedC2;
          this.bgColor3 = savedC3;
          this.bgAngle = isNaN(savedAng) ? 135 : savedAng;
          this.bgUpdatedAt = isNaN(savedTs) ? 0 : savedTs;
        }
        this.applyWindowTheme();
        this.pullBgThemeFromPc();
        if (this.bgSyncTimer < 0) {
          this.bgSyncTimer = setInterval(() => {
            this.pullBgThemeFromPc();
          }, 6000);
        }
      }
    } catch (_e) {
    }
  }

  private isValidHex(v: string): boolean {
    return /^#[0-9a-fA-F]{6}$/.test(v.trim());
  }

  private persistBgThemeLocal(): void {
    try {
      if (this.themePrefs) {
        this.themePrefs.putSync('bgPreset', this.bgPreset);
        this.themePrefs.putSync('bgColor1', this.bgColor1);
        this.themePrefs.putSync('bgColor2', this.bgColor2);
        this.themePrefs.putSync('bgColor3', this.bgColor3);
        this.themePrefs.putSync('bgAngle', this.bgAngle);
        this.themePrefs.putSync('bgUpdatedAt', this.bgUpdatedAt);
        this.themePrefs.flush();
      }
    } catch (_e) {
    }
  }

  private applyBgPreset(id: string, c1: string, c2: string, c3: string, angle: number): void {
    this.bgEditingDirty = true;
    this.bgPreset = id;
    this.bgColor1 = c1;
    this.bgColor2 = c2;
    this.bgColor3 = c3;
    this.bgAngle = isNaN(angle) ? 135 : ((Math.round(angle) % 360) + 360) % 360;
    this.persistBgThemeLocal();
  }

  private resolvePcAuthToken(): string {
    const host: string = this.resolvePcThemeHost();
    // Iterate newest -> oldest so freshly paired PC token always takes priority
    for (let i = this.pairedPeers.length - 1; i >= 0; i--) {
      const p: PairedPeer = this.pairedPeers[i];
      if (p.token && p.token.length > 0 && host.length > 0 && p.host === host) {
        return p.token;
      }
    }
    for (let i = this.pairedPeers.length - 1; i >= 0; i--) {
      const p: PairedPeer = this.pairedPeers[i];
      if (p.token && p.token.length > 0) {
        return p.token;
      }
    }
    if (this.pcOutboundToken.length > 0) {
      return this.pcOutboundToken;
    }
    const liveTok: string = this.server.getActiveCtrlToken();
    if (liveTok.length > 0) {
      this.pcOutboundToken = liveTok;
      try {
        if (this.themePrefs) {
          this.themePrefs.putSync('pcOutboundToken', liveTok);
          this.themePrefs.flush();
        }
      } catch (_e) {
      }
      return liveTok;
    }
    return '';
  }

  private resolvePcThemeHost(): string {
    const h: string = this.pcHostInput.trim().replace(/^https?:\/\//, '').replace(/:\d+.*$/, '');
    if (h.length > 0 && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.0\.0\.1)/.test(h)) {
      return h;
    }
    if (this.discoveredPcs.length > 0 && this.discoveredPcs[0].host.length > 0) {
      return this.discoveredPcs[0].host;
    }
    const liveHost: string = this.server.getActiveCtrlHost().trim();
    if (liveHost.length > 0 && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.0\.0\.1)/.test(liveHost)) {
      return liveHost;
    }
    for (let i = this.pairedPeers.length - 1; i >= 0; i--) {
      const ph: string = (this.pairedPeers[i].host || '').trim();
      if (ph.length > 0 && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.0\.0\.1)/.test(ph)) {
        return ph;
      }
    }
    return '';
  }

  private buildPcApiBaseUrl(host: string): string {
    // Only use HTTPS when a verified CA cert path is configured; otherwise fall back to LAN HTTP
    // so HarmonyOS HttpRequest does not fail handshake against PC self-signed TLS certificates.
    if (this.pcTlsActive && this.pcHttpsPort > 0 && this.pcTlsCaPath.length > 0) {
      return `https://${host}:${this.pcHttpsPort}`;
    }
    return `http://${host}:19801`;
  }

  private pcTlsCaPath: string = ''; // Reserved for future PC CA certificate distribution/import

  private async pullBgThemeFromPc(): Promise<void> {
    const host: string = this.resolvePcThemeHost();
    if (host.length === 0) {
      return;
    }
    const tok: string = this.resolvePcAuthToken();
    const hdrs: Record<string, string> = {};
    if (tok.length > 0) {
      hdrs['X-MyComputer-Token'] = tok;
    }
    const req: http.HttpRequest = http.createHttp();
    try {
      const resp: http.HttpResponse = await req.request(`${this.buildPcApiBaseUrl(host)}/api/bg-theme`, {
        method: http.RequestMethod.GET,
        header: hdrs,
        caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined,
        usingProxy: false,
        connectTimeout: 1800,
        readTimeout: 2500
      });
      if (resp.responseCode === 200 && typeof resp.result === 'string') {
        const parsed: Record<string, Object> = JSON.parse(resp.result) as Record<string, Object>;
        const tObj: Record<string, Object> | undefined = parsed['theme'] as Record<string, Object> | undefined;
        if (tObj) {
          const ts: number = Number(tObj['updatedAt'] ?? 0);
          const c1: string = String(tObj['color1'] ?? '');
          const c2: string = String(tObj['color2'] ?? '');
          const c3: string = String(tObj['color3'] ?? '');
          const rawAng: Object | undefined = tObj['angle'];
          const ang: number = rawAng !== undefined && rawAng !== null ? Number(rawAng) : 135;
          const normAng: number = isNaN(ang) ? 135 : ((Math.round(ang) % 360) + 360) % 360;
          const preset: string = String(tObj['preset'] ?? 'custom');
          if (this.bgEditingDirty && ts <= this.bgUpdatedAt) {
            return;
          }
          if (this.isValidHex(c1) && this.isValidHex(c2) && this.isValidHex(c3)) {
            if (ts !== this.bgUpdatedAt || c1 !== this.bgColor1 || c2 !== this.bgColor2 || c3 !== this.bgColor3 || normAng !== this.bgAngle) {
              this.bgEditingDirty = false;
              this.bgPreset = preset;
              this.bgColor1 = c1;
              this.bgColor2 = c2;
              this.bgColor3 = c3;
              this.bgAngle = normAng;
              this.bgUpdatedAt = isNaN(ts) ? 0 : ts;
              this.persistBgThemeLocal();
            }
          }
        }
      }
    } catch (_e) {
    } finally {
      req.destroy();
    }
  }

  private showBgToast(msg: string): void {
    try {
      this.getUIContext().getPromptAction().showToast({ message: msg, duration: 2200 });
    } catch (_e) {
    }
  }

  private async saveBgThemeToPc(): Promise<void> {
    if (!this.isValidHex(this.bgColor1) || !this.isValidHex(this.bgColor2) || !this.isValidHex(this.bgColor3)) {
      this.showBgToast('请输入 6 位十六进制颜色，例如 #1e3a8a');
      return;
    }
    this.persistBgThemeLocal();
    const host: string = this.resolvePcThemeHost();
    if (host.length === 0) {
      this.bgEditingDirty = false;
      this.showBgToast('已保存在本机，连上电脑后自动同步三端');
      return;
    }
    const tok: string = this.resolvePcAuthToken();
    const hdrs: Record<string, string> = { 'Content-Type': 'application/json' };
    if (tok.length > 0) {
      hdrs['X-MyComputer-Token'] = tok;
    }
    this.bgSaveBusy = true;
    const req: http.HttpRequest = http.createHttp();
    try {
      const normAng: number = isNaN(this.bgAngle) ? 135 : ((Math.round(this.bgAngle) % 360) + 360) % 360;
      const payload: string = JSON.stringify({
        preset: this.bgPreset,
        color1: this.bgColor1.trim().toLowerCase(),
        color2: this.bgColor2.trim().toLowerCase(),
        color3: this.bgColor3.trim().toLowerCase(),
        angle: normAng,
        customOverride: this.bgPreset === 'custom'
      });
      const resp: http.HttpResponse = await req.request(`${this.buildPcApiBaseUrl(host)}/api/bg-theme`, {
        method: http.RequestMethod.POST,
        header: hdrs,
        extraData: payload,
        caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined,
        usingProxy: false,
        connectTimeout: 2000,
        readTimeout: 3000
      });
      if (resp.responseCode === 200 && typeof resp.result === 'string') {
        const parsed: Record<string, Object> = JSON.parse(resp.result) as Record<string, Object>;
        const tObj: Record<string, Object> | undefined = parsed['theme'] as Record<string, Object> | undefined;
        if (tObj) {
          this.bgUpdatedAt = Number(tObj['updatedAt'] ?? Date.now());
          this.persistBgThemeLocal();
        }
        this.bgEditingDirty = false;
        this.showBgToast('渐变背景已保存，三端自动同步生效');
      } else if (resp.responseCode === 401) {
        this.showBgToast('已本地生效，请先与电脑完成配对再同步');
      } else {
        this.showBgToast('已本地生效，同步电脑失败');
      }
    } catch (_e) {
      this.showBgToast('已本地生效，同步电脑失败');
    } finally {
      this.bgSaveBusy = false;
      req.destroy();
    }
  }

  private toggleTheme(): void {
    this.darkMode = !this.darkMode;
    this.hapticBubble('key');
    this.applyWindowTheme();
    try {
      if (this.themePrefs) {
        this.themePrefs.putSync('darkMode', this.darkMode);
        this.themePrefs.flush();
      }
    } catch (_e) {
    }
  }

  private applyWindowTheme(): void {
    try {
      const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
      if (win) {
        const bg: string = this.bgSurface();
        const barFg: string = this.darkMode ? '#FFFFFF' : '#16191E';
        win.setWindowBackgroundColor(bg);
        if (!this.isHarmonyPc()) {
          win.setWindowSystemBarProperties({
            statusBarColor: '#00000000',
            statusBarContentColor: barFg,
            navigationBarColor: '#00000000',
            navigationBarContentColor: barFg
          }).catch(() => {});
        }
      }
    } catch (_e) {
    }
  }

  private accentColor(): string { return this.isValidHex(this.bgColor1) ? this.bgColor1 : '#2563EB'; }
  private accentTintHex(alphaHex: string): string {
    const c: string = this.accentColor().replace('#', '');
    return `#${alphaHex}${c}`;
  }
  private bgSurface(): string { return this.darkMode ? '#0B0E17' : '#F4F6FA'; }
  private bgInset(): string { return this.darkMode ? '#CC141B2B' : '#DBFFFFFF'; }
  private bgInput(): string { return this.darkMode ? '#D9101624' : '#EBF8FAFC'; }
  private bgBtn(): string { return this.darkMode ? '#D91C2438' : '#EBFFFFFF'; }
  private bgBtnActive(): string { return this.accentColor(); }
  private fgBtnActive(): string { return '#FFFFFF'; }
  private fgInk(): string { return this.darkMode ? '#F6F8FC' : '#0F172A'; }
  private fgSub(): string { return this.darkMode ? '#DCE4F2' : '#1E293B'; }
  private fgMuted(): string { return this.darkMode ? '#94A3B8' : '#475569'; }
  private lineColor(): string { return this.darkMode ? '#24FFFFFF' : '#D9DCE6'; }
  private lineSubtle(): string { return this.darkMode ? '#18FFFFFF' : '#E5E8F0'; }
  private lineStrong(): string { return this.darkMode ? '#38FFFFFF' : '#C8CDD9'; }
  private signalColor(): string { return this.darkMode ? '#F43F5E' : '#CF0A2C'; }
  private signalSoft(): string { return this.darkMode ? '#33F43F5E' : '#FDF2F4'; }
  private signalBorder(): string { return this.darkMode ? '#66F43F5E' : '#F3C7CF'; }
  private okColor(): string { return this.darkMode ? '#34D399' : '#1E7A46'; }
  private okSoft(): string { return this.darkMode ? '#2210B981' : '#F2F8F4'; }
  private okBorder(): string { return this.darkMode ? '#5234D399' : '#CBE5D4'; }

  private formatLanSubtitle(): string {
    const modeLabel: string = this.keepAliveOn ? '后台保活中' : '前台模式';
    if (this.lanIp.includes('.')) {
      return `${this.lanIp}:${DEFAULT_HTTP_PORT} · ${modeLabel}`;
    }
    return `局域网端口 ${DEFAULT_HTTP_PORT} · ${modeLabel}`;
  }

  private getPeerHostLabel(peer: PairedPeer | null): string {
    if (peer !== null && peer.host && peer.host.trim().length > 0) {
      return peer.host.trim();
    }
    return '';
  }

  private getActivePeer(): PairedPeer | null {
    for (let i = 0; i < this.pairedPeers.length; i++) {
      if (this.isPeerActive(this.pairedPeers[i])) {
        return this.pairedPeers[i];
      }
    }
    return null;
  }

  private isHarmonyPc(): boolean {
    return String(deviceInfo.deviceType ?? '').toLowerCase() === '2in1';
  }

  private isHarmonyTablet(): boolean {
    return String(deviceInfo.deviceType ?? '').toLowerCase() === 'tablet';
  }

  private isWideFormFactor(): boolean {
    return this.isHarmonyTablet() || this.isHarmonyPc();
  }

  private defaultHarmonyDeviceName(): string {
    if (this.isHarmonyPc()) {
      return 'HarmonyOS 电脑';
    }
    if (this.isHarmonyTablet()) {
      return 'HarmonyOS 平板';
    }
    return 'HarmonyOS 手机';
  }

  private currentHarmonyDeviceType(): string {
    if (this.isHarmonyPc()) {
      return 'harmony_pc';
    }
    if (this.isHarmonyTablet()) {
      return 'harmony_tablet';
    }
    return 'harmony_phone';
  }

  private applyFullscreenWindowMode(enable: boolean): void {
    if (this.isHarmonyPc()) {
      return;
    }
    try {
      const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
      if (win) {
        const exitOrient: window.Orientation = this.isHarmonyTablet()
          ? window.Orientation.AUTO_ROTATION_RESTRICTED
          : window.Orientation.PORTRAIT;
        win.setPreferredOrientation(enable ? window.Orientation.AUTO_ROTATION_LANDSCAPE_RESTRICTED : exitOrient).catch(() => {});
        win.setWindowSystemBarEnable(enable ? [] : ['status', 'navigation']).catch(() => {});
      }
    } catch (_e) {
    }
  }

  private setLandscapeMode(enable: boolean): void {
    this.landscapePadOpen = enable;
    if (!enable) {
      this.showKbBar = false;
      this.padPortraitTextInput = '';
      this.releaseAllTouchpadInputs();
    }
    if (!this.isHarmonyPc()) {
      try {
        const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
        if (win) {
          if (enable) {
            win.setPreferredOrientation(window.Orientation.AUTO_ROTATION_RESTRICTED).catch(() => {});
            win.setWindowSystemBarEnable([]).catch(() => {});
          } else {
            const exitOrient: window.Orientation = this.isHarmonyTablet()
              ? window.Orientation.AUTO_ROTATION_RESTRICTED
              : window.Orientation.PORTRAIT;
            win.setPreferredOrientation(exitOrient).catch(() => {});
            win.setWindowSystemBarEnable(['status', 'navigation']).catch(() => {});
          }
        }
      } catch (_e) {
      }
    }
    this.applyWindowTheme();
    this.syncVolumeMouseKeys();
  }

  private detectWindowPortrait(areaW: number, areaH: number): boolean {
    try {
      const disp: display.Display = display.getDefaultDisplaySync();
      if (disp && disp.width > 0 && disp.height > 0) {
        return disp.height > disp.width;
      }
    } catch (_eDisp) {
    }
    try {
      const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
      if (win) {
        const rect = win.getWindowProperties().windowRect;
        if (rect && rect.width > 0 && rect.height > 0) {
          return rect.height > rect.width;
        }
      }
    } catch (_eWin) {
    }
    if (this.showKbBar && this.padIsPortrait && areaW > 0 && areaH > 0) {
      return true;
    }
    return areaH > areaW;
  }

  private toggleTouchpadOrientation(): void {
    if (this.isHarmonyPc()) {
      return;
    }
    this.releaseAllTouchpadInputs();
    if (this.padIsPortrait) {
      this.showKbBar = false;
    }
    try {
      const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
      if (win) {
        const nextOrient: window.Orientation = this.padIsPortrait
          ? window.Orientation.AUTO_ROTATION_LANDSCAPE_RESTRICTED
          : window.Orientation.PORTRAIT;
        win.setPreferredOrientation(nextOrient).catch(() => {});
      }
    } catch (_e) {
    }
  }

  private sendPortraitPadText(): void {
    const txt: string = this.padPortraitTextInput;
    if (txt.length > 0) {
      this.server.enqueuePcCommand(JSON.stringify({ type: 'text', text: txt }));
      this.padPortraitTextInput = '';
      this.showPadHud('已发送文字');
    } else {
      this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: 13, mods: [] }));
      this.showPadHud('Enter');
    }
  }

  private detectLanIp(): string {
    try {
      const info: wifiManager.IpInfo = wifiManager.getIpInfo();
      const ip: number = info.ipAddress;
      if (ip !== 0) {
        return `${(ip >>> 24) & 255}.${(ip >>> 16) & 255}.${(ip >>> 8) & 255}.${ip & 255}`;
      }
    } catch (_e) {
    }
    return '同一 Wi-Fi 或个人热点';
  }

  private async copyUrisToSharedDir(uris: string[], direction: string = 'from_phone'): Promise<string[]> {
    const destDir: string = this.server.getFilesDir();
    const savedNames: string[] = [];
    for (let i = 0; i < uris.length; i++) {
      const uri: string = uris[i];
      const parts: string[] = uri.split('/');
      let rawName: string = parts.length > 0 ? parts[parts.length - 1] : `share_${Date.now()}_${i}`;
      try {
        rawName = decodeURIComponent(rawName);
      } catch (_e) {
      }
      const baseClean: string = rawName
        .replace(/[\x00-\x1f\x7f]/g, '')
        .replace(/[\\/:*?"<>|]/g, '_')
        .replace(/\.\./g, '_')
        .replace(/[ .]+$/g, '') || `share_${Date.now()}_${i}`;
      let cleanName: string = baseClean;
      const dotIdx: number = baseClean.lastIndexOf('.');
      const stem: string = dotIdx > 0 ? baseClean.substring(0, dotIdx) : baseClean;
      const ext: string = dotIdx > 0 ? baseClean.substring(dotIdx) : '';
      for (let seq = 1; seq <= 999; seq++) {
        try {
          if (!fileIo.accessSync(`${destDir}/${cleanName}`)) {
            break;
          }
        } catch (_ae) {
          break;
        }
        cleanName = `${stem}_${seq}${ext}`;
      }
      const dest: string = `${destDir}/${cleanName}`;
      const partDest: string = `${dest}.part`;
      let srcFile: fileIo.File | null = null;
      let dstFile: fileIo.File | null = null;
      let ok: boolean = false;
      try {
        srcFile = await fileIo.open(uri, fileIo.OpenMode.READ_ONLY);
        dstFile = await fileIo.open(
          partDest,
          fileIo.OpenMode.CREATE | fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC
        );
        const buf: ArrayBuffer = new ArrayBuffer(65536);
        let off: number = 0;
        while (true) {
          const n: number = await fileIo.read(srcFile.fd, buf, { offset: off });
          if (n <= 0) {
            break;
          }
          await fileIo.write(dstFile.fd, buf.slice(0, n));
          off += n;
        }
        ok = true;
      } catch (_e) {
      } finally {
        if (srcFile !== null) {
          try {
            fileIo.closeSync(srcFile.fd);
          } catch (_ce) {
          }
        }
        if (dstFile !== null) {
          try {
            fileIo.closeSync(dstFile.fd);
          } catch (_ce) {
          }
        }
      }
      if (ok) {
        try {
          fileIo.renameSync(partDest, dest);
          this.server.markFileOrigin(cleanName, direction);
          savedNames.push(cleanName);
        } catch (_re) {
          try {
            fileIo.unlinkSync(partDest);
          } catch (_ue) {
          }
        }
      } else {
        try {
          fileIo.unlinkSync(partDest);
        } catch (_ue) {
        }
      }
    }
    return savedNames;
  }

  private async pickDocsToPC(): Promise<void> {
    try {
      const docPicker: picker.DocumentViewPicker = new picker.DocumentViewPicker();
      const uris: string[] = await docPicker.select({ maxSelectNumber: 9 });
      if (!uris || uris.length === 0) {
        return;
      }
      const added: string[] = await this.copyUrisToSharedDir(uris, 'from_phone_desktop');
      this.sharedFiles = this.server.listFiles();
      this.server.notifyFilesChanged();
      if (added.length > 0) {
        const summary: string = added.length === 1 ? added[0] : `${added[0]} 等 ${added.length} 个文件`;
        this.statusMsg = `已直传 ${added.length} 个文件到电脑`;
        this.showTransferFeedback(true, this.peerCount > 0 ? '已发送到电脑' : '文件已就绪，等待电脑连接', summary);
      }
    } catch (err) {
      this.statusMsg = `选文件取消: ${String(err)}`;
    }
  }

  private async pickPhotosToPC(): Promise<void> {
    try {
      const photoPicker: photoAccessHelper.PhotoViewPicker = new photoAccessHelper.PhotoViewPicker();
      const opts: photoAccessHelper.PhotoSelectOptions = new photoAccessHelper.PhotoSelectOptions();
      opts.MIMEType = photoAccessHelper.PhotoViewMIMETypes.IMAGE_VIDEO_TYPE;
      opts.maxSelectNumber = 9;
      const result: photoAccessHelper.PhotoSelectResult = await photoPicker.select(opts);
      if (!result || !result.photoUris || result.photoUris.length === 0) {
        return;
      }
      const added: string[] = await this.copyUrisToSharedDir(result.photoUris, 'from_phone_desktop');
      this.sharedFiles = this.server.listFiles();
      this.server.notifyFilesChanged();
      if (added.length > 0) {
        const summary: string = added.length === 1 ? added[0] : `${added[0]} 等 ${added.length} 项媒体`;
        this.statusMsg = `已直传 ${added.length} 张照片/视频到电脑`;
        this.showTransferFeedback(true, this.peerCount > 0 ? '照片已发送到电脑' : '照片已就绪，等待电脑连接', summary);
      }
    } catch (err) {
      this.statusMsg = `选相册取消: ${String(err)}`;
    }
  }

  private async exportFileToSystem(name: string): Promise<void> {
    let srcFile: fileIo.File | null = null;
    let dstFile: fileIo.File | null = null;
    try {
      const docPicker: picker.DocumentViewPicker = new picker.DocumentViewPicker();
      const opts: picker.DocumentSaveOptions = new picker.DocumentSaveOptions();
      opts.newFileNames = [name];
      const uris: string[] = await docPicker.save(opts);
      if (!uris || uris.length === 0) {
        return;
      }
      const srcPath: string = `${this.server.getFilesDir()}/${name}`;
      srcFile = await fileIo.open(srcPath, fileIo.OpenMode.READ_ONLY);
      dstFile = await fileIo.open(uris[0], fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC);
      const buf: ArrayBuffer = new ArrayBuffer(65536);
      let off: number = 0;
      while (true) {
        const n: number = await fileIo.read(srcFile.fd, buf, { offset: off });
        if (n <= 0) {
          break;
        }
        await fileIo.write(dstFile.fd, buf.slice(0, n));
        off += n;
      }
      this.statusMsg = `已导出到系统文件: ${name}`;
    } catch (err) {
      this.statusMsg = `导出取消或失败: ${String(err)}`;
    } finally {
      if (srcFile !== null) {
        try {
          fileIo.closeSync(srcFile.fd);
        } catch (_ce) {
        }
      }
      if (dstFile !== null) {
        try {
          fileIo.closeSync(dstFile.fd);
        } catch (_ce) {
        }
      }
    }
  }

  private formatSize(bytes: number): string {
    if (bytes < 1024) {
      return `${bytes} B`;
    }
    if (bytes < 1024 * 1024) {
      return `${(bytes / 1024).toFixed(1)} KB`;
    }
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  private isPeerActive(peer: PairedPeer): boolean {
    if (this.activePeerId.length > 0) {
      return peer.id === this.activePeerId;
    }
    return this.connectedPcName.length === 0 || peer.name === this.connectedPcName;
  }

  private isPeerOnline(peerId: string): boolean {
    return this.connectedPeerIds.indexOf(peerId) >= 0 || this.server.isPeerConnected(peerId);
  }

  private refreshPeers(): void {
    this.pairedPeers = this.pairing.getPeers();
    this.peerCount = this.pairedPeers.length;
    this.connectedPeerIds = this.server.getConnectedPeerIds();
    if (this.activePeerId.length > 0 && this.pairing.findPeerById(this.activePeerId) === null) {
      this.activePeerId = '';
    }
    if (this.activePeerId.length === 0 && this.pairedPeers.length > 0) {
      let matched: PairedPeer | null = null;
      if (this.connectedPcName.length > 0) {
        for (let i = 0; i < this.pairedPeers.length; i++) {
          if (this.pairedPeers[i].name === this.connectedPcName) {
            matched = this.pairedPeers[i];
            break;
          }
        }
      }
      if (matched !== null) {
        this.activePeerId = matched.id;
        this.server.setActiveCtrlPeer(matched.id);
      }
    }
  }

  private isPrivateLanHostPort(hostPort: string): boolean {
    const cleaned: string = hostPort.trim();
    if (cleaned.length === 0) {
      return false;
    }
    let ip: string = cleaned;
    const colonIdx: number = cleaned.indexOf(':');
    if (colonIdx >= 0) {
      ip = cleaned.substring(0, colonIdx);
      const portStr: string = cleaned.substring(colonIdx + 1);
      if (!/^\d{1,5}$/.test(portStr)) {
        return false;
      }
      const p: number = Number(portStr);
      if (p < 1 || p > 65535) {
        return false;
      }
    }
    const parts: string[] = ip.split('.');
    if (parts.length !== 4) {
      return false;
    }
    const oct: number[] = [];
    for (let i = 0; i < 4; i++) {
      if (!/^\d{1,3}$/.test(parts[i])) {
        return false;
      }
      const v: number = Number(parts[i]);
      if (v < 0 || v > 255) {
        return false;
      }
      oct.push(v);
    }
    if (oct[0] === 10) return true;
    if (oct[0] === 192 && oct[1] === 168) return true;
    if (oct[0] === 172 && oct[1] >= 16 && oct[1] <= 31) return true;
    if (oct[0] === 127 && oct[1] === 0 && oct[2] === 0 && oct[3] === 1) return true;
    return false;
  }

  private async postPairHarmony(url: string, payload: string): Promise<string> {
    const req: http.HttpRequest = http.createHttp();
    try {
      const resp: http.HttpResponse = await req.request(url, {
        method: http.RequestMethod.POST,
        header: { 'Content-Type': 'application/json' },
        extraData: payload,
        caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined,
        usingProxy: false,
        connectTimeout: 2500,
        readTimeout: 3500
      });
      if (resp.responseCode === 200) {
        const bodyStr: string = typeof resp.result === 'string' ? resp.result : '';
        try {
          const parsed: Record<string, Object> = JSON.parse(bodyStr) as Record<string, Object>;
          if (parsed['ok']) {
            return `OK:${String(parsed['pcName'] ?? 'Windows PC')}`;
          }
          return `ERR:${String(parsed['error'] ?? '配对失败')}`;
        } catch (_je) {
          return 'OK:Windows PC';
        }
      }
      if (resp.responseCode === 400 || resp.responseCode === 403 || resp.responseCode === 429) {
        const errBody: string = typeof resp.result === 'string' ? resp.result : '';
        try {
          const parsedErr: Record<string, Object> = JSON.parse(errBody) as Record<string, Object>;
          if (parsedErr['error']) {
            return `ERR:${String(parsedErr['error'])}`;
          }
        } catch (_pe) {
        }
        if (resp.responseCode === 403) {
          return 'ERR:配对码错误，请核对电脑端显示的 6 位数字';
        }
        return `ERR:配对请求被拒绝 (HTTP ${resp.responseCode})`;
      }
      return `NET:HTTP ${resp.responseCode}`;
    } catch (_e) {
      return 'NET:无法连接电脑：请确认与电脑在同一 Wi-Fi，并在电脑端首页点「一键放行防火墙」';
    } finally {
      req.destroy();
    }
  }

  private async scanPcQrCode(): Promise<void> {
    if (this.pcPairBusy) {
      return;
    }
    if (!canIUse('SystemCapability.Multimedia.Scan.ScanBarcode')) {
      this.statusMsg = '当前设备不支持相机扫码，请手动输入局域网 IP 与配对码';
      return;
    }
    const ctx: common.UIAbilityContext | undefined = AppStorage.get<common.UIAbilityContext>('abilityContext');
    if (!ctx) {
      this.statusMsg = '无法获取页面上下文，请重试';
      return;
    }
    try {
      const options: scanBarcode.ScanOptions = {
        scanTypes: [scanCore.ScanType.QR_CODE],
        enableMultiMode: false,
        enableAlbum: true
      };
      const result: scanBarcode.ScanResult = await scanBarcode.startScanForResult(ctx, options);
      const raw: string = String(result.originalValue ?? '').trim();
      if (raw.length === 0) {
        this.statusMsg = '未识别到二维码内容';
        return;
      }
      let host: string = '';
      let pin: string = '';
      let httpsPort: number = 0;
      let tlsFp: string = '';
      if (raw.startsWith('{')) {
        try {
          const obj: Record<string, Object> = JSON.parse(raw) as Record<string, Object>;
          host = String(obj['ip'] ?? obj['host'] ?? '').trim();
          const portVal: string = String(obj['port'] ?? '').trim();
          if (host.length > 0 && portVal.length > 0 && !host.includes(':')) {
            host = `${host}:${portVal}`;
          }
          pin = String(obj['pin'] ?? '').trim();
          const hpRaw: number = Number(obj['https'] ?? obj['httpsPort'] ?? 0);
          if (!Number.isNaN(hpRaw) && hpRaw > 0 && hpRaw <= 65535) {
            httpsPort = Math.floor(hpRaw);
          }
          tlsFp = String(obj['fp'] ?? obj['tlsFingerprint'] ?? '').trim().toUpperCase();
        } catch (_je) {
        }
      } else {
        const hostMatch: RegExpMatchArray | null = raw.match(/^https?:\/\/([^/?#]+)/i);
        if (hostMatch && hostMatch[1]) {
          host = hostMatch[1].trim();
        }
        const pinMatch: RegExpMatchArray | null = raw.match(/[?&]pin=(\d{6})(?:&|#|$)/i);
        if (pinMatch && pinMatch[1]) {
          pin = pinMatch[1].trim();
        }
        const hpMatch: RegExpMatchArray | null = raw.match(/[?&]https=(\d{2,5})(?:&|#|$)/i);
        if (hpMatch && hpMatch[1]) {
          httpsPort = parseInt(hpMatch[1], 10);
        }
        const fpMatch: RegExpMatchArray | null = raw.match(/[?&]fp=([0-9a-fA-F]{64})(?:&|#|$)/i);
        if (fpMatch && fpMatch[1]) {
          tlsFp = fpMatch[1].trim().toUpperCase();
        }
      }
      if (host.length === 0 || !/^\d{6}$/.test(pin)) {
        this.statusMsg = '二维码不是有效的 My Computer 配对码';
        return;
      }
      if (!this.isPrivateLanHostPort(host)) {
        this.statusMsg = '安全拦截：仅允许配对局域网内网 IP 地址';
        return;
      }
      this.pcHostInput = host;
      this.pcPinInput = pin;
      this.pcHttpsPort = httpsPort;
      this.pcTlsFp = tlsFp;
      this.statusMsg = `已扫码识别电脑 (${host})，正在配对...`;
      await this.pairWithPcByPin();
    } catch (err) {
      const msg: string = String(err ?? '');
      if (msg.includes('1000500002')) {
        this.statusMsg = '已取消扫码';
      } else {
        this.statusMsg = '扫码配对未完成，可手动输入 6 位配对码';
      }
    }
  }

  private async pairWithPcByPin(): Promise<void> {
    const pin: string = this.pcPinInput.trim();
    if (!/^\d{6}$/.test(pin)) {
      this.statusMsg = '请输入电脑端显示的 6 位数字配对码';
      return;
    }
    if (this.pcPairBusy) {
      return;
    }
    this.pcPairBusy = true;
    this.statusMsg = '正在连接电脑...';
    this.hapticBubble('key');

    try {
      const rawHost: string = this.pcHostInput.trim().replace(/^https?:\/\//, '').replace(/\/.*$/, '');
      if (rawHost.length === 0) {
        this.statusMsg = '请输入电脑端显示的局域网 IP 地址';
        return;
      }
      if (!this.isPrivateLanHostPort(rawHost)) {
        this.statusMsg = '安全拦截：仅允许配对局域网内网 IP 地址';
        return;
      }
      const hostOnly: string = rawHost.includes(':') ? rawHost.split(':')[0] : rawHost;
      const candidates: string[] = [];
      if (this.pcHttpsPort > 0 && this.pcTlsCaPath.length > 0) {
        candidates.push(`https://${hostOnly}:${this.pcHttpsPort}`);
      }
      candidates.push(rawHost.includes(':') ? `http://${rawHost}` : `http://${rawHost}:19801`);

      this.lanIp = this.detectLanIp();
      const validIp: string = /^(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)$/.test(this.lanIp)
        ? this.lanIp
        : '';
      const peer: PairedPeer = this.pairing.createPendingPcPeer('Windows PC');
      const devName: string = (deviceInfo.marketName && deviceInfo.marketName.length > 0)
        ? deviceInfo.marketName
        : this.defaultHarmonyDeviceName();
      const payload: string = JSON.stringify({
        pin: pin,
        token: peer.token,
        deviceName: devName,
        deviceType: this.currentHarmonyDeviceType(),
        phoneIp: validIp,
        phonePort: DEFAULT_HTTP_PORT
      });

      let lastErr: string = '无法连接电脑，请确认电脑端已启动';
      let okPc: string = '';
      let matchedHost: string = rawHost;
      let usedHttps: boolean = false;
      for (let i = 0; i < candidates.length; i++) {
        const res: string = await this.postPairHarmony(`${candidates[i]}/api/pair_harmony`, payload);
        if (res.startsWith('OK:')) {
          okPc = res.substring(3);
          usedHttps = candidates[i].startsWith('https://');
          matchedHost = candidates[i].replace(/^https?:\/\//, '').replace(/:19801$/, '').replace(/:19802$/, '');
          break;
        }
        if (res.startsWith('ERR:')) {
          lastErr = res.substring(4);
          break;
        }
        lastErr = res.substring(4);
      }

      if (okPc.length > 0) {
        this.pcPinInput = '';
        this.pcHostInput = matchedHost.length > 0 ? matchedHost : this.pcHostInput.trim();
        this.pcTlsActive = usedHttps;
        this.pairing.commitPcPeer(peer, okPc, this.pcHostInput);
        this.pcOutboundToken = peer.token;
        this.connectedPcName = okPc;
        this.activePeerId = peer.id;
        this.server.setActiveCtrlPeer(peer.id);
        this.pairedPeers = this.pairing.getPeers();
        this.peerCount = this.pairedPeers.length;
        this.statusMsg = usedHttps ? `已通过 HTTPS 加密配对电脑：${okPc}` : `已配对电脑：${okPc}`;
        this.showAddPcModal = false;
        try {
          if (this.themePrefs) {
            this.themePrefs.putSync('lastPcHost', this.pcHostInput);
            this.themePrefs.putSync('lastPcName', okPc);
            this.themePrefs.putSync('lastPeerId', peer.id);
            this.themePrefs.putSync('pcOutboundToken', peer.token);
            this.themePrefs.flush();
          }
        } catch (_pe) {
        }
        this.hapticBubble('click');
      } else {
        this.statusMsg = lastErr;
      }
    } finally {
      this.pcPairBusy = false;
    }
  }

  private async pairHarmonyPeer(): Promise<void> {
    const rawHost: string = this.hmPeerHost.trim().replace(/^https?:\/\//, '').replace(/\/.*$/, '');
    const pin: string = this.hmPeerPin.trim();
    if (rawHost.length === 0) {
      this.hmPeerMsg = '请输入对方鸿蒙设备的局域网 IP';
      return;
    }
    if (!this.isPrivateLanHostPort(rawHost)) {
      this.hmPeerMsg = '安全拦截：仅允许连接局域网私有 IP';
      return;
    }
    if (!/^\d{6}$/.test(pin)) {
      this.hmPeerMsg = '请输入对方显示的 6 位配对码';
      return;
    }
    if (this.hmPeerBusy) {
      return;
    }
    this.hmPeerBusy = true;
    this.hmPeerMsg = '正在配对鸿蒙设备...';
    const hostOnly: string = rawHost.includes(':') ? rawHost.split(':')[0] : rawHost;
    const req: http.HttpRequest = http.createHttp();
    try {
      const devName: string = (deviceInfo.marketName && deviceInfo.marketName.length > 0)
        ? deviceInfo.marketName
        : this.defaultHarmonyDeviceName();
      const resp: http.HttpResponse = await req.request(`http://${hostOnly}:${DEFAULT_HTTP_PORT}/api/pair`, {
        method: http.RequestMethod.POST,
        header: { 'Content-Type': 'application/json' },
        extraData: JSON.stringify({ pin: pin, name: devName }),
        usingProxy: false,
        connectTimeout: 4000,
        readTimeout: 5000
      });
      if (resp.responseCode === 200) {
        const parsed: HarmonyPairResp = JSON.parse(String(resp.result ?? '{}')) as HarmonyPairResp;
        if (parsed.ok && parsed.token && parsed.token.length > 0) {
          this.hmPeerHost = hostOnly;
          this.hmPeerToken = parsed.token;
          this.hmPeerName = (parsed.device && parsed.device.length > 0) ? parsed.device : hostOnly;
          const advTlsPort: number = typeof parsed.tlsPort === 'number' ? Math.floor(parsed.tlsPort) : 0;
          const advTlsFp: string = typeof parsed.tlsCertSha256 === 'string'
            ? parsed.tlsCertSha256.replace(/[^a-fA-F0-9]/g, '').toLowerCase()
            : '';
          if (advTlsPort > 0 && advTlsPort <= 65535 && advTlsFp.length === 64) {
            this.hmPeerTlsPort = advTlsPort;
            this.hmPeerTlsSha256 = advTlsFp;
          } else {
            this.hmPeerTlsPort = 0;
            this.hmPeerTlsSha256 = '';
          }
          this.hmPeerPin = '';
          this.hmPeerMsg = `已直连：${this.hmPeerName}`;
          if (this.themePrefs) {
            try {
              this.themePrefs.putSync('hmPeerHost', this.hmPeerHost);
              this.themePrefs.putSync('hmPeerName', this.hmPeerName);
              this.themePrefs.putSync('hmPeerToken', this.hmPeerToken);
              this.themePrefs.putSync('hmPeerTlsPort', this.hmPeerTlsPort);
              this.themePrefs.putSync('hmPeerTlsSha256', this.hmPeerTlsSha256);
              this.themePrefs.flush();
            } catch (_pe) {
            }
          }
          this.hapticBubble('click');
          await this.refreshHarmonyPeerFiles();
        } else {
          this.hmPeerMsg = parsed.error ?? '配对失败';
        }
      } else if (resp.responseCode === 403) {
        this.hmPeerMsg = '配对码不正确，请核对对方 6 位配对码';
      } else {
        this.hmPeerMsg = `配对失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '无法连接对方鸿蒙设备（请确认对方在前台打开 My Computer 且在同一 Wi-Fi）';
    } finally {
      req.destroy();
      this.hmPeerBusy = false;
    }
  }

  private disconnectHarmonyPeer(): void {
    this.hmControlActive = false;
    this.server.setRemoteHarmonyControl('', '', false, 0, '');
    this.hmPeerToken = '';
    this.hmPeerName = '';
    this.hmPeerTlsPort = 0;
    this.hmPeerTlsSha256 = '';
    this.hmPeerFiles = [];
    this.hmPeerMsg = '已断开鸿蒙直连';
    if (this.themePrefs) {
      try {
        this.themePrefs.putSync('hmPeerToken', '');
        this.themePrefs.putSync('hmPeerName', '');
        this.themePrefs.putSync('hmPeerTlsPort', 0);
        this.themePrefs.putSync('hmPeerTlsSha256', '');
        this.themePrefs.flush();
      } catch (_pe) {
      }
    }
  }

  private setRingSilentPreference(silent: boolean): void {
    this.ringSilentDefault = silent;
    this.ring.setDefaultSilent(silent);
    if (this.themePrefs) {
      try {
        this.themePrefs.putSync('ringSilentDefault', silent);
        this.themePrefs.flush();
      } catch (_pe) {
      }
    }
  }

  private async connectLocalHdc(): Promise<void> {
    if (this.hdcBusy) {
      return;
    }
    this.hdcBusy = true;
    const rawPort: string = this.hdcPortInput.trim();
    const parsedPort: number = /^\d+$/.test(rawPort) ? parseInt(rawPort, 10) : 0;
    this.hdcStatusMsg = parsedPort > 0 ? `正在连接 127.0.0.1:${parsedPort}...` : '正在自动探测本机无线调试端口...';
    try {
      const st: UinputStatus = await this.uinput.connectLocal(parsedPort);
      this.hdcConnected = st.connected;
      this.hdcStatusMsg = st.status;
      if (st.port > 0) {
        this.hdcPortInput = String(st.port);
        if (this.themePrefs) {
          try {
            this.themePrefs.putSync('hdcPortInput', this.hdcPortInput);
            this.themePrefs.flush();
          } catch (_pe) {
          }
        }
      }
      if (st.connected) {
        this.hapticBubble('click');
      }
    } catch (err) {
      this.hdcConnected = false;
      this.hdcStatusMsg = `连接异常: ${String(err)}`;
    } finally {
      this.hdcBusy = false;
    }
  }

  private disconnectLocalHdc(): void {
    const st: UinputStatus = this.uinput.disconnect();
    this.hdcConnected = st.connected;
    this.hdcStatusMsg = st.status;
  }

  private toggleHarmonyRemoteControl(): void {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0) {
      this.hmPeerMsg = '请先配对并直连一台鸿蒙电脑';
      return;
    }
    this.hmControlActive = !this.hmControlActive;
    this.server.setRemoteHarmonyControl(
      this.hmPeerHost,
      this.hmPeerToken,
      this.hmControlActive,
      this.hmPeerTlsPort,
      this.hmPeerTlsSha256
    );
    if (this.hmControlActive) {
      this.hmPeerMsg = `已开启触控板/键盘遥控鸿蒙电脑 (${this.hmPeerName || this.hmPeerHost})`;
      this.showSettings = false;
      this.hapticBubble('click');
    } else {
      this.hmPeerMsg = '已切回常规 Windows 键鼠控制';
    }
  }

  private persistHarmonyPeerTls(port: number, fp: string): boolean {
    const cleanPort: number = Math.floor(port);
    const cleanFp: string = (fp || '').replace(/[^a-fA-F0-9]/g, '').toLowerCase();
    if (cleanPort <= 0 || cleanPort > 65535 || cleanFp.length !== 64) {
      return false;
    }
    this.hmPeerTlsPort = cleanPort;
    this.hmPeerTlsSha256 = cleanFp;
    if (this.themePrefs) {
      try {
        this.themePrefs.putSync('hmPeerTlsPort', this.hmPeerTlsPort);
        this.themePrefs.putSync('hmPeerTlsSha256', this.hmPeerTlsSha256);
        this.themePrefs.flush();
      } catch (_pe) {
      }
    }
    if (this.hmControlActive) {
      this.server.setRemoteHarmonyControl(
        this.hmPeerHost,
        this.hmPeerToken,
        this.hmControlActive,
        this.hmPeerTlsPort,
        this.hmPeerTlsSha256
      );
    }
    return true;
  }

  private async refreshHarmonyPeerTlsFromInfo(): Promise<boolean> {
    if (this.hmPeerHost.length === 0) {
      return false;
    }
    const req: http.HttpRequest = http.createHttp();
    try {
      const resp: http.HttpResponse = await req.request(`http://${this.hmPeerHost}:${DEFAULT_HTTP_PORT}/api/info`, {
        method: http.RequestMethod.GET,
        usingProxy: false,
        connectTimeout: 2500,
        readTimeout: 3000
      });
      if (resp.responseCode === 200) {
        const parsed: Record<string, Object> = JSON.parse(String(resp.result ?? '{}')) as Record<string, Object>;
        const advPort: number = typeof parsed['tlsPort'] === 'number' ? Math.floor(parsed['tlsPort'] as number) : 0;
        const advFp: string = typeof parsed['tlsCertSha256'] === 'string' ? (parsed['tlsCertSha256'] as string) : '';
        return this.persistHarmonyPeerTls(advPort, advFp);
      }
    } catch (_e) {
    } finally {
      req.destroy();
    }
    return false;
  }

  private async requestHarmonyPeer(
    method: http.RequestMethod,
    path: string,
    extraHeaders: Record<string, string>,
    body: string | ArrayBuffer | null,
    connectTimeoutMs: number = 4000,
    readTimeoutMs: number = 5000,
    expectBinary: boolean = false
  ): Promise<PinnedTlsHttpResponse> {
    const methodStr: string = method === http.RequestMethod.POST ? 'POST' : 'GET';
    if (this.hmPeerTlsPort > 0 && this.hmPeerTlsSha256.length === 64) {
      // Never downgrade to plaintext 19810 once Harmony peer TLS is pinned/locked
      return await this.server.requestPinnedTlsHttp(
        this.hmPeerHost,
        this.hmPeerTlsPort,
        this.hmPeerTlsSha256,
        methodStr,
        path,
        this.hmPeerToken,
        extraHeaders,
        body,
        readTimeoutMs,
        expectBinary
      );
    }
    const req: http.HttpRequest = http.createHttp();
    try {
      const reqHeaders: Record<string, string> = {
        'X-MyComputer-Token': this.hmPeerToken
      };
      const keys: string[] = Object.keys(extraHeaders);
      for (let i = 0; i < keys.length; i++) {
        const k: string = keys[i];
        reqHeaders[k] = extraHeaders[k];
      }
      const resp: http.HttpResponse = await req.request(`http://${this.hmPeerHost}:${DEFAULT_HTTP_PORT}${path}`, {
        method: method,
        header: reqHeaders,
        extraData: body !== null ? body : undefined,
        expectDataType: expectBinary ? http.HttpDataType.ARRAY_BUFFER : http.HttpDataType.STRING,
        usingProxy: false,
        connectTimeout: connectTimeoutMs,
        readTimeout: readTimeoutMs
      });
      if (resp.responseCode === 426) {
        let upgraded: boolean = false;
        try {
          let bodyText: string = '';
          if (typeof resp.result === 'string') {
            bodyText = resp.result;
          } else if (resp.result instanceof ArrayBuffer) {
            const bytes: Uint8Array = new Uint8Array(resp.result);
            const lim: number = Math.min(bytes.length, 4096);
            for (let bi = 0; bi < lim; bi++) {
              bodyText += String.fromCharCode(bytes[bi]);
            }
          }
          if (bodyText.length > 0) {
            const parsed: Record<string, Object> = JSON.parse(bodyText) as Record<string, Object>;
            const advPort: number = typeof parsed['tlsPort'] === 'number' ? Math.floor(parsed['tlsPort'] as number) : 0;
            const advFp: string = typeof parsed['tlsCertSha256'] === 'string' ? (parsed['tlsCertSha256'] as string) : '';
            upgraded = this.persistHarmonyPeerTls(advPort, advFp);
          }
        } catch (_pe) {
        }
        if (!upgraded) {
          upgraded = await this.refreshHarmonyPeerTlsFromInfo();
        }
        if (upgraded && this.hmPeerTlsPort > 0 && this.hmPeerTlsSha256.length === 64) {
          return await this.server.requestPinnedTlsHttp(
            this.hmPeerHost,
            this.hmPeerTlsPort,
            this.hmPeerTlsSha256,
            methodStr,
            path,
            this.hmPeerToken,
            extraHeaders,
            body,
            readTimeoutMs,
            expectBinary
          );
        }
      }
      if (expectBinary) {
        const buf: ArrayBuffer = resp.result instanceof ArrayBuffer ? resp.result : new ArrayBuffer(0);
        return { responseCode: resp.responseCode, text: '', bodyBytes: buf };
      }
      return { responseCode: resp.responseCode, text: String(resp.result ?? ''), bodyBytes: new ArrayBuffer(0) };
    } finally {
      req.destroy();
    }
  }

  private async ringHarmonyPeer(action: string): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0 || this.hmPeerBusy) {
      return;
    }
    this.hmPeerBusy = true;
    try {
      const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
        http.RequestMethod.POST,
        '/api/ring',
        { 'Content-Type': 'application/json' },
        JSON.stringify({
          action: action,
          duration: 25,
          silent: this.ringSilentDefault
        }),
        3500,
        4500,
        false
      );
      if (resp.responseCode === 200) {
        this.hmPeerMsg = action === 'stop'
          ? '已停止对方响铃查找'
          : (this.ringSilentDefault ? '已向对方发送静音震动查找' : '已向对方发送声音 + 震动响铃查找');
        this.hapticBubble('click');
      } else {
        this.hmPeerMsg = `响铃查找失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '无法连接对方鸿蒙设备';
    } finally {
      this.hmPeerBusy = false;
    }
  }

  private async pullHarmonyPeerClipboard(): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0 || this.hmPeerBusy) {
      return;
    }
    this.hmPeerBusy = true;
    this.hmPeerMsg = '正在拉取对方剪贴板...';
    try {
      const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
        http.RequestMethod.GET,
        '/api/clipboard/latest',
        {},
        null,
        4000,
        5000,
        false
      );
      if (resp.responseCode === 200) {
        const parsed: HarmonyClipResp = JSON.parse(resp.text || '{}') as HarmonyClipResp;
        const txt: string = parsed.text ?? '';
        if (txt.length === 0) {
          this.hmPeerMsg = '对方剪贴板为空';
        } else {
          const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
          const data: pasteboard.PasteData = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, txt);
          await pb.setData(data);
          this.lastClipboard = txt;
          const preview: string = txt.length > 28 ? `${txt.substring(0, 28)}...` : txt;
          this.hmPeerMsg = `已复制到本机：${preview}`;
          this.hapticBubble('click');
        }
      } else if (resp.responseCode === 401) {
        this.hmPeerMsg = '鉴权失效，请重新配对';
      } else {
        this.hmPeerMsg = `拉取剪贴板失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '无法连接对方鸿蒙设备';
    } finally {
      this.hmPeerBusy = false;
    }
  }

  private async pushHarmonyPeerClipboard(): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0 || this.hmPeerBusy) {
      return;
    }
    this.hmPeerBusy = true;
    this.hmPeerMsg = '正在发送本机剪贴板...';
    try {
      let txt: string = this.lastClipboard;
      try {
        const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
        const data: pasteboard.PasteData = await pb.getData();
        const plain: string = data.getPrimaryText();
        if (plain && plain.length > 0) {
          txt = plain;
        }
      } catch (_pe) {
      }
      if (txt.length === 0) {
        this.hmPeerMsg = '本机剪贴板为空';
        return;
      }
      const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
        http.RequestMethod.POST,
        '/api/clipboard',
        { 'Content-Type': 'application/json' },
        JSON.stringify({ text: txt }),
        4000,
        5000,
        false
      );
      if (resp.responseCode === 200) {
        this.hmPeerMsg = `已发送到对方剪贴板（${txt.length} 字）`;
        this.hapticBubble('click');
      } else if (resp.responseCode === 401) {
        this.hmPeerMsg = '鉴权失效，请重新配对';
      } else {
        this.hmPeerMsg = `发送失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '无法连接对方鸿蒙设备';
    } finally {
      this.hmPeerBusy = false;
    }
  }

  private async refreshHarmonyPeerFiles(): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0) {
      return;
    }
    try {
      const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
        http.RequestMethod.GET,
        '/api/files/list',
        {},
        null,
        4000,
        5000,
        false
      );
      if (resp.responseCode === 200) {
        const parsed: HarmonyFilesResp = JSON.parse(resp.text || '{}') as HarmonyFilesResp;
        this.hmPeerFiles = Array.isArray(parsed.files) ? parsed.files : [];
        this.hmPeerMsg = this.hmPeerFiles.length > 0
          ? `对方共有 ${this.hmPeerFiles.length} 个共享文件`
          : '对方暂无共享文件';
      } else if (resp.responseCode === 401) {
        this.hmPeerMsg = '鉴权失效，请重新配对';
      } else {
        this.hmPeerMsg = `获取文件列表失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '无法连接对方鸿蒙设备';
    }
  }

  private async downloadHarmonyPeerFile(name: string): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0 || this.hmPeerBusy) {
      return;
    }
    this.hmPeerBusy = true;
    this.hmPeerMsg = `正在下载：${name}`;
    let dstFile: fileIo.File | null = null;
    try {
      const enc: string = encodeURIComponent(name);
      const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
        http.RequestMethod.GET,
        `/api/files/download?name=${enc}`,
        {},
        null,
        5000,
        60000,
        true
      );
      if (resp.responseCode === 200 && resp.bodyBytes.byteLength >= 0) {
        const cleanName: string = name.replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').trim() || `file_${Date.now()}`;
        const dest: string = `${this.server.getFilesDir()}/${cleanName}`;
        dstFile = await fileIo.open(dest, fileIo.OpenMode.CREATE | fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC);
        await fileIo.write(dstFile.fd, resp.bodyBytes);
        this.sharedFiles = this.server.listFiles();
        this.server.notifyFilesChanged();
        this.hmPeerMsg = `已下载到本地共享目录：${cleanName}`;
        this.hapticBubble('click');
      } else {
        this.hmPeerMsg = `下载失败 (HTTP ${resp.responseCode})`;
      }
    } catch (_e) {
      this.hmPeerMsg = '下载失败：连接中断或文件过大';
    } finally {
      if (dstFile !== null) {
        try {
          await fileIo.close(dstFile.fd);
        } catch (_ce) {
        }
      }
      this.hmPeerBusy = false;
    }
  }

  private async sendFileToHarmonyPeer(): Promise<void> {
    if (this.hmPeerHost.length === 0 || this.hmPeerToken.length === 0 || this.hmPeerBusy) {
      return;
    }
    try {
      const docPicker: picker.DocumentViewPicker = new picker.DocumentViewPicker();
      const uris: string[] = await docPicker.select({ maxSelectNumber: 5 });
      if (!uris || uris.length === 0) {
        return;
      }
      this.hmPeerBusy = true;
      let okCount: number = 0;
      for (let i = 0; i < uris.length; i++) {
        const uri: string = uris[i];
        const parts: string[] = uri.split('/');
        let fname: string = parts.length > 0 ? parts[parts.length - 1] : `share_${Date.now()}_${i}`;
        try {
          fname = decodeURIComponent(fname);
        } catch (_de) {
        }
        this.hmPeerMsg = `正在发送 (${i + 1}/${uris.length})：${fname}`;
        let srcFile: fileIo.File | null = null;
        try {
          srcFile = await fileIo.open(uri, fileIo.OpenMode.READ_ONLY);
          const stat: fileIo.Stat = await fileIo.stat(srcFile.fd);
          const total: number = stat.size;
          if (total > 50 * 1024 * 1024) {
            this.hmPeerMsg = `跳过超过 50MB 的文件：${fname}`;
            continue;
          }
          const buf: ArrayBuffer = new ArrayBuffer(total);
          let off: number = 0;
          while (off < total) {
            const n: number = await fileIo.read(srcFile.fd, buf, { offset: off, length: total - off });
            if (n <= 0) {
              break;
            }
            off += n;
          }
          const resp: PinnedTlsHttpResponse = await this.requestHarmonyPeer(
            http.RequestMethod.POST,
            '/api/files/upload',
            {
              'X-Filename': encodeURIComponent(fname),
              'Content-Type': 'application/octet-stream'
            },
            buf,
            5000,
            60000,
            false
          );
          if (resp.responseCode >= 200 && resp.responseCode < 300) {
            okCount++;
          }
        } catch (_ue) {
        } finally {
          if (srcFile !== null) {
            try {
              await fileIo.close(srcFile.fd);
            } catch (_ce) {
            }
          }
        }
      }
      this.hmPeerMsg = okCount === uris.length
        ? `已直传 ${okCount} 个文件到对方鸿蒙设备`
        : `发送完成：成功 ${okCount}/${uris.length} 个`;
      if (okCount > 0) {
        this.hapticBubble('click');
        await this.refreshHarmonyPeerFiles();
      }
    } catch (_e) {
    } finally {
      this.hmPeerBusy = false;
    }
  }

  private isPcControlReady(): boolean {
    return this.pcConnected || this.btConnected;
  }

  private pullPcClipboardOverBt(): void {
    const tok: string = this.resolvePcAuthToken();
    if (!this.btConnected || !this.btClient.isConnected() || tok.length === 0) {
      this.statusMsg = '蓝牙通道未就绪';
      return;
    }
    const ok: boolean = this.btClient.requestClipboard(tok);
    this.statusMsg = ok ? '正在通过蓝牙拉取电脑剪贴板...' : '蓝牙发送失败，请重连';
  }

  private applyIncomingBtClipboard(txt: string): void {
    if (txt.length === 0) {
      this.statusMsg = '电脑剪贴板为空';
      return;
    }
    this.lastClipboard = txt;
    try {
      const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
      const data: pasteboard.PasteData = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, txt);
      pb.setData(data).catch(() => {});
    } catch (_e) {
    }
    this.statusMsg = `已通过蓝牙同步电脑剪贴板（${txt.length} 字）`;
  }

  private refreshBtDevices(): void {
    this.btDevices = this.btClient.listPairedDevices();
    if (this.btDevices.length === 0) {
      this.statusMsg = '未发现已配对蓝牙设备，请先在系统蓝牙中配对电脑并开启权限';
    }
  }

  private async connectBtDevice(dev: BtDeviceItem): Promise<void> {
    if (this.btBusy) {
      return;
    }
    const tok: string = this.resolvePcAuthToken();
    const pin: string = this.pcPinInput.trim();
    if (tok.length === 0 && !/^\d{6}$/.test(pin)) {
      this.statusMsg = '首次无网蓝牙直连请先在下方输入电脑端 6 位配对码';
      return;
    }
    this.btBusy = true;
    this.statusMsg = tok.length > 0
      ? `正在通过蓝牙 SPP 连接 ${dev.name}...`
      : `正在通过蓝牙配对并连接 ${dev.name}...`;
    this.btClient.setOnDisconnect(() => {
      this.btConnected = false;
      this.btDeviceName = '';
      this.server.setBtCommandSender(null);
      this.statusMsg = '蓝牙无网通道已断开';
    });
    this.btClient.setOnMessage((line: string) => {
      try {
        const obj = JSON.parse(line) as Record<string, Object>;
        if (!obj) {
          return;
        }
        const mtype: string = typeof obj['type'] === 'string' ? String(obj['type']) : '';
        if (mtype === 'clipboard_push' && typeof obj['text'] === 'string') {
          this.applyIncomingBtClipboard(String(obj['text']));
          return;
        }
        if (obj['ok'] === true && typeof obj['text'] === 'string') {
          this.applyIncomingBtClipboard(String(obj['text']));
        }
      } catch (_e) {
      }
    });
    try {
      const devLabel: string = deviceInfo.marketName || this.defaultHarmonyDeviceName();
      const res: string = await this.btClient.connect(dev.address, dev.name, tok, pin, devLabel);
      if (res.startsWith('OK_PAIR:') || res.startsWith('OK:')) {
        let connectedPcName: string = dev.name;
        if (res.startsWith('OK_PAIR:')) {
          const body: string = res.substring(8);
          const sep: number = body.indexOf(':');
          const issuedTok: string = sep >= 0 ? body.substring(0, sep).trim() : body.trim();
          connectedPcName = sep >= 0 && body.substring(sep + 1).trim().length > 0
            ? body.substring(sep + 1).trim()
            : dev.name;
          if (issuedTok.length > 0) {
            this.pcOutboundToken = issuedTok;
            this.pcPinInput = '';
            try {
              if (this.themePrefs) {
                this.themePrefs.putSync('pcOutboundToken', issuedTok);
                this.themePrefs.flush();
              }
            } catch (_pe) {
            }
          }
        } else {
          connectedPcName = res.substring(3);
        }
        this.btConnected = true;
        this.btDeviceName = connectedPcName;
        this.server.setBtCommandSender((cmdJson: string): boolean => {
          const curTok: string = this.resolvePcAuthToken();
          if (curTok.length === 0 || !this.btClient.isConnected()) {
            return false;
          }
          return this.btClient.sendCmd(curTok, cmdJson);
        });
        this.statusMsg = `蓝牙无网直连成功：${this.btDeviceName}`;
        this.hapticBubble('click');
      } else {
        this.btConnected = false;
        this.btDeviceName = '';
        this.server.setBtCommandSender(null);
        this.statusMsg = res.substring(4);
      }
    } finally {
      this.btBusy = false;
    }
  }

  private disconnectBt(): void {
    this.server.setBtCommandSender(null);
    this.btClient.setOnDisconnect(null);
    this.btClient.disconnect();
    this.btConnected = false;
    this.btDeviceName = '';
    this.statusMsg = '已断开蓝牙无网通道';
  }

  private formatPairedTime(ts: number): string {
    if (!ts || ts <= 0) {
      return '已认证';
    }
    const d: Date = new Date(ts);
    const m: number = d.getMonth() + 1;
    const day: number = d.getDate();
    const hh: string = d.getHours() < 10 ? `0${d.getHours()}` : `${d.getHours()}`;
    const mm: string = d.getMinutes() < 10 ? `0${d.getMinutes()}` : `${d.getMinutes()}`;
    return `${d.getFullYear()}-${m < 10 ? '0' + m : m}-${day < 10 ? '0' + day : day} ${hh}:${mm}`;
  }

  private setGamepadMode(enable: boolean): void {
    this.gamepadOpen = enable;
    if (enable) {
      this.landscapePadOpen = false;
      this.showSettings = false;
    } else {
      this.gpLeftFinger = -1;
      this.gpRightFinger = -1;
      this.gpLeftKnobX = 0;
      this.gpLeftKnobY = 0;
      this.gpRightKnobX = 0;
      this.gpRightKnobY = 0;
      this.gpActiveSet.clear();
      this.gpBtnFingers.clear();
      this.gpActiveBtns = '';
      this.server.enqueuePcCommand('{"type":"gamepad","disconnect":true}');
    }
    this.applyFullscreenWindowMode(enable);
    this.applyWindowTheme();
  }

  private releaseOpticalButtons(): void {
    let hadHeld: boolean = false;
    if (this.opticalLeftDown) {
      this.opticalLeftDown = false;
      hadHeld = true;
      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'up' }));
    }
    if (this.opticalRightDown) {
      this.opticalRightDown = false;
      hadHeld = true;
      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'up' }));
    }
    this.opticalLeftFingerId = -1;
    this.opticalRightFingerId = -1;
    this.opticalWheelFingerId = -1;
    this.opticalWheelActive = false;
    this.opticalWheelAcc = 0;
    this.opticalWheelHapticAcc = 0;
    if (hadHeld) {
      this.server.enqueuePcCommand('{"type":"release_all"}');
    }
  }

  private async setOpticalMouseMode(enable: boolean, engine?: 'accel' | 'gyro'): Promise<void> {
    if (enable) {
      if (this.isWideFormFactor()) {
        return;
      }
      if (engine) {
        this.opticalEngine = engine;
      }
      this.landscapePadOpen = false;
      this.gamepadOpen = false;
      this.pcMirrorOpen = false;
      this.showSettings = false;
      this.showAddPcModal = false;
      this.opticalErrorText = '';
      this.opticalPaused = false;
      this.opticalPausedByBg = false;
      this.mouseMoreMenuOpen = false;
      this.mouseMoreRingProgress = 0;
      this.releaseOpticalButtons();
      this.opticalMouseOpen = true;

      try {
        const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
        if (win) {
          win.setPreferredOrientation(window.Orientation.PORTRAIT).catch(() => {});
          win.setWindowKeepScreenOn(true).catch(() => {});
          win.setWindowSystemBarEnable(['status', 'navigation']).catch(() => {});
        }
      } catch (_e) {
      }

      if (!this.isPcControlReady()) {
        this.opticalPaused = true;
        this.opticalRunning = false;
        this.opticalStatusText = '未连接电脑';
        this.opticalMetricText = '请先连接后再使用';
        this.opticalErrorText = '未连接到电脑，请先连接后再启动飞鼠';
        return;
      }
      await this.startActiveMouseEngine(this.opticalEngine);
    } else {
      this.opticalEngineGen++;
      this.opticalPausedByBg = false;
      this.mouseMoreMenuOpen = false;
      this.mouseMoreRingProgress = 0;
      this.releaseOpticalButtons();
      this.opticalMouseOpen = false;
      this.opticalRunning = false;
      await this.stopAllMouseEngines();
      try {
        const win: window.Window | undefined = AppStorage.get<window.Window>('mainWindow');
        if (win) {
          win.setWindowKeepScreenOn(false).catch(() => {});
          const exitOrient: window.Orientation = this.isHarmonyTablet()
            ? window.Orientation.AUTO_ROTATION_RESTRICTED
            : window.Orientation.PORTRAIT;
          win.setPreferredOrientation(exitOrient).catch(() => {});
        }
      } catch (_e) {
      }
      this.applyWindowTheme();
      this.syncVolumeMouseKeys();
    }
  }

  private setMouseBtnsCollapsed(collapsed: boolean): void {
    if (this.mouseBtnsCollapsed === collapsed) {
      this.syncVolumeMouseKeys();
      return;
    }
    this.releaseAllTouchpadInputs();
    this.releaseOpticalButtons();
    this.mouseBtnsCollapsed = collapsed;
    this.hapticBubble('key');
    this.syncVolumeMouseKeys();
    if (this.landscapePadOpen) {
      this.showPadHud(collapsed ? '已折叠左右键 · 音量−左 / 音量+右' : '已展开触屏左右键');
    }
  }

  private syncVolumeMouseKeys(): void {
    const needVolKeys: boolean = this.mouseBtnsCollapsed && (this.landscapePadOpen || this.opticalMouseOpen);
    if (!needVolKeys) {
      this.stopVolumeMouseKeys();
      return;
    }
    if (this.gyroVolKeysBound) {
      return;
    }
    this.startVolumeMouseKeys();
  }

  private handleVolumeMouseAction(button: 'left' | 'right', ev: InputKeyEvent): void {
    if (!this.mouseBtnsCollapsed || (!this.landscapePadOpen && !this.opticalMouseOpen)) {
      return;
    }
    if (this.mouseMoreMenuOpen || this.showSettings || this.showAddPcModal) {
      if (ev && ev.action !== 1 && (this.opticalLeftDown || this.opticalRightDown || this.leftBtnDown || this.rightBtnDown)) {
        this.releaseOpticalButtons();
      }
      return;
    }
    const isOptical: boolean = this.opticalMouseOpen;
    if (ev && ev.action === 1) {
      if (isOptical) {
        this.notifyActiveImuClickImpulse();
        if (button === 'left') {
          this.opticalLeftDown = true;
        } else {
          this.opticalRightDown = true;
        }
      } else {
        if (button === 'left') {
          this.leftBtnDown = true;
        } else {
          this.rightBtnDown = true;
        }
      }
      this.hapticBubble('click');
      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: button, state: 'down' }));
    } else if (ev && (ev.action === 2 || ev.action === 0)) {
      if (isOptical) {
        if (button === 'left') {
          this.opticalLeftDown = false;
        } else {
          this.opticalRightDown = false;
        }
      } else {
        if (button === 'left') {
          this.leftBtnDown = false;
        } else {
          this.rightBtnDown = false;
        }
      }
      this.hapticBubble('release');
      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: button, state: 'up' }));
    } else {
      this.hapticBubble('click');
      this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: button }));
    }
  }

  private startVolumeMouseKeys(): void {
    this.stopVolumeMouseKeys();
    this.mouseVolKeyReady = false;
    this.mouseVolKeyHint = '';
    // Unified mapping everywhere: Volume Down = Left Click, Volume Up = Right Click
    const onVolDown = (ev: InputKeyEvent): void => {
      this.handleVolumeMouseAction('left', ev);
    };
    const onVolUp = (ev: InputKeyEvent): void => {
      this.handleVolumeMouseAction('right', ev);
    };
    const onVolDownClick = (_ev: InputKeyEvent): void => {
      if (!this.mouseBtnsCollapsed || (!this.landscapePadOpen && !this.opticalMouseOpen)) {
        return;
      }
      if (this.mouseMoreMenuOpen || this.showSettings || this.showAddPcModal) {
        return;
      }
      if (this.opticalMouseOpen) {
        this.notifyActiveImuClickImpulse();
      }
      this.hapticBubble('click');
      this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: 'left' }));
    };
    const onVolUpClick = (_ev: InputKeyEvent): void => {
      if (!this.mouseBtnsCollapsed || (!this.landscapePadOpen && !this.opticalMouseOpen)) {
        return;
      }
      if (this.mouseMoreMenuOpen || this.showSettings || this.showAddPcModal) {
        return;
      }
      if (this.opticalMouseOpen) {
        this.notifyActiveImuClickImpulse();
      }
      this.hapticBubble('click');
      this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: 'right' }));
    };
    try {
      // API 21+: action=2 subscribes to both DOWN and UP (supports press-and-hold drag)
      inputConsumer.on('keyPressed', { key: KeyCode.KEYCODE_VOLUME_DOWN, action: 2, isRepeat: false }, onVolDown);
      inputConsumer.on('keyPressed', { key: KeyCode.KEYCODE_VOLUME_UP, action: 2, isRepeat: false }, onVolUp);
      this.gyroVolDownCb = onVolDown;
      this.gyroVolUpCb = onVolUp;
      this.gyroVolKeysBound = true;
      this.mouseVolKeyReady = true;
      this.mouseVolKeyHint = '音量− 左键 · 音量+ 右键 · 支持长按拖拽';
    } catch (_e2) {
      try {
        inputConsumer.off('keyPressed', onVolDown);
      } catch (_eClean) {
      }
      try {
        // API 16~20 fallback: action=1 subscribes to press event (click)
        inputConsumer.on('keyPressed', { key: KeyCode.KEYCODE_VOLUME_DOWN, action: 1, isRepeat: false }, onVolDownClick);
        inputConsumer.on('keyPressed', { key: KeyCode.KEYCODE_VOLUME_UP, action: 1, isRepeat: false }, onVolUpClick);
        this.gyroVolDownCb = onVolDownClick;
        this.gyroVolUpCb = onVolUpClick;
        this.gyroVolKeysBound = true;
        this.mouseVolKeyReady = true;
        this.mouseVolKeyHint = '音量− 左键单击 · 音量+ 右键单击';
      } catch (_e1) {
        try {
          inputConsumer.off('keyPressed', onVolDownClick);
        } catch (_eClean1) {
        }
        this.gyroVolKeysBound = false;
        this.mouseVolKeyReady = false;
        this.mouseVolKeyHint = '当前系统不支持拦截音量键，可展开触屏左右键';
      }
    }
  }

  private stopVolumeMouseKeys(): void {
    this.releaseOpticalButtons();
    if (this.leftBtnDown || this.rightBtnDown) {
      this.leftBtnDown = false;
      this.rightBtnDown = false;
      this.server.enqueuePcCommand('{"type":"release_all"}');
    }
    if (this.gyroVolKeysBound) {
      try {
        if (this.gyroVolUpCb) {
          inputConsumer.off('keyPressed', this.gyroVolUpCb);
        }
      } catch (_e1) {
      }
      try {
        if (this.gyroVolDownCb) {
          inputConsumer.off('keyPressed', this.gyroVolDownCb);
        }
      } catch (_e2) {
      }
    }
    this.gyroVolKeysBound = false;
    this.gyroVolUpCb = null;
    this.gyroVolDownCb = null;
    this.mouseVolKeyReady = false;
  }

  private async stopAllMouseEngines(): Promise<void> {
    this.releaseOpticalButtons();
    this.stopVolumeMouseKeys();
    this.accelTracker.stop();
    this.gyroTracker.stop();
    this.detachDisplayChangeListener();
    this.opticalRunning = false;
  }

  private applyOpticalTelemetry(t: ImuMouseTelemetry): void {
    if (this.opticalRunning !== t.running) this.opticalRunning = t.running;
    if (this.opticalFps !== t.hz) this.opticalFps = t.hz;
    if (this.opticalTrackingOk !== t.trackingOk) this.opticalTrackingOk = t.trackingOk;
    if (this.opticalStatusText !== t.statusText) this.opticalStatusText = t.statusText;
    if (this.opticalMetricText !== t.metricText) this.opticalMetricText = t.metricText;
    if (this.opticalLastDx !== t.lastDx) this.opticalLastDx = t.lastDx;
    if (this.opticalLastDy !== t.lastDy) this.opticalLastDy = t.lastDy;
  }

  private attachDisplayChangeListener(): void {
    try {
      const dispRot: number = display.getDefaultDisplaySync().rotation * 90;
      this.gyroTracker.setDisplayRotation(dispRot);
      this.accelTracker.setDisplayRotation(dispRot);
    } catch (_rotErr) {}
    if (this.displayChangeCb === null) {
      this.displayChangeCb = (_id: number) => {
        try {
          const rotDeg: number = display.getDefaultDisplaySync().rotation * 90;
          this.gyroTracker.setDisplayRotation(rotDeg);
          this.accelTracker.setDisplayRotation(rotDeg);
        } catch (_rotCbErr) {}
      };
      try {
        display.on('change', this.displayChangeCb);
      } catch (_onErr) {
        this.displayChangeCb = null;
      }
    }
  }

  private detachDisplayChangeListener(): void {
    if (this.displayChangeCb !== null) {
      try {
        display.off('change', this.displayChangeCb);
      } catch (_offErr) {}
      this.displayChangeCb = null;
    }
  }

  private async startActiveMouseEngine(engine: 'accel' | 'gyro'): Promise<void> {
    if (!this.isPcControlReady()) {
      this.opticalEngine = engine;
      this.opticalTrackingOk = false;
      this.opticalRunning = false;
      this.opticalStatusText = '未连接电脑';
      this.opticalMetricText = '请先连接后再使用';
      this.opticalErrorText = '未连接到电脑，请先连接后再启动飞鼠';
      this.syncVolumeMouseKeys();
      return;
    }
    const gen: number = ++this.opticalEngineGen;
    this.opticalEngine = engine;
    this.opticalErrorText = '';
    this.opticalMetricText = '';
    this.opticalTrackingOk = false;
    this.opticalLastDx = 0;
    this.opticalLastDy = 0;

    await this.stopAllMouseEngines();
    if (gen !== this.opticalEngineGen || !this.opticalMouseOpen) {
      return;
    }

    if (engine === 'accel') {
      this.accelTracker.setCallbacks(
        (dx: number, dy: number) => {
          if (gen !== this.opticalEngineGen || !this.opticalMouseOpen) {
            return;
          }
          this.server.sendFastMove(dx, dy);
        },
        (t: ImuMouseTelemetry) => {
          if (gen !== this.opticalEngineGen || !this.opticalMouseOpen) {
            return;
          }
          this.applyOpticalTelemetry(t);
        }
      );
      this.accelTracker.setDpiScale(this.opticalDpi);
      this.accelTracker.setInvertAxes(this.opticalInvertAxes);
      this.accelTracker.setPaused(this.opticalPaused);
      this.attachDisplayChangeListener();
      const err: string = this.accelTracker.start();
      if (err.length > 0) {
        this.detachDisplayChangeListener();
        this.opticalErrorText = err;
        this.opticalStatusText = '启动失败';
      } else {
        this.opticalRunning = true;
        this.syncVolumeMouseKeys();
      }
      return;
    }

    // engine === 'gyro'
    this.gyroTracker.setCallbacks(
      (dx: number, dy: number) => {
        if (gen !== this.opticalEngineGen || !this.opticalMouseOpen) {
          return;
        }
        this.server.sendFastMove(dx, dy);
      },
      (t: ImuMouseTelemetry) => {
        if (gen !== this.opticalEngineGen || !this.opticalMouseOpen) {
          return;
        }
        this.applyOpticalTelemetry(t);
      }
    );
    this.gyroTracker.setDpiScale(this.opticalDpi);
    this.gyroTracker.setInvertAxes(this.opticalInvertAxes);
    this.gyroTracker.setPaused(this.opticalPaused);
    this.attachDisplayChangeListener();
    const err: string = this.gyroTracker.start();
    if (err.length > 0) {
      this.detachDisplayChangeListener();
      this.opticalErrorText = err;
      this.opticalStatusText = '启动失败';
    } else {
      this.opticalRunning = true;
      this.syncVolumeMouseKeys();
    }
  }

  private notifyActiveImuClickImpulse(): void {
    if (this.opticalEngine === 'accel') {
      this.accelTracker.notifyClickImpulse();
    } else if (this.opticalEngine === 'gyro') {
      this.gyroTracker.notifyClickImpulse();
    }
    this.server.discardPendingFastMove();
  }

  private recalibrateActiveImu(): void {
    this.hapticBubble('click');
    if (this.opticalPaused) {
      this.opticalPaused = false;
      this.accelTracker.setPaused(false);
      this.gyroTracker.setPaused(false);
    }
    if (this.opticalEngine === 'accel') {
      this.accelTracker.recalibrate();
    } else if (this.opticalEngine === 'gyro') {
      this.gyroTracker.recalibrate();
    }
  }

  private handleMouseMoreRingTouch(ev: TouchEvent): void {
    const touches: TouchObject[] = ev.touches ? ev.touches : [];
    const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
    const ch: TouchObject | undefined = chList.length > 0 ? chList[0] : (touches.length > 0 ? touches[0] : undefined);
    const cx: number = 70;
    const cy: number = 70;
    const targetRad: number = Math.PI * 1.45; // ~260 degrees circular swipe to prevent mis-touch

    if (ev.type === TouchType.Down) {
      if (this.mouseRingFingerId === -1 && ch) {
        this.mouseRingFingerId = ch.id;
        const ddx: number = ch.x - cx;
        const ddy: number = ch.y - cy;
        const dr: number = Math.sqrt(ddx * ddx + ddy * ddy);
        this.mouseRingLastAngle = dr >= 14 ? Math.atan2(ddy, ddx) : Number.NaN;
        this.mouseRingCumAngle = 0;
        this.mouseRingHapticStep = 0;
        this.mouseRingTriggered = false;
        this.mouseMoreRingProgress = 0;
      }
      return;
    }

    if (ev.type === TouchType.Move) {
      if (this.mouseRingFingerId === -1 || this.mouseRingTriggered) {
        return;
      }
      let active: TouchObject | undefined = undefined;
      for (let i = 0; i < touches.length; i++) {
        if (touches[i].id === this.mouseRingFingerId) {
          active = touches[i];
          break;
        }
      }
      if (!active) {
        return;
      }
      const dx: number = active.x - cx;
      const dy: number = active.y - cy;
      const r: number = Math.sqrt(dx * dx + dy * dy);
      if (r < 14) {
        return;
      }
      const ang: number = Math.atan2(dy, dx);
      if (Number.isNaN(this.mouseRingLastAngle)) {
        this.mouseRingLastAngle = ang;
        return;
      }
      let da: number = ang - this.mouseRingLastAngle;
      if (da > Math.PI) {
        da -= Math.PI * 2;
      } else if (da < -Math.PI) {
        da += Math.PI * 2;
      }
      this.mouseRingLastAngle = ang;
      if (Math.abs(da) > 1.2) {
        return;
      }
      this.mouseRingCumAngle += da;
      const absCum: number = Math.abs(this.mouseRingCumAngle);
      const pct: number = Math.min(100, Math.round((absCum / targetRad) * 100));
      this.mouseMoreRingProgress = pct;
      const step: number = Math.floor(pct / 25);
      if (step > this.mouseRingHapticStep && pct < 100) {
        this.mouseRingHapticStep = step;
        this.hapticBubble('key');
      }
      if (absCum >= targetRad) {
        this.mouseRingTriggered = true;
        this.mouseRingFingerId = -1;
        this.mouseMoreRingProgress = 0;
        this.hapticBubble('click');
        this.releaseOpticalButtons();
        this.mouseMoreMenuOpen = true;
      }
      return;
    }

    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      let matched: boolean = ev.type === TouchType.Cancel || touches.length === 0;
      for (let i = 0; !matched && i < chList.length; i++) {
        if (chList[i].id === this.mouseRingFingerId) {
          matched = true;
        }
      }
      if (matched) {
        this.mouseRingFingerId = -1;
        this.mouseRingCumAngle = 0;
        this.mouseRingHapticStep = 0;
        this.mouseRingTriggered = false;
        this.mouseMoreRingProgress = 0;
      }
    }
  }

  private handleOpticalWheelTouch(ev: TouchEvent): void {
    ev.stopPropagation();
    const touches: TouchObject[] = ev.touches ? ev.touches : [];
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0)
      ? ev.changedTouches[0]
      : (touches.length > 0 ? touches[0] : undefined);
    if (ev.type === TouchType.Down) {
      if (this.opticalWheelFingerId === -1 && changed) {
        this.opticalWheelFingerId = changed.id;
        this.opticalWheelActive = true;
        this.opticalWheelLastY = changed.windowY;
        this.opticalWheelStartY = changed.windowY;
        this.opticalWheelMoved = 0;
        this.opticalWheelAcc = 0;
        this.opticalWheelHapticAcc = 0;
        this.hapticBubble('key');
      }
      return;
    }
    if (ev.type === TouchType.Move) {
      if (!this.opticalWheelActive || this.opticalWheelFingerId === -1) {
        return;
      }
      let activeTouch: TouchObject | undefined = undefined;
      for (let i = 0; i < touches.length; i++) {
        if (touches[i].id === this.opticalWheelFingerId) {
          activeTouch = touches[i];
          break;
        }
      }
      if (!activeTouch) {
        return;
      }
      const curY: number = activeTouch.windowY;
      const dy: number = curY - this.opticalWheelLastY;
      this.opticalWheelLastY = curY;
      if (Math.abs(dy) > 120) {
        return;
      }
      this.opticalWheelMoved += Math.abs(dy);
      this.opticalWheelOffset = (this.opticalWheelOffset + dy) % 24;
      this.opticalWheelAcc += dy;
      this.opticalWheelHapticAcc += Math.abs(dy);

      if (Math.abs(this.opticalWheelAcc) >= 8) {
        const scrollStep: number = Math.round(this.opticalWheelAcc * 3.2);
        this.opticalWheelAcc = 0;
        if (scrollStep !== 0) {
          this.server.sendFastScroll(-scrollStep);
        }
      }
      if (this.opticalWheelHapticAcc >= 22) {
        this.opticalWheelHapticAcc = 0;
        this.hapticBubble('key');
      }
      return;
    }
    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      let matched: boolean = ev.type === TouchType.Cancel;
      if (!matched) {
        const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
        if (chList.length === 0) {
          matched = true;
        } else {
          for (let i = 0; i < chList.length; i++) {
            if (chList[i].id === this.opticalWheelFingerId) {
              matched = true;
              break;
            }
          }
        }
      }
      if (!matched) {
        return;
      }
      const wasTap: boolean = ev.type === TouchType.Up && this.opticalWheelActive && this.opticalWheelMoved < 8;
      this.lastOpticalWheelFingerId = this.opticalWheelFingerId;
      this.lastOpticalWheelUpMs = Date.now();
      this.opticalWheelFingerId = -1;
      this.opticalWheelActive = false;
      this.opticalWheelAcc = 0;
      this.opticalWheelHapticAcc = 0;
      if (wasTap) {
        if (this.opticalMouseOpen) {
          this.notifyActiveImuClickImpulse();
        }
        this.hapticBubble('click');
        this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: 'middle' }));
        if (this.landscapePadOpen) {
          this.showPadHud('中键');
        }
      }
    }
  }

  private cancelPortraitWheelDrag(): void {
    if (this.wheelDragTimer !== -1) {
      clearTimeout(this.wheelDragTimer);
      this.wheelDragTimer = -1;
    }
    this.portraitWheelDragging = false;
    this.wheelDragFingerId = -1;
  }

  private handlePortraitWheelDragTouch(ev: TouchEvent): void {
    ev.stopPropagation();
    const touches: TouchObject[] = ev.touches ? ev.touches : [];
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0)
      ? ev.changedTouches[0]
      : (touches.length > 0 ? touches[0] : undefined);
    if (ev.type === TouchType.Down) {
      if (this.wheelDragFingerId === -1 && changed) {
        this.wheelDragFingerId = changed.id;
        this.wheelDragStartX = changed.windowX;
        this.wheelDragStartY = changed.windowY;
        this.wheelDragStartRightVp = this.portraitWheelRightVp;
        this.wheelDragStartTopVp = this.portraitWheelTopVp;
        this.portraitWheelDragging = false;
        if (this.wheelDragTimer !== -1) {
          clearTimeout(this.wheelDragTimer);
        }
        const fid: number = changed.id;
        this.wheelDragTimer = setTimeout(() => {
          this.wheelDragTimer = -1;
          if (this.wheelDragFingerId === fid) {
            this.portraitWheelDragging = true;
            this.hapticBubble('click');
            this.showPadHud('拖动调整滚轮位置');
          }
        }, 260);
      }
      return;
    }
    if (ev.type === TouchType.Move) {
      if (this.wheelDragFingerId === -1) {
        return;
      }
      let activeTouch: TouchObject | undefined = undefined;
      for (let i = 0; i < touches.length; i++) {
        if (touches[i].id === this.wheelDragFingerId) {
          activeTouch = touches[i];
          break;
        }
      }
      if (!activeTouch) {
        return;
      }
      const dx: number = activeTouch.windowX - this.wheelDragStartX;
      const dy: number = activeTouch.windowY - this.wheelDragStartY;
      if (!this.portraitWheelDragging) {
        if (Math.hypot(dx, dy) > 14 && this.wheelDragTimer !== -1) {
          clearTimeout(this.wheelDragTimer);
          this.wheelDragTimer = -1;
        }
        return;
      }
      const maxRight: number = Math.max(0, this.padViewportWidthVp - 52);
      const nextRight: number = Math.max(0, Math.min(maxRight, this.wheelDragStartRightVp - dx));
      const minTop: number = Math.max(10, px2vp(this.statusBarHeightPx) + 6);
      const maxTop: number = Math.max(minTop, this.padViewportHeightVp - 336 - 76);
      const nextTop: number = Math.max(minTop, Math.min(maxTop, this.wheelDragStartTopVp + dy));
      this.portraitWheelRightVp = Math.round(nextRight);
      this.portraitWheelTopVp = Math.round(nextTop);
      return;
    }
    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      let matched: boolean = ev.type === TouchType.Cancel;
      if (!matched) {
        const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
        if (chList.length === 0) {
          matched = true;
        } else {
          for (let i = 0; i < chList.length; i++) {
            if (chList[i].id === this.wheelDragFingerId) {
              matched = true;
              break;
            }
          }
        }
      }
      if (!matched) {
        return;
      }
      this.wheelDragLastFingerId = this.wheelDragFingerId;
      this.wheelDragLastUpMs = Date.now();
      this.cancelPortraitWheelDrag();
    }
  }

  private clearPcMirrorReconnectTimer(): void {
    if (this.pcMirrorReconnectTimer !== -1) {
      clearTimeout(this.pcMirrorReconnectTimer);
      this.pcMirrorReconnectTimer = -1;
    }
  }

  private startWifiNetMonitor(): void {
    this.stopWifiNetMonitor();
    try {
      const cb = (state: number): void => {
        if (state !== 1) {
          return;
        }
        if (this.wifiRecoverTimer !== -1) {
          clearTimeout(this.wifiRecoverTimer);
        }
        this.wifiRecoverTimer = setTimeout(() => {
          this.wifiRecoverTimer = -1;
          this.lanIp = this.detectLanIp();
          if (this.pcMirrorOpen && this.pcMirrorUrl.length > 0) {
            this.pcMirrorReconnectAttempts = 0;
            this.schedulePcMirrorReconnect('Wi-Fi 已恢复，重新连接投屏');
          }
        }, 500);
      };
      this.wifiConnChangeCb = cb;
      wifiManager.on('wifiConnectionChange', cb);
    } catch (_e) {
      this.wifiConnChangeCb = null;
    }
  }

  private stopWifiNetMonitor(): void {
    if (this.wifiRecoverTimer !== -1) {
      clearTimeout(this.wifiRecoverTimer);
      this.wifiRecoverTimer = -1;
    }
    if (this.wifiConnChangeCb !== null) {
      try {
        wifiManager.off('wifiConnectionChange', this.wifiConnChangeCb);
      } catch (_e) {
      }
      this.wifiConnChangeCb = null;
    }
  }

  private schedulePcMirrorReconnect(reason: string): void {
    if (!this.pcMirrorOpen || this.pcMirrorLoading) {
      return;
    }
    this.clearPcMirrorReconnectTimer();
    this.pcMirrorReconnectAttempts += 1;
    if (this.pcMirrorReconnectAttempts > 4) {
      this.pcMirrorReconnectAttempts = 0;
      this.showBgToast('投屏连接多次中断，请检查 Wi-Fi 后重试');
      return;
    }
    const baseDelay: number = 300 * Math.pow(2, this.pcMirrorReconnectAttempts - 1);
    const jitter: number = Math.floor(Math.random() * 120);
    const delayMs: number = Math.min(2500, baseDelay + jitter);
    this.showBgToast(`${reason} (${this.pcMirrorReconnectAttempts}/4)...`);
    this.pcMirrorReconnectTimer = setTimeout(() => {
      this.pcMirrorReconnectTimer = -1;
      if (!this.pcMirrorOpen) {
        return;
      }
      if (this.pcMirrorIsTabletView) {
        try {
          this.pcMirrorWebCtrl.refresh();
        } catch (_e) {
        }
      } else {
        this.openPcMirror();
      }
    }, delayMs);
  }

  private setPcMirrorMode(enable: boolean): void {
    this.pcMirrorMenuOpen = false;
    this.clearPcMirrorReconnectTimer();
    if (enable) {
      this.pcMirrorOpen = true;
      this.pcMirrorReconnectAttempts = 0;
      this.pcMirrorCtrlMode = 'direct';
      this.pcMirrorFitMode = 'contain';
      this.landscapePadOpen = false;
      this.gamepadOpen = false;
      this.showSettings = false;
      this.showAddPcModal = false;
    } else {
      try {
        this.pcMirrorWebCtrl.runJavaScript("try{var i=document.getElementById('scr');if(i)i.src='';if(window.stopScreen)window.stopScreen();}catch(e){}");
        this.pcMirrorWebCtrl.loadUrl('about:blank');
      } catch (_e) {
      }
      this.pcMirrorOpen = false;
      this.pcMirrorUrl = '';
      this.pcMirrorIsTabletView = false;
    }
    this.applyFullscreenWindowMode(enable);
    this.applyWindowTheme();
  }

  private openHarmonyTabletExtendView(): void {
    if (!this.isHarmonyTablet()) {
      return;
    }
    const host: string = this.resolvePcThemeHost();
    if (host.length === 0) {
      this.showBgToast('请先连接或配对同一局域网下的电脑');
      return;
    }
    this.pcMirrorQuality = 'fast';
    this.pcMirrorIsTabletView = true;
    this.pcMirrorUrl = `http://${host}:19801/tablet?client=harmony_tablet`;
    this.setPcMirrorMode(true);
  }

  private async openPcMirror(): Promise<void> {
    if (this.pcMirrorLoading) {
      return;
    }
    const host: string = this.resolvePcThemeHost();
    if (host.length === 0) {
      this.showBgToast('请先连接或配对同一局域网下的电脑');
      return;
    }
    const tok: string = this.resolvePcAuthToken();
    if (tok.length === 0) {
      this.showBgToast('请先通过 Wi-Fi 配对电脑一次以建立安全凭证');
      return;
    }
    this.pcMirrorLoading = true;
    try {
      const hdrs: Record<string, string> = {
        'Content-Type': 'application/json',
        'X-MyComputer-Token': tok
      };
      let lastCode: number = 0;
      for (let attempt: number = 1; attempt <= 2; attempt++) {
        const req: http.HttpRequest = http.createHttp();
        try {
          const resp: http.HttpResponse = await req.request(`${this.buildPcApiBaseUrl(host)}/api/screen/ticket`, {
            method: http.RequestMethod.POST,
            header: hdrs,
            extraData: '{"includeCmd":true}',
            caPath: this.pcTlsCaPath.length > 0 ? this.pcTlsCaPath : undefined,
            usingProxy: false,
            connectTimeout: 1800,
            readTimeout: 2500
          });
          lastCode = resp.responseCode;
          if (resp.responseCode === 200 && typeof resp.result === 'string') {
            const parsed: Record<string, Object> = JSON.parse(resp.result) as Record<string, Object>;
            const ticket: string = String(parsed['ticket'] ?? '').trim();
            const cmdTicket: string = String(parsed['cmdTicket'] ?? '').trim();
            if (ticket.length > 0) {
              const cmdPart: string = cmdTicket.length > 0 ? `&cmdTicket=${encodeURIComponent(cmdTicket)}` : '';
              const targetUrl: string = `http://${host}:19801/phone-mirror?ticket=${encodeURIComponent(ticket)}${cmdPart}&mode=${this.pcMirrorQuality}&nativeDock=1`;
              this.pcMirrorIsTabletView = false;
              const wasOpen: boolean = this.pcMirrorOpen;
              this.pcMirrorUrl = targetUrl;
              if (wasOpen) {
                try {
                  this.pcMirrorWebCtrl.loadUrl(targetUrl);
                } catch (_eLoad) {
                }
              } else {
                this.pcMirrorQuality = 'fast';
                this.setPcMirrorMode(true);
              }
              return;
            }
          }
          if (resp.responseCode === 401 || resp.responseCode === 403) {
            break;
          }
        } catch (_eReq) {
          lastCode = 0;
        } finally {
          try {
            req.destroy();
          } catch (_e2) {
          }
        }
        if (attempt < 2) {
          await new Promise<void>((resolve) => {
            setTimeout(() => resolve(), 200);
          });
        }
      }
      if (lastCode > 0) {
        this.showBgToast(`无法启动电脑镜像 (HTTP ${lastCode})，请确认电脑端已启动`);
      } else {
        this.showBgToast('连接电脑镜像失败，请检查电脑与手机是否在同一 Wi-Fi');
      }
    } finally {
      this.pcMirrorLoading = false;
    }
  }

  private switchPcMirrorQuality(mode: string): void {
    const nextMode: string = mode === 'sharp' ? 'sharp' : (mode === 'turbo' ? 'turbo' : 'fast');
    this.pcMirrorQuality = nextMode;
    this.pcMirrorReconnectAttempts = 0;
    this.clearPcMirrorReconnectTimer();
    try {
      this.pcMirrorWebCtrl.runJavaScript(`window.setMirrorMode && window.setMirrorMode('${nextMode}')`);
    } catch (_e) {
    }
  }

  private runPcMirrorAction(act: string, closeMenu: boolean = true): void {
    this.hapticBubble('key');
    if (act === 'ctrlMode') {
      this.pcMirrorCtrlMode = this.pcMirrorCtrlMode === 'direct' ? 'trackpad' : 'direct';
    } else if (act === 'fit') {
      this.pcMirrorFitMode = this.pcMirrorFitMode === 'contain' ? 'cover' : 'contain';
    }
    try {
      this.pcMirrorWebCtrl.runJavaScript(`window.mirrorAction && window.mirrorAction('${act}')`);
    } catch (_e) {
    }
    if (closeMenu) {
      this.pcMirrorMenuOpen = false;
    }
  }

  private isGpActive(name: string): boolean {
    return this.gpActiveBtns.indexOf(`|${name}|`) >= 0;
  }

  private syncGpActiveState(): void {
    let s: string = '|';
    this.gpActiveSet.forEach((v: string) => {
      s += `${v}|`;
    });
    this.gpActiveBtns = s;
  }

  private handleGpBtnTouch(btn: string, ev: TouchEvent): void {
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0) ? ev.changedTouches[0] : undefined;
    const p0: TouchObject | undefined = changed ?? ((ev.touches && ev.touches.length > 0) ? ev.touches[0] : undefined);
    const fid: number = p0 ? p0.id : -1;
    if (ev.type === TouchType.Down) {
      if (!this.gpActiveSet.has(btn)) {
        this.gpActiveSet.add(btn);
        this.gpBtnFingers.set(btn, fid);
        this.syncGpActiveState();
        this.hapticBubble('key');
        this.server.enqueuePcCommand(JSON.stringify({ type: 'gamepad', btn: btn, state: 'down' }));
      }
    } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      const expectedFid: number = this.gpBtnFingers.get(btn) ?? -1;
      if (ev.type === TouchType.Up && expectedFid !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
        !this.hasTouchId(ev.changedTouches, expectedFid)) {
        return;
      }
      if (this.gpActiveSet.has(btn)) {
        this.gpActiveSet.delete(btn);
        this.gpBtnFingers.delete(btn);
        this.syncGpActiveState();
        this.server.enqueuePcCommand(JSON.stringify({ type: 'gamepad', btn: btn, state: 'up' }));
      }
    }
  }

  private handleGpTriggerTouch(trig: 'lt' | 'rt', ev: TouchEvent): void {
    const key: string = trig.toUpperCase();
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0) ? ev.changedTouches[0] : undefined;
    const p0: TouchObject | undefined = changed ?? ((ev.touches && ev.touches.length > 0) ? ev.touches[0] : undefined);
    const fid: number = p0 ? p0.id : -1;
    if (ev.type === TouchType.Down) {
      if (!this.gpActiveSet.has(key)) {
        this.gpActiveSet.add(key);
        this.gpBtnFingers.set(key, fid);
        this.syncGpActiveState();
        this.hapticBubble('click');
        if (trig === 'lt') {
          this.server.enqueuePcCommand('{"type":"gamepad","lt":1.0}');
        } else {
          this.server.enqueuePcCommand('{"type":"gamepad","rt":1.0}');
        }
      }
    } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      const expectedFid: number = this.gpBtnFingers.get(key) ?? -1;
      if (ev.type === TouchType.Up && expectedFid !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
        !this.hasTouchId(ev.changedTouches, expectedFid)) {
        return;
      }
      if (this.gpActiveSet.has(key)) {
        this.gpActiveSet.delete(key);
        this.gpBtnFingers.delete(key);
        this.syncGpActiveState();
        if (trig === 'lt') {
          this.server.enqueuePcCommand('{"type":"gamepad","lt":0.0}');
        } else {
          this.server.enqueuePcCommand('{"type":"gamepad","rt":0.0}');
        }
      }
    }
  }

  private handleGpStickTouch(side: 'left' | 'right', radius: number, ev: TouchEvent): void {
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0) ? ev.changedTouches[0] : undefined;
    const isLeft: boolean = side === 'left';
    const curFinger: number = isLeft ? this.gpLeftFinger : this.gpRightFinger;

    if (ev.type === TouchType.Down) {
      if (curFinger !== -1) {
        return;
      }
      const p: TouchObject | undefined = changed ?? ((ev.touches && ev.touches.length > 0) ? ev.touches[0] : undefined);
      if (!p) {
        return;
      }
      if (isLeft) {
        this.gpLeftFinger = p.id;
      } else {
        this.gpRightFinger = p.id;
      }
      this.updateGpStickPos(side, p.x, p.y, radius, true);
      return;
    }

    if (ev.type === TouchType.Move) {
      if (curFinger === -1 || !ev.touches) {
        return;
      }
      let p: TouchObject | undefined = undefined;
      for (let i = 0; i < ev.touches.length; i++) {
        if (ev.touches[i].id === curFinger) {
          p = ev.touches[i];
          break;
        }
      }
      if (p) {
        this.updateGpStickPos(side, p.x, p.y, radius, false);
      }
      return;
    }

    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      if (ev.type === TouchType.Up && curFinger !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
        !this.hasTouchId(ev.changedTouches, curFinger)) {
        return;
      }
      if (isLeft) {
        this.gpLeftFinger = -1;
        this.gpLeftKnobX = 0;
        this.gpLeftKnobY = 0;
        this.server.enqueuePcCommand('{"type":"gamepad","lx":0,"ly":0}');
      } else {
        this.gpRightFinger = -1;
        this.gpRightKnobX = 0;
        this.gpRightKnobY = 0;
        this.server.enqueuePcCommand('{"type":"gamepad","rx":0,"ry":0}');
      }
    }
  }

  private updateGpStickPos(side: 'left' | 'right', localX: number, localY: number, radius: number, force: boolean): void {
    const dx: number = localX - radius;
    const dy: number = localY - radius;
    const maxR: number = radius * 0.72;
    const dist: number = Math.sqrt(dx * dx + dy * dy);
    let clampedX: number = dx;
    let clampedY: number = dy;
    if (dist > maxR && dist > 0) {
      clampedX = (dx / dist) * maxR;
      clampedY = (dy / dist) * maxR;
    }
    const normDist: number = Math.min(1.0, Math.sqrt(clampedX * clampedX + clampedY * clampedY) / maxR);
    let nx: number = 0;
    let ny: number = 0;
    // 8% anti-drift radial deadzone with smooth rescaling
    if (normDist >= 0.08) {
      const scaled: number = (normDist - 0.08) / 0.92;
      const rawDirX: number = (clampedX / maxR) / normDist;
      const rawDirY: number = (-clampedY / maxR) / normDist;
      nx = Math.round(rawDirX * scaled * 100) / 100;
      ny = Math.round(rawDirY * scaled * 100) / 100;
    }

    if (side === 'left') {
      this.gpLeftKnobX = clampedX;
      this.gpLeftKnobY = clampedY;
    } else {
      this.gpRightKnobX = clampedX;
      this.gpRightKnobY = clampedY;
    }

    if (force) {
      this.hapticBubble('key');
    }
    const now: number = Date.now();
    const lastTs: number = side === 'left' ? this.gpLastLeftStickTs : this.gpLastRightStickTs;
    if (!force && now - lastTs < 12) {
      return;
    }
    if (side === 'left') {
      this.gpLastLeftStickTs = now;
      this.server.enqueuePcCommand(JSON.stringify({ type: 'gamepad', lx: nx, ly: ny }));
    } else {
      this.gpLastRightStickTs = now;
      this.server.enqueuePcCommand(JSON.stringify({ type: 'gamepad', rx: nx, ry: ny }));
    }
  }

  onBackPress(): boolean {
    if (this.showAddPcModal) {
      this.showAddPcModal = false;
      return true;
    }
    if (this.showSettings) {
      this.showSettings = false;
      return true;
    }
    if (this.pcMirrorOpen) {
      this.setPcMirrorMode(false);
      return true;
    }
    if (this.opticalMouseOpen) {
      if (this.mouseMoreMenuOpen) {
        this.mouseMoreMenuOpen = false;
        return true;
      }
      this.setOpticalMouseMode(false);
      return true;
    }
    if (this.gamepadOpen) {
      this.setGamepadMode(false);
      return true;
    }
    if (this.landscapePadOpen) {
      this.setLandscapeMode(false);
      return true;
    }
    return false;
  }

  private hapticBubble(style: 'key' | 'click' | 'release' | 'gesture'): void {
    // Stronger crisp tactile feedback using usage:'touch' so it stays 100% silent in Mute/DND mode.
    try {
      let effectId: string = 'haptic.effect.hard';
      let intensity: number = 100;
      let fallbackMs: number = 28;
      if (style === 'click') {
        effectId = 'haptic.effect.hard';
        intensity = 100;
        fallbackMs = 34;
      } else if (style === 'release') {
        effectId = 'haptic.effect.sharp';
        intensity = 85;
        fallbackMs = 18;
      } else if (style === 'gesture') {
        effectId = 'haptic.effect.hard';
        intensity = 100;
        fallbackMs = 42;
      } else {
        effectId = 'haptic.effect.hard';
        intensity = 100;
        fallbackMs = 28;
      }
      if (this.isHarmonyPc()) {
        return;
      }
      vibrator.startVibration(
        { type: 'preset', effectId: effectId, count: 1, intensity: intensity },
        { usage: 'touch' }
      ).catch(() => {
        vibrator.startVibration(
          { type: 'time', duration: fallbackMs },
          { usage: 'touch' }
        ).catch(() => {});
      });
    } catch (_e) {
    }
  }

  private handleZoomSliderTouch(ev: TouchEvent, vertical: boolean): void {
    const t: TouchObject | undefined = ev.changedTouches[0] ?? ev.touches[0];
    if (!t) {
      return;
    }
    const pos: number = vertical ? t.y : t.x;
    const maxOff: number = vertical ? 24 : 20;
    const stepVp: number = 14;
    if (ev.type === TouchType.Down) {
      this.zoomDragging = true;
      this.zoomStartPos = pos;
      this.zoomLastPos = pos;
      this.zoomAcc = 0;
      this.hapticBubble('key');
      return;
    }
    if (ev.type === TouchType.Move && this.zoomDragging) {
      const delta: number = pos - this.zoomLastPos;
      this.zoomLastPos = pos;
      const offset: number = Math.max(-maxOff, Math.min(maxOff, pos - this.zoomStartPos));
      if (vertical) {
        this.zoomKnobY = offset;
      } else {
        this.zoomKnobX = offset;
      }
      // Horizontal: right = zoom in (+), left = zoom out (-); Vertical: up = zoom in (+), down = zoom out (-)
      const signedDelta: number = vertical ? -delta : delta;
      this.zoomAcc += signedDelta;
      while (Math.abs(this.zoomAcc) >= stepVp) {
        const dir: number = this.zoomAcc > 0 ? 1 : -1;
        this.zoomAcc -= dir * stepVp;
        this.server.sendFastZoom(dir * 120);
        this.showPadHud(dir > 0 ? '滑块放大' : '滑块缩小');
        this.hapticBubble('key');
      }
      return;
    }
    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      this.zoomDragging = false;
      this.zoomAcc = 0;
      this.zoomKnobX = 0;
      this.zoomKnobY = 0;
    }
  }

  private showPadHud(msg: string): void {
    this.padHudText = msg;
    if (this.padHudTimer !== -1) {
      clearTimeout(this.padHudTimer);
      this.padHudTimer = -1;
    }
    this.padHudTimer = setTimeout(() => {
      this.padHudText = '';
      this.padHudTimer = -1;
    }, 900);
  }

  private stopKeyRepeat(): void {
    if (this.repeatDelayTimer !== -1) {
      clearTimeout(this.repeatDelayTimer);
      this.repeatDelayTimer = -1;
    }
    if (this.repeatIntervalTimer !== -1) {
      clearInterval(this.repeatIntervalTimer);
      this.repeatIntervalTimer = -1;
    }
    this.activeRepeatVk = -1;
  }

  private releaseAllTouchpadInputs(): void {
    this.stopKeyRepeat();
    this.cancelPortraitWheelDrag();
    if (this.padHudTimer !== -1) {
      clearTimeout(this.padHudTimer);
      this.padHudTimer = -1;
    }
    this.padHudText = '';
    this.pressedKeyLabel = '';
    this.showMoreMenu = false;
    this.modCtrl = false;
    this.modShift = false;
    this.modAlt = false;
    this.modWin = false;
    this.modComboUsed = false;
    this.modWinComboUsed = false;
    this.modCtrlFinger = -1;
    this.modShiftFinger = -1;
    this.modAltFinger = -1;
    this.modWinFinger = -1;
    this.activeRepeatFinger = -1;
    const hadHeldBtn: boolean = this.leftBtnDown || this.rightBtnDown || this.padDragActive || this.leftHoldCount > 0;
    this.leftBtnDown = false;
    this.rightBtnDown = false;
    this.leftHoldCount = 0;
    this.leftBtnDrag.reset();
    this.rightBtnDrag.reset();
    this.padDragArmed = false;
    this.padDragActive = false;
    this.lastTapUpTs = 0;
    this.downTouchTs = 0;
    this.maxTouchCount = 0;
    this.twoFingerMode = 'none';
    this.multiGestureFired = false;
    if (hadHeldBtn) {
      this.server.enqueuePcCommand('{"type":"release_all"}');
    }
    this.releaseOpticalButtons();
  }

  private pressLeftLogical(): void {
    this.leftHoldCount += 1;
    if (this.leftHoldCount === 1) {
      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'down' }));
    }
  }

  private releaseLeftLogical(): void {
    if (this.leftHoldCount > 0) {
      this.leftHoldCount -= 1;
      if (this.leftHoldCount === 0) {
        this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'up' }));
      }
    }
  }

  private handleMouseBtnTouch(button: string, ev: TouchEvent): void {
    const isLeft: boolean = button === 'left';
    const st: BtnDragState = isLeft ? this.leftBtnDrag : this.rightBtnDrag;
    const now: number = Date.now();
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0) ? ev.changedTouches[0] : undefined;

    if (ev.type === TouchType.Down) {
      const alreadyDown: boolean = isLeft ? this.leftBtnDown : this.rightBtnDown;
      if (alreadyDown) {
        return;
      }
      if (isLeft) {
        this.leftBtnDown = true;
      } else {
        this.rightBtnDown = true;
      }
      st.reset();
      st.downTs = now;
      const p: TouchObject | undefined = changed ?? ((ev.touches && ev.touches.length > 0) ? ev.touches[0] : undefined);
      if (p) {
        st.fingerId = p.id;
        st.lastWinX = p.windowX;
        st.lastWinY = p.windowY;
      }
      this.hapticBubble('click');
      if (isLeft) {
        this.pressLeftLogical();
      } else {
        this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'down' }));
      }
      return;
    }

    if (ev.type === TouchType.Move) {
      const active: boolean = isLeft ? this.leftBtnDown : this.rightBtnDown;
      if (!active) {
        return;
      }
      let p: TouchObject | undefined = undefined;
      if (ev.touches) {
        for (let i = 0; i < ev.touches.length; i++) {
          if (ev.touches[i].id === st.fingerId) {
            p = ev.touches[i];
            break;
          }
        }
      }
      if (!p) {
        return;
      }
      const rawDx: number = p.windowX - st.lastWinX;
      const rawDy: number = p.windowY - st.lastWinY;
      st.lastWinX = p.windowX;
      st.lastWinY = p.windowY;
      if (Math.abs(rawDx) > 180 || Math.abs(rawDy) > 180) {
        return;
      }
      const dist: number = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
      st.movedDist += dist;
      // Allow long-press or deliberate slide on the Left/Right button itself to drag-select / drag-window
      if (st.movedDist < 6 && (now - st.downTs) < 160) {
        return;
      }
      const gain: number = dist > 14 ? 2.6 : (dist > 6 ? 2.0 : 1.5);
      st.accDx += rawDx * gain;
      st.accDy += rawDy * gain;
      if ((st.lastMoveTs === 0 || now - st.lastMoveTs >= 6) &&
        (Math.abs(st.accDx) >= 1 || Math.abs(st.accDy) >= 1)) {
        const sendX: number = Math.round(st.accDx);
        const sendY: number = Math.round(st.accDy);
        st.accDx -= sendX;
        st.accDy -= sendY;
        st.lastMoveTs = now;
        if (sendX !== 0 || sendY !== 0) {
          this.server.sendFastMove(sendX, sendY);
        }
      }
      return;
    }

    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      if (ev.type === TouchType.Up && st.fingerId !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
        !this.hasTouchId(ev.changedTouches, st.fingerId)) {
        return;
      }
      if (Math.abs(st.accDx) >= 1 || Math.abs(st.accDy) >= 1) {
        const sendX: number = Math.round(st.accDx);
        const sendY: number = Math.round(st.accDy);
        st.accDx = 0;
        st.accDy = 0;
        if (sendX !== 0 || sendY !== 0) {
          this.server.sendFastMove(sendX, sendY);
        }
      }
      st.reset();
      const wasDown: boolean = isLeft ? this.leftBtnDown : this.rightBtnDown;
      if (wasDown) {
        if (isLeft) {
          this.leftBtnDown = false;
          this.hapticBubble('release');
          this.releaseLeftLogical();
        } else {
          this.rightBtnDown = false;
          this.hapticBubble('release');
          this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'up' }));
        }
      }
    }
  }

  private computeCentroid(touches: TouchObject[]): number[] {
    let sx: number = 0;
    let sy: number = 0;
    const n: number = touches.length;
    for (let i = 0; i < n; i++) {
      sx += touches[i].x;
      sy += touches[i].y;
    }
    return n > 0 ? [sx / n, sy / n] : [0, 0];
  }

  private hasTouchId(list: TouchObject[] | undefined, targetId: number): boolean {
    if (!list || targetId === -1) {
      return false;
    }
    for (let i = 0; i < list.length; i++) {
      if (list[i].id === targetId) {
        return true;
      }
    }
    return false;
  }

  private isMouseBtnFinger(id: number): boolean {
    const now: number = Date.now();
    return (this.leftBtnDrag.fingerId !== -1 && id === this.leftBtnDrag.fingerId) ||
      (this.rightBtnDrag.fingerId !== -1 && id === this.rightBtnDrag.fingerId) ||
      (this.opticalWheelFingerId !== -1 && id === this.opticalWheelFingerId) ||
      (this.lastOpticalWheelFingerId !== -1 && id === this.lastOpticalWheelFingerId && (now - this.lastOpticalWheelUpMs) < 120) ||
      (this.wheelDragFingerId !== -1 && id === this.wheelDragFingerId) ||
      (this.wheelDragLastFingerId !== -1 && id === this.wheelDragLastFingerId && (now - this.wheelDragLastUpMs) < 120);
  }

  private handlePadTouch(event: TouchEvent): void {
    const changedList: TouchObject[] = event.changedTouches ? event.changedTouches : [];
    if (changedList.length > 0) {
      let allMouseBtns: boolean = true;
      for (let i = 0; i < changedList.length; i++) {
        if (!this.isMouseBtnFinger(changedList[i].id)) {
          allMouseBtns = false;
          break;
        }
      }
      if (allMouseBtns) {
        return;
      }
    }
    const rawTouches: TouchObject[] = event.touches ? event.touches : [];
    const touches: TouchObject[] = [];
    for (let i = 0; i < rawTouches.length; i++) {
      const t: TouchObject = rawTouches[i];
      if (this.isMouseBtnFinger(t.id)) {
        continue;
      }
      touches.push(t);
    }
    const count: number = touches.length;
    const now: number = Date.now();

    if (event.type === TouchType.Cancel) {
      if (this.maxTouchCount === 1 && (Math.abs(this.accDx) >= 1 || Math.abs(this.accDy) >= 1)) {
        const sendX: number = Math.round(this.accDx);
        const sendY: number = Math.round(this.accDy);
        if (sendX !== 0 || sendY !== 0) {
          this.server.sendFastMove(sendX, sendY);
        }
      }
      if (this.padDragActive) {
        this.padDragActive = false;
        this.releaseLeftLogical();
      }
      this.padDragArmed = false;
      this.maxTouchCount = 0;
      this.twoFingerMode = 'none';
      this.multiGestureFired = false;
      this.accDx = 0;
      this.accDy = 0;
      return;
    }

    if (event.type === TouchType.Up) {
      if (this.maxTouchCount === 1 && (Math.abs(this.accDx) >= 1 || Math.abs(this.accDy) >= 1)) {
        const sendX: number = Math.round(this.accDx);
        const sendY: number = Math.round(this.accDy);
        this.accDx = 0;
        this.accDy = 0;
        if (sendX !== 0 || sendY !== 0) {
          this.server.sendFastMove(sendX, sendY);
        }
      }
      // Compute true remaining pad fingers by excluding all lifted changedTouches IDs
      let remainingCount: number = 0;
      for (let i = 0; i < touches.length; i++) {
        if (!this.hasTouchId(changedList, touches[i].id)) {
          remainingCount += 1;
        }
      }
      if (this.padDragActive && remainingCount === 0) {
        this.padDragActive = false;
        this.padDragArmed = false;
        this.releaseLeftLogical();
        this.maxTouchCount = 0;
        return;
      }

      // Only fire taps when all pad fingers have lifted off
      if (remainingCount === 0) {
        const elapsed: number = now - this.downTouchTs;
        if (!this.multiGestureFired && this.twoFingerMode === 'none') {
          if (this.maxTouchCount >= 4 && elapsed < 280 && this.movedDist < 22) {
            this.hapticBubble('gesture');
            this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'notif_center' }));
            this.showPadHud('四指轻点 · 通知中心');
          } else if (this.maxTouchCount === 3 && elapsed < 260 && this.movedDist < 18) {
            this.hapticBubble('gesture');
            this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'win_search' }));
            this.showPadHud('三指轻点 · Windows 搜索');
          } else if (this.maxTouchCount === 2 && elapsed < 240 && this.movedDist < 14) {
            this.hapticBubble('click');
            this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: 'right' }));
          } else if (this.maxTouchCount === 1 && elapsed < 230 && this.movedDist < 10 && !this.leftBtnDown && !this.rightBtnDown) {
            this.hapticBubble('key');
            this.server.enqueuePcCommand(JSON.stringify({ type: 'click', button: 'left' }));
            this.lastTapUpTs = now;
          }
        }
        this.padDragArmed = false;
        this.maxTouchCount = 0;
        this.twoFingerMode = 'none';
        this.multiGestureFired = false;
      }
      return;
    }

    if (count === 0) {
      return;
    }
    const p0: TouchObject = touches[0];

    if (event.type === TouchType.Down) {
      if (count === 1) {
        this.downTouchX = p0.x;
        this.downTouchY = p0.y;
        this.lastTouchX = p0.x;
        this.lastTouchY = p0.y;
        this.downTouchTs = now;
        this.maxTouchCount = 1;
        this.movedDist = 0;
        this.accDx = 0;
        this.accDy = 0;
        this.accScrollX = 0;
        this.accScrollY = 0;
        this.accPinch = 0;
        this.twoFingerMode = 'none';
        this.multiGestureFired = false;
        this.lastMoveTs = 0;
        // Double-tap-and-drag arming (2nd tap within 260ms)
        this.padDragArmed = (now - this.lastTapUpTs) < 260;
        this.padDragActive = false;
      } else if (count >= 2) {
        if (this.padDragActive) {
          this.padDragActive = false;
          this.releaseLeftLogical();
        }
        this.padDragArmed = false;
        if (count > this.maxTouchCount) {
          this.maxTouchCount = count;
          const c: number[] = this.computeCentroid(touches);
          this.multiStartX = c[0];
          this.multiStartY = c[1];
          this.multiLastX = c[0];
          this.multiLastY = c[1];
          this.accScrollX = 0;
          this.accScrollY = 0;
          this.accPinch = 0;
          this.twoFingerMode = 'none';
          this.multiGestureFired = false;
          if (count === 2) {
            const dx01: number = touches[1].x - touches[0].x;
            const dy01: number = touches[1].y - touches[0].y;
            this.lastPinchDist = Math.sqrt(dx01 * dx01 + dy01 * dy01);
          }
        }
      }
      return;
    }

    if (event.type === TouchType.Move) {
      if (count >= 3) {
        if (count > this.maxTouchCount) {
          this.maxTouchCount = count;
          const cInit: number[] = this.computeCentroid(touches);
          this.multiStartX = cInit[0];
          this.multiStartY = cInit[1];
          this.multiLastX = cInit[0];
          this.multiLastY = cInit[1];
          this.multiGestureFired = false;
        }
        const c: number[] = this.computeCentroid(touches);
        const totalDx: number = c[0] - this.multiStartX;
        const totalDy: number = c[1] - this.multiStartY;
        const stepDist: number = Math.sqrt(
          (c[0] - this.multiLastX) * (c[0] - this.multiLastX) +
          (c[1] - this.multiLastY) * (c[1] - this.multiLastY)
        );
        this.multiLastX = c[0];
        this.multiLastY = c[1];
        this.movedDist += stepDist;

        if (!this.multiGestureFired && (Math.abs(totalDx) >= 44 || Math.abs(totalDy) >= 44)) {
          this.multiGestureFired = true;
          this.hapticBubble('gesture');
          const horizontal: boolean = Math.abs(totalDx) > Math.abs(totalDy);
          if (this.maxTouchCount >= 4) {
            if (horizontal) {
              if (totalDx < 0) {
                this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'desk_right' }));
                this.showPadHud('四指左滑 · 下一个桌面');
              } else {
                this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'desk_left' }));
                this.showPadHud('四指右滑 · 上一个桌面');
              }
            } else if (totalDy < 0) {
              this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'task_view' }));
              this.showPadHud('四指上滑 · 多任务视图');
            } else {
              this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'desktop' }));
              this.showPadHud('四指下滑 · 显示桌面');
            }
          } else {
            // 3-finger Windows 11 Precision Touchpad gestures
            if (horizontal) {
              if (totalDx > 0) {
                this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'alt_tab' }));
                this.showPadHud('三指右滑 · 切换应用');
              } else {
                this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'alt_shift_tab' }));
                this.showPadHud('三指左滑 · 上一个应用');
              }
            } else if (totalDy < 0) {
              this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'task_view' }));
              this.showPadHud('三指上滑 · 多任务视图');
            } else {
              this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: 'desktop' }));
              this.showPadHud('三指下滑 · 显示桌面');
            }
          }
        }
        return;
      }

      if (count === 2) {
        if (this.maxTouchCount >= 3) {
          return;
        }
        this.maxTouchCount = 2;
        const p1: TouchObject = touches[1];
        const midX: number = (p0.x + p1.x) * 0.5;
        const midY: number = (p0.y + p1.y) * 0.5;
        const sdx: number = midX - this.multiLastX;
        const sdy: number = midY - this.multiLastY;
        this.multiLastX = midX;
        this.multiLastY = midY;

        const curDist: number = Math.sqrt((p1.x - p0.x) * (p1.x - p0.x) + (p1.y - p0.y) * (p1.y - p0.y));
        const dPinch: number = this.lastPinchDist > 0 ? (curDist - this.lastPinchDist) : 0;
        this.lastPinchDist = curDist;

        this.movedDist += Math.sqrt(sdx * sdx + sdy * sdy) + Math.abs(dPinch) * 0.5;
        this.accScrollX += sdx;
        this.accScrollY += sdy;
        this.accPinch += dPinch;

        // Pinch-to-zoom intentionally disabled on trackpad to prevent accidental zoom;
        // two-finger drag is dedicated to smooth scrolling (use zoom slider for zoom).
        if (this.twoFingerMode === 'none') {
          if (Math.abs(this.accScrollY) >= 10 && Math.abs(this.accScrollY) >= Math.abs(this.accScrollX)) {
            this.twoFingerMode = 'scroll_v';
          } else if (Math.abs(this.accScrollX) >= 14 && Math.abs(this.accScrollX) > Math.abs(this.accScrollY) * 1.2) {
            this.twoFingerMode = 'scroll_h';
          }
        }

        if (this.twoFingerMode === 'scroll_h') {
          if (Math.abs(this.accScrollX) >= 12) {
            const hDelta: number = Math.round(-this.accScrollX * 5);
            this.accScrollX = 0;
            this.server.sendFastHScroll(hDelta);
          }
        } else if (this.twoFingerMode === 'scroll_v') {
          if (Math.abs(this.accScrollY) >= 10) {
            const vDelta: number = Math.round(this.accScrollY * 6);
            this.accScrollY = 0;
            if (this.modCtrl) {
              this.modComboUsed = true;
              this.server.sendFastZoom(vDelta);
            } else {
              this.server.sendFastScroll(vDelta);
            }
          }
        }
        return;
      }

      // Single-finger move (guard against residual finger lift from 2/3/4-finger gestures)
      if (this.maxTouchCount >= 2) {
        return;
      }
      const rawDx: number = p0.x - this.lastTouchX;
      const rawDy: number = p0.y - this.lastTouchY;
      this.lastTouchX = p0.x;
      this.lastTouchY = p0.y;
      // Guard against 180-degree landscape flip coordinate teleport (P1-21)
      if (Math.abs(rawDx) > 180 || Math.abs(rawDy) > 180) {
        return;
      }
      const dist: number = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
      this.movedDist += dist;

      // Engage double-tap-and-drag once finger moves slightly
      if (this.padDragArmed && !this.padDragActive && this.movedDist >= 6) {
        this.padDragActive = true;
        this.hapticBubble('click');
        this.pressLeftLogical();
        this.showPadHud('拖拽选中中');
      }

      const gain: number = dist > 14 ? 2.8 : (dist > 6 ? 2.1 : 1.5);
      this.accDx += rawDx * gain;
      this.accDy += rawDy * gain;
      if ((this.lastMoveTs === 0 || now - this.lastMoveTs >= 6) && (Math.abs(this.accDx) >= 1 || Math.abs(this.accDy) >= 1)) {
        const sendX: number = Math.round(this.accDx);
        const sendY: number = Math.round(this.accDy);
        this.accDx -= sendX;
        this.accDy -= sendY;
        this.lastMoveTs = now;
        if (sendX !== 0 || sendY !== 0) {
          this.server.sendFastMove(sendX, sendY);
        }
      }
      return;
    }
  }

  private isKeyPressedVisual(k: PcKeyDef): boolean {
    if (k.mod === 'ctrl') { return this.modCtrl; }
    if (k.mod === 'shift') { return this.modShift; }
    if (k.mod === 'alt') { return this.modAlt; }
    if (k.mod === 'win') { return this.modWin; }
    return this.pressedKeyLabel === k.label;
  }

  private sendKeyWithActiveMods(vk: number): void {
    const mods: string[] = [];
    if (this.modCtrl) { mods.push('ctrl'); }
    if (this.modShift) { mods.push('shift'); }
    if (this.modAlt) { mods.push('alt'); }
    if (this.modWin) { mods.push('win'); }
    if (mods.length > 0) {
      this.modComboUsed = true;
      if (this.modWin) {
        this.modWinComboUsed = true;
      }
    }
    this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: vk, mods: mods }));
  }

  private handlePcKeyTouch(k: PcKeyDef, ev: TouchEvent): void {
    const changed: TouchObject | undefined = (ev.changedTouches && ev.changedTouches.length > 0) ? ev.changedTouches[0] : undefined;
    const p0: TouchObject | undefined = changed ?? ((ev.touches && ev.touches.length > 0) ? ev.touches[0] : undefined);
    const fid: number = p0 ? p0.id : -1;

    if (k.mod) {
      if (ev.type === TouchType.Down) {
        this.modComboUsed = false;
        if (k.mod === 'win') {
          this.modWinComboUsed = false;
        }
        this.hapticBubble('key');
        if (k.mod === 'ctrl') { this.modCtrl = true; this.modCtrlFinger = fid; }
        else if (k.mod === 'shift') { this.modShift = true; this.modShiftFinger = fid; }
        else if (k.mod === 'alt') { this.modAlt = true; this.modAltFinger = fid; }
        else if (k.mod === 'win') { this.modWin = true; this.modWinFinger = fid; }
      } else if (ev.type === TouchType.Move) {
        const expectedFid: number = k.mod === 'ctrl' ? this.modCtrlFinger :
          (k.mod === 'shift' ? this.modShiftFinger : (k.mod === 'alt' ? this.modAltFinger : this.modWinFinger));
        if (p0 && expectedFid !== -1 && p0.id === expectedFid &&
          (p0.x < -14 || p0.y < -14 || p0.x > 180 || p0.y > 56)) {
          if (k.mod === 'ctrl') { this.modCtrl = false; this.modCtrlFinger = -1; }
          else if (k.mod === 'shift') { this.modShift = false; this.modShiftFinger = -1; }
          else if (k.mod === 'alt') { this.modAlt = false; this.modAltFinger = -1; }
          else if (k.mod === 'win') { this.modWin = false; this.modWinFinger = -1; }
        }
      } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
        const expectedFid: number = k.mod === 'ctrl' ? this.modCtrlFinger :
          (k.mod === 'shift' ? this.modShiftFinger : (k.mod === 'alt' ? this.modAltFinger : this.modWinFinger));
        if (ev.type === TouchType.Up && expectedFid !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
          !this.hasTouchId(ev.changedTouches, expectedFid)) {
          return;
        }
        const tapWinSolo: boolean = (k.mod === 'win' && this.modWin && !this.modWinComboUsed && ev.type === TouchType.Up);
        if (k.mod === 'ctrl') { this.modCtrl = false; this.modCtrlFinger = -1; }
        else if (k.mod === 'shift') { this.modShift = false; this.modShiftFinger = -1; }
        else if (k.mod === 'alt') { this.modAlt = false; this.modAltFinger = -1; }
        else if (k.mod === 'win') { this.modWin = false; this.modWinFinger = -1; }
        if (tapWinSolo) {
          this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: 0x5B, mods: [] }));
        }
      }
      return;
    }

    if (ev.type === TouchType.Down) {
      this.pressedKeyLabel = k.label;
      this.hapticBubble('key');
      this.sendKeyWithActiveMods(k.vk);
      // Enable real PC keyboard long-press auto-repeat (Backspace ⌫, Arrows, Space, Enter, letters/digits)
      const repeatable: boolean = k.vk !== 0x1B && k.vk !== 0x10;
      if (repeatable) {
        this.stopKeyRepeat();
        this.activeRepeatVk = k.vk;
        this.activeRepeatFinger = fid;
        this.repeatTickCount = 0;
        this.repeatStartTs = Date.now();
        const targetVk: number = k.vk;
        this.repeatDelayTimer = setTimeout(() => {
          this.repeatDelayTimer = -1;
          if (this.activeRepeatVk !== targetVk) {
            return;
          }
          this.repeatIntervalTimer = setInterval(() => {
            if (this.activeRepeatVk !== targetVk || (Date.now() - this.repeatStartTs) > 12000) {
              this.stopKeyRepeat();
              return;
            }
            this.repeatTickCount += 1;
            if (this.repeatTickCount % 3 === 1) {
              this.hapticBubble('release');
            }
            this.sendKeyWithActiveMods(targetVk);
          }, 55);
        }, 340);
      }
      return;
    }

    if (ev.type === TouchType.Move) {
      if (this.activeRepeatVk === k.vk && p0 &&
        (this.activeRepeatFinger === -1 || p0.id === this.activeRepeatFinger) &&
        (p0.x < -16 || p0.y < -16 || p0.x > 260 || p0.y > 60)) {
        if (this.pressedKeyLabel === k.label) {
          this.pressedKeyLabel = '';
        }
        this.stopKeyRepeat();
        this.activeRepeatFinger = -1;
      }
      return;
    }

    if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
      if (ev.type === TouchType.Up && this.activeRepeatFinger !== -1 && ev.changedTouches && ev.changedTouches.length > 0 &&
        !this.hasTouchId(ev.changedTouches, this.activeRepeatFinger)) {
        return;
      }
      if (this.pressedKeyLabel === k.label) {
        this.pressedKeyLabel = '';
      }
      if (this.activeRepeatVk === k.vk) {
        this.stopKeyRepeat();
        this.activeRepeatFinger = -1;
      }
    }
  }

  private getKeyShortcutHint(k: PcKeyDef): string {
    if (k.mod) {
      return '';
    }
    if (this.modCtrl && !this.modAlt && !this.modWin) {
      if (k.vk === 0x43) { return '复制'; }
      if (k.vk === 0x56) { return '粘贴'; }
      if (k.vk === 0x58) { return '剪切'; }
      if (k.vk === 0x41) { return '全选'; }
      if (k.vk === 0x5A) { return '撤销'; }
      if (k.vk === 0x59) { return '重做'; }
      if (k.vk === 0x53) { return '保存'; }
      if (k.vk === 0x46) { return '查找'; }
      if (k.vk === 0x57) { return '关闭'; }
      if (k.vk === 0x54) { return '新标签'; }
      if (k.vk === 0x4E) { return '新建'; }
      if (k.vk === 0x52) { return '刷新'; }
      if (k.vk === 0x50) { return '打印'; }
    } else if (this.modWin && !this.modCtrl && !this.modAlt) {
      if (k.vk === 0x44) { return '桌面'; }
      if (k.vk === 0x45) { return '文件'; }
      if (k.vk === 0x4C) { return '锁屏'; }
      if (k.vk === 0x56) { return '剪贴板'; }
      if (k.vk === 0x53) { return '搜索'; }
      if (k.vk === 0x09) { return '任务'; }
    }
    return '';
  }

  private getKeyDisplayLabel(k: PcKeyDef): string {
    const hint: string = this.getKeyShortcutHint(k);
    return hint.length > 0 ? hint : k.label;
  }

  @Builder
  buildPcKeyboardRow(keys: PcKeyDef[]) {
    Row({ space: 4 }) {
      ForEach(keys, (k: PcKeyDef) => {
        Text(this.getKeyDisplayLabel(k))
          .layoutWeight(k.weight ?? 1)
          .height(34)
          .textAlign(TextAlign.Center)
          .fontSize(this.getKeyDisplayLabel(k).length > 2 ? 10 : (this.getKeyShortcutHint(k).length > 0 ? 12 : 13))
          .fontWeight(this.getKeyShortcutHint(k).length > 0 || k.vk === 0x0D ? FontWeight.Medium : FontWeight.Normal)
          .fontColor(this.isKeyPressedVisual(k) || k.vk === 0x0D
            ? this.fgBtnActive()
            : (this.getKeyShortcutHint(k).length > 0 ? this.signalColor() : this.fgInk()))
          .backgroundColor(this.isKeyPressedVisual(k) || k.vk === 0x0D
            ? this.bgBtnActive()
            : (this.getKeyShortcutHint(k).length > 0 ? this.signalSoft() : this.bgBtn()))
          .borderRadius(6)
          .border({
            width: 0.5,
            color: this.isKeyPressedVisual(k) || k.vk === 0x0D
              ? this.bgBtnActive()
              : (this.getKeyShortcutHint(k).length > 0 ? this.signalBorder() : this.lineStrong())
          })
          .onTouch((ev: TouchEvent) => {
            this.handlePcKeyTouch(k, ev);
          })
      }, (k: PcKeyDef) => `${k.label}_${k.vk}`)
    }
    .width('100%')
  }

  private runMoreAction(actionName: string): void {
    this.hapticBubble('key');
    this.server.enqueuePcCommand(JSON.stringify({ type: 'action', name: actionName }));
    this.showMoreMenu = false;
  }

  @Builder
  buildLandscapeTouchpad() {
    Stack({ alignContent: Alignment.TopStart }) {
      Column({ space: 0 }) {
        // Keyboard Area on TOP: Portrait uses normal mobile system keyboard (TextInput); Landscape uses full 5-row PC QWERTY keyboard
        if (this.showKbBar && !this.padIsPortrait) {
          Column({ space: 4 }) {
            this.buildPcKeyboardRow(PC_KB_ROW1)
            this.buildPcKeyboardRow(PC_KB_ROW2)
            this.buildPcKeyboardRow(PC_KB_ROW3)
            this.buildPcKeyboardRow(PC_KB_ROW4)
            this.buildPcKeyboardRow(PC_KB_ROW5)
          }
          .width('100%')
          .padding({ left: 10, right: 10, top: 8, bottom: 6 })
          .backgroundColor(this.bgInset())
          .border({ width: { bottom: 0.5 }, color: this.lineColor() })
        } else if (this.showKbBar && this.padIsPortrait) {
          Column({ space: 0 }) {
            Column({ space: 8 }) {
              Row({ space: 6 }) {
                TextInput({
                  text: this.padPortraitTextInput,
                  placeholder: '使用手机键盘输入，回车直接发送到电脑...'
                })
                  .id('pad_portrait_kb_input')
                  .layoutWeight(1)
                  .height(38)
                  .fontSize(14)
                  .fontColor(this.fgInk())
                  .placeholderColor(this.fgMuted())
                  .backgroundColor(this.bgSurface())
                  .borderRadius(10)
                  .border({ width: 0.5, color: this.lineStrong() })
                  .enterKeyType(EnterKeyType.Send)
                  .focusable(true)
                  .defaultFocus(true)
                  .enableKeyboardOnFocus(true)
                  .onAppear(() => {
                    try {
                      this.getUIContext().getFocusController().requestFocus('pad_portrait_kb_input');
                    } catch (_) {
                      try { focusControl.requestFocus('pad_portrait_kb_input'); } catch (_e) {}
                    }
                  })
                  .onChange((val: string) => {
                    this.padPortraitTextInput = val;
                  })
                  .onSubmit(() => {
                    this.hapticBubble('key');
                    this.sendPortraitPadText();
                  })

                Button('发送')
                  .height(38)
                  .padding({ left: 12, right: 12 })
                  .fontSize(13)
                  .fontWeight(FontWeight.Medium)
                  .backgroundColor(this.bgBtnActive())
                  .fontColor(this.fgBtnActive())
                  .borderRadius(10)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.sendPortraitPadText();
                  })
              }
              .width('100%')

              Row({ space: 6 }) {
                Button('退格')
                  .layoutWeight(1).height(30).fontSize(12)
                  .backgroundColor(this.bgBtn()).fontColor(this.fgInk()).borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: 8, mods: [] }));
                  })
                Button('回车')
                  .layoutWeight(1).height(30).fontSize(12)
                  .backgroundColor(this.bgBtn()).fontColor(this.fgInk()).borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: 13, mods: [] }));
                  })
                Button('Esc')
                  .layoutWeight(1).height(30).fontSize(12)
                  .backgroundColor(this.bgBtn()).fontColor(this.fgInk()).borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.server.enqueuePcCommand(JSON.stringify({ type: 'key', vk: 27, mods: [] }));
                  })
              }
              .width('100%')
            }
            .width('100%')
            .padding({ left: 12, right: 12, top: Math.max(12, px2vp(this.statusBarHeightPx) + 6), bottom: 8 })
            .backgroundColor(this.bgInset())
            .border({ width: { bottom: 0.5 }, color: this.lineColor() })

            // Protruding centered collapse-keyboard tab directly beneath 退格 / 回车 / Esc
            Row({ space: 4 }) {
              Text('⌃')
                .fontSize(12)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgSub())
              Text('收起键盘')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgSub())
            }
            .height(26)
            .padding({ left: 18, right: 18 })
            .justifyContent(FlexAlign.Center)
            .alignItems(VerticalAlign.Center)
            .backgroundColor(this.bgInset())
            .borderRadius({ topLeft: 0, topRight: 0, bottomLeft: 14, bottomRight: 14 })
            .border({
              width: { top: 0, left: 0.5, right: 0.5, bottom: 0.5 },
              color: this.lineStrong()
            })
            .margin({ top: -0.5 })
            .shadow({ radius: 6, color: this.darkMode ? '#40000000' : '#18000000', offsetX: 0, offsetY: 2 })
            .onClick(() => {
              this.hapticBubble('key');
              this.showKbBar = false;
            })
            .hitTestBehavior(HitTestMode.Block)
          }
          .width('100%')
          .alignItems(HorizontalAlign.Center)
        }

        // Full-Screen Immersive Touchpad Area below keyboard (matches Home light/dark theme)
        Stack() {
          Column() {
            Text(this.padHudText.length > 0
              ? this.padHudText
              : (this.padIsPortrait
                ? '单指移动/双击拖拽 · 双指滚轮/右键 · 三指多任务'
                : '单指移动/双击拖拽 · 右上滚轮滑动/轻点中键 · 双指右键 · 三指多任务'))
              .fontSize(11)
              .fontColor(this.padHudText.length > 0 ? this.signalColor() : this.fgMuted())
              .padding({ left: 16, right: 16 })
          }
          .width('100%')
          .height('100%')
          .justifyContent(FlexAlign.Center)
          .backgroundColor(this.bgSurface())
          .onTouch((event: TouchEvent) => {
            this.handlePadTouch(event);
          })

          // Landscape-only Top-Center Keyboard + Orientation Bar (restores previous landscape layout without zoom buttons)
          if (!this.padIsPortrait) {
            Column() {
              Row({ space: 6 }) {
                Row({ space: 6 }) {
                  if (this.showKbBar) {
                    Text('⌃ 收起键盘')
                      .fontSize(12)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.fgBtnActive())
                  } else {
                    Image(this.darkMode ? $r('app.media.ic_keyboard_light') : $r('app.media.ic_keyboard_dark'))
                      .width(15)
                      .height(15)
                    Text('键盘')
                      .fontSize(12)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.fgInk())
                  }
                }
                .height(30)
                .padding({ left: 14, right: 14 })
                .justifyContent(FlexAlign.Center)
                .alignItems(VerticalAlign.Center)
                .backgroundColor(this.showKbBar ? this.bgBtnActive() : this.bgInset())
                .borderRadius(15)
                .border({ width: 0.5, color: this.showKbBar ? this.bgBtnActive() : this.lineStrong() })
                .onClick(() => {
                  this.hapticBubble('key');
                  this.releaseAllTouchpadInputs();
                  this.showKbBar = !this.showKbBar;
                })
                .hitTestBehavior(HitTestMode.Block)

                if (!this.isHarmonyPc()) {
                  Text('竖屏')
                    .height(30)
                    .padding({ left: 10, right: 10 })
                    .textAlign(TextAlign.Center)
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                    .backgroundColor(this.bgInset())
                    .borderRadius(15)
                    .border({ width: 0.5, color: this.lineStrong() })
                    .onClick(() => {
                      this.hapticBubble('key');
                      this.toggleTouchpadOrientation();
                    })
                    .hitTestBehavior(HitTestMode.Block)
                }
              }
              .margin({ top: this.showKbBar ? 6 : 10 })
              .hitTestBehavior(HitTestMode.Transparent)
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.Start)
            .alignItems(HorizontalAlign.Center)
            .hitTestBehavior(HitTestMode.Transparent)
          }

          // Flush-Right Mouse Middle-Button Scroll Wheel (Portrait: thick black drag bar on top + 310vp body; Landscape: upper 3/4)
          if (!this.showKbBar) {
            Stack({ alignContent: Alignment.TopEnd }) {
              Column({ space: 4 }) {
                if (this.padIsPortrait) {
                  Column() {
                    Row()
                      .width(36)
                      .height(6)
                      .borderRadius(3)
                      .backgroundColor(this.portraitWheelDragging ? this.signalColor() : '#000000')
                      .border({
                        width: 1,
                        color: this.portraitWheelDragging ? this.signalColor() : (this.darkMode ? '#5A6475' : '#000000')
                      })
                  }
                  .width(52)
                  .height(22)
                  .justifyContent(FlexAlign.Center)
                  .alignItems(HorizontalAlign.Center)
                  .onTouch((ev: TouchEvent) => this.handlePortraitWheelDragTouch(ev))
                  .hitTestBehavior(HitTestMode.Block)
                }

                Column({ space: 8 }) {
                  Text('▲')
                    .fontSize(10)
                    .fontColor(this.opticalWheelActive ? this.signalColor() : this.fgMuted())
                  Column({ space: 8 }) {
                    ForEach([0, 1, 2, 3, 4, 5, 6, 7], (idx: number) => {
                      Row()
                        .width(idx % 2 === 0 ? 28 : 18)
                        .height(3)
                        .borderRadius(1.5)
                        .backgroundColor(this.opticalWheelActive ? this.signalColor() : this.lineStrong())
                    })
                  }
                  .translate({ y: this.opticalWheelOffset * 0.35 })
                  Column({ space: 2 }) {
                    Text('滚轮')
                      .fontSize(10.5)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.opticalWheelActive ? this.signalColor() : this.fgSub())
                    Text('中键')
                      .fontSize(9.5)
                      .fontColor(this.opticalWheelActive ? this.signalColor() : this.fgMuted())
                  }
                  .alignItems(HorizontalAlign.Center)
                  Text('▼')
                    .fontSize(10)
                    .fontColor(this.opticalWheelActive ? this.signalColor() : this.fgMuted())
                }
                .width(52)
                .height(this.padIsPortrait ? 310 : '75%')
                .justifyContent(FlexAlign.SpaceBetween)
                .alignItems(HorizontalAlign.Center)
                .padding({ top: 14, bottom: 14, left: 4, right: 2 })
                .backgroundColor(this.opticalWheelActive ? this.signalSoft() : this.bgInset())
                .borderRadius(this.padIsPortrait && this.portraitWheelRightVp > 4
                  ? (this.portraitWheelRightVp >= Math.max(0, this.padViewportWidthVp - 56)
                    ? { topLeft: 0, bottomLeft: 0, topRight: 24, bottomRight: 24 }
                    : { topLeft: 24, bottomLeft: 24, topRight: 24, bottomRight: 24 })
                  : { topLeft: 24, bottomLeft: 24, topRight: 0, bottomRight: 0 })
                .border({
                  width: this.padIsPortrait && this.portraitWheelRightVp > 4
                    ? (this.portraitWheelRightVp >= Math.max(0, this.padViewportWidthVp - 56)
                      ? { top: 1, left: 0, bottom: 1, right: 1 }
                      : { top: 1, left: 1, bottom: 1, right: 1 })
                    : { top: 1, left: 1, bottom: 1, right: 0 },
                  color: this.portraitWheelDragging
                    ? this.signalColor()
                    : (this.opticalWheelActive ? this.signalColor() : this.lineStrong())
                })
                .clip(true)
                .onTouch((ev: TouchEvent) => this.handleOpticalWheelTouch(ev))
                .hitTestBehavior(HitTestMode.Block)
              }
              .width(52)
              .margin({
                top: this.padIsPortrait ? this.portraitWheelTopVp : 10,
                right: this.padIsPortrait ? this.portraitWheelRightVp : 0
              })
              .hitTestBehavior(HitTestMode.Transparent)
            }
            .width('100%')
            .height('100%')
            .hitTestBehavior(HitTestMode.Transparent)
          }

          // Embedded Bottom-Center Left/Right Buttons (collapsible; collapsed => Volume- = Left, Volume+ = Right)
          if (!this.showKbBar || this.padIsPortrait) {
            Column() {
              if (!this.mouseBtnsCollapsed) {
                Row({ space: 3 }) {
                  Text('左键')
                    .layoutWeight(1)
                    .height(42)
                    .textAlign(TextAlign.Center)
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .backgroundColor(this.leftBtnDown ? this.bgBtnActive() : this.bgBtn())
                    .fontColor(this.leftBtnDown ? this.fgBtnActive() : this.fgInk())
                    .borderRadius({ topLeft: 10, bottomLeft: 10, topRight: 3, bottomRight: 3 })
                    .onTouch((ev: TouchEvent) => {
                      this.handleMouseBtnTouch('left', ev);
                    })
                    .hitTestBehavior(HitTestMode.Block)

                  Text('右键')
                    .layoutWeight(1)
                    .height(42)
                    .textAlign(TextAlign.Center)
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .backgroundColor(this.rightBtnDown ? this.bgBtnActive() : this.bgBtn())
                    .fontColor(this.rightBtnDown ? this.fgBtnActive() : this.fgInk())
                    .borderRadius({ topLeft: 3, bottomLeft: 3, topRight: 3, bottomRight: 3 })
                    .onTouch((ev: TouchEvent) => {
                      this.handleMouseBtnTouch('right', ev);
                    })
                    .hitTestBehavior(HitTestMode.Block)

                  Text('▾')
                    .width(38)
                    .height(42)
                    .textAlign(TextAlign.Center)
                    .fontSize(14)
                    .fontWeight(FontWeight.Bold)
                    .backgroundColor(this.bgSurface())
                    .fontColor(this.fgSub())
                    .borderRadius({ topLeft: 3, bottomLeft: 3, topRight: 10, bottomRight: 10 })
                    .onClick(() => {
                      this.setMouseBtnsCollapsed(true);
                    })
                    .hitTestBehavior(HitTestMode.Block)
                }
                .width('70%')
                .padding(3)
                .margin({ bottom: 14 })
                .backgroundColor(this.bgInset())
                .borderRadius(13)
                .border({ width: 0.5, color: this.lineStrong() })
                .hitTestBehavior(HitTestMode.Default)
              } else {
                Row({ space: 8 }) {
                  Text('音量−左')
                    .fontSize(11.5)
                    .fontWeight(this.leftBtnDown ? FontWeight.Bold : FontWeight.Medium)
                    .fontColor(this.leftBtnDown ? this.signalColor() : this.fgSub())
                    .maxLines(1)
                  Text('·')
                    .fontSize(11.5)
                    .fontColor(this.fgMuted())
                  Text('音量+右')
                    .fontSize(11.5)
                    .fontWeight(this.rightBtnDown ? FontWeight.Bold : FontWeight.Medium)
                    .fontColor(this.rightBtnDown ? this.signalColor() : this.fgSub())
                    .maxLines(1)
                  Text('展开 ▴')
                    .fontSize(11.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.fgInk())
                    .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                    .backgroundColor(this.bgBtn())
                    .borderRadius(9)
                    .maxLines(1)
                }
                .height(34)
                .padding({ left: 12, right: 6 })
                .margin({ bottom: 14 })
                .alignItems(VerticalAlign.Center)
                .backgroundColor(this.bgInset())
                .borderRadius(17)
                .border({ width: 0.5, color: (this.leftBtnDown || this.rightBtnDown) ? this.signalColor() : this.lineStrong() })
                .onClick(() => {
                  this.setMouseBtnsCollapsed(false);
                })
                .hitTestBehavior(HitTestMode.Block)
              }
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.End)
            .alignItems(HorizontalAlign.Center)
            .hitTestBehavior(HitTestMode.Transparent)
          }

          // Embedded Far-Left Vertical Zoom Slider when landscape keyboard is open
          if (this.showKbBar && !this.padIsPortrait) {
            Column() {
              Column({ space: 4 }) {
                Text('+')
                  .width(34)
                  .height(24)
                  .textAlign(TextAlign.Center)
                  .fontSize(15)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.fgSub())
                  .backgroundColor(this.bgBtn())
                  .borderRadius(7)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.server.sendFastZoom(120);
                    this.showPadHud('放大');
                  })
                  .hitTestBehavior(HitTestMode.Block)

                Stack({ alignContent: Alignment.Center }) {
                  Column()
                    .width(3)
                    .height('70%')
                    .borderRadius(2)
                    .backgroundColor(this.lineStrong())
                  Row()
                    .width(20)
                    .height(22)
                    .borderRadius(10)
                    .backgroundColor(this.signalColor())
                    .translate({ x: 0, y: this.zoomKnobY })
                }
                .width(34)
                .layoutWeight(1)
                .backgroundColor(this.bgSurface())
                .borderRadius(17)
                .border({ width: 0.5, color: this.lineStrong() })
                .onTouch((ev: TouchEvent) => {
                  this.handleZoomSliderTouch(ev, true);
                })
                .hitTestBehavior(HitTestMode.Block)

                Text('−')
                  .width(34)
                  .height(24)
                  .textAlign(TextAlign.Center)
                  .fontSize(15)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.fgSub())
                  .backgroundColor(this.bgBtn())
                  .borderRadius(7)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.server.sendFastZoom(-120);
                    this.showPadHud('缩小');
                  })
                  .hitTestBehavior(HitTestMode.Block)
              }
              .width(44)
              .height('84%')
              .padding(4)
              .margin({ top: 8, bottom: 8, left: 8 })
              .backgroundColor(this.bgInset())
              .borderRadius(11)
              .border({ width: 0.5, color: this.lineStrong() })
              .hitTestBehavior(HitTestMode.Block)
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.Center)
            .alignItems(HorizontalAlign.Start)
            .hitTestBehavior(HitTestMode.Transparent)
          }

          // Embedded Far-Right Left/Right Buttons when landscape keyboard is open (collapsible)
          if (this.showKbBar && !this.padIsPortrait) {
            Column() {
              if (!this.mouseBtnsCollapsed) {
                Column({ space: 2 }) {
                  Text('左键')
                    .width('100%')
                    .layoutWeight(1)
                    .textAlign(TextAlign.Center)
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .backgroundColor(this.leftBtnDown ? this.bgBtnActive() : this.bgBtn())
                    .fontColor(this.leftBtnDown ? this.fgBtnActive() : this.fgInk())
                    .borderRadius({ topLeft: 9, topRight: 9, bottomLeft: 2, bottomRight: 2 })
                    .onTouch((ev: TouchEvent) => {
                      this.handleMouseBtnTouch('left', ev);
                    })
                    .hitTestBehavior(HitTestMode.Block)

                  Text('右键')
                    .width('100%')
                    .layoutWeight(1)
                    .textAlign(TextAlign.Center)
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .backgroundColor(this.rightBtnDown ? this.bgBtnActive() : this.bgBtn())
                    .fontColor(this.rightBtnDown ? this.fgBtnActive() : this.fgInk())
                    .borderRadius({ topLeft: 2, topRight: 2, bottomLeft: 2, bottomRight: 2 })
                    .onTouch((ev: TouchEvent) => {
                      this.handleMouseBtnTouch('right', ev);
                    })
                    .hitTestBehavior(HitTestMode.Block)

                  Text('收起')
                    .width('100%')
                    .height(24)
                    .textAlign(TextAlign.Center)
                    .fontSize(10.5)
                    .fontWeight(FontWeight.Medium)
                    .backgroundColor(this.bgSurface())
                    .fontColor(this.fgSub())
                    .borderRadius({ topLeft: 2, topRight: 2, bottomLeft: 9, bottomRight: 9 })
                    .onClick(() => {
                      this.setMouseBtnsCollapsed(true);
                    })
                    .hitTestBehavior(HitTestMode.Block)
                }
                .width(64)
                .height('84%')
                .padding(3)
                .margin({ top: 8, bottom: 8, right: 8 })
                .backgroundColor(this.bgInset())
                .borderRadius(11)
                .border({ width: 0.5, color: this.lineStrong() })
                .hitTestBehavior(HitTestMode.Default)
              } else {
                Column({ space: 4 }) {
                  Text('音−左')
                    .fontSize(10)
                    .fontColor(this.leftBtnDown ? this.signalColor() : this.fgSub())
                  Text('音+右')
                    .fontSize(10)
                    .fontColor(this.rightBtnDown ? this.signalColor() : this.fgSub())
                  Text('展开')
                    .fontSize(10.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.fgInk())
                    .padding({ left: 6, right: 6, top: 3, bottom: 3 })
                    .backgroundColor(this.bgBtn())
                    .borderRadius(7)
                }
                .width(44)
                .padding({ top: 8, bottom: 8 })
                .margin({ right: 8 })
                .alignItems(HorizontalAlign.Center)
                .backgroundColor(this.bgInset())
                .borderRadius(11)
                .border({ width: 0.5, color: (this.leftBtnDown || this.rightBtnDown) ? this.signalColor() : this.lineStrong() })
                .onClick(() => {
                  this.setMouseBtnsCollapsed(false);
                })
                .hitTestBehavior(HitTestMode.Block)
              }
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.Center)
            .alignItems(HorizontalAlign.End)
            .hitTestBehavior(HitTestMode.Transparent)
          }
        }
        .layoutWeight(1)
        .width('100%')
      }
      .width('100%')
      .height('100%')

      // Floating "更多" Menu Popover (Bottom-Left when keyboard is open so it never covers keyboard keys; Top-Left when closed)
      if (this.showMoreMenu) {
        Stack({ alignContent: this.showKbBar ? Alignment.BottomStart : Alignment.TopStart }) {
          Column()
            .width('100%')
            .height('100%')
            .backgroundColor(this.darkMode ? '#66000000' : '#3316191E')
            .onClick(() => {
              this.showMoreMenu = false;
            })
            .hitTestBehavior(HitTestMode.Block)

          Column({ space: 8 }) {
            Row({ space: 6 }) {
              Button('复制')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgInk()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('ctrl_c'))
              Button('粘贴')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgInk()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('ctrl_v'))
            }.width('100%')

            Row({ space: 6 }) {
              Button('全选')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgSub()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('ctrl_a'))
              Button('撤销')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgSub()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('ctrl_z'))
            }.width('100%')

            Row({ space: 6 }) {
              Button('播放/暂停')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgSub()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('play_pause'))
              Button('静音')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgSub()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('vol_mute'))
            }.width('100%')

            Row({ space: 6 }) {
              Button('回桌面')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.bgInset()).fontColor(this.fgSub()).borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
                .onClick(() => this.runMoreAction('desktop'))
              Button('锁屏')
                .layoutWeight(1).height(34).fontSize(12)
                .backgroundColor(this.signalSoft()).fontColor(this.signalColor()).borderRadius(8)
                .border({ width: 0.5, color: this.signalBorder() })
                .onClick(() => this.runMoreAction('lock'))
            }.width('100%')

            Button('退出触控板')
              .width('100%').height(36).fontSize(12).fontWeight(FontWeight.Medium)
              .backgroundColor(this.bgBtnActive()).fontColor(this.fgBtnActive()).borderRadius(9)
              .onClick(() => {
                this.showMoreMenu = false;
                this.setLandscapeMode(false);
              })
          }
          .width(228)
          .padding(10)
          .margin(this.showKbBar
            ? { bottom: 10, left: 10 }
            : { top: this.padIsPortrait ? Math.max(122, px2vp(this.statusBarHeightPx) + 118) : 46, left: 10 })
          .backgroundColor(this.bgSurface())
          .borderRadius(14)
          .border({ width: 0.5, color: this.lineStrong() })
          .hitTestBehavior(HitTestMode.Default)
          .onClick(() => {
            // Absorb clicks on card padding without dismissing menu
          })
        }
        .width('100%')
        .height('100%')
        .zIndex(20)
      }

      // Floating Top-Left Controls:
      // - Portrait: flush-left vertical column stacked downward from "更多" -> "键盘" -> "横屏"
      // - Landscape: restores previous compact horizontal "更多" pill (landscape keeps top-center 键盘 + 竖屏 bar)
      if (!this.showKbBar) {
        if (this.padIsPortrait) {
          Column({ space: 8 }) {
            Row({ space: 5 }) {
              Image(this.darkMode ? $r('app.media.ic_keyboard_light') : $r('app.media.ic_keyboard_dark'))
                .width(14)
                .height(14)
              Text('键盘')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgInk())
            }
            .height(30)
            .padding({ left: 10, right: 12 })
            .justifyContent(FlexAlign.Center)
            .alignItems(VerticalAlign.Center)
            .backgroundColor(this.bgInset())
            .borderRadius({ topLeft: 0, bottomLeft: 0, topRight: 15, bottomRight: 15 })
            .border({ width: { top: 0.5, right: 0.5, bottom: 0.5, left: 0 }, color: this.lineStrong() })
            .onClick(() => {
              this.hapticBubble('key');
              this.releaseAllTouchpadInputs();
              this.showMoreMenu = false;
              this.showKbBar = true;
              setTimeout(() => {
                try {
                  this.getUIContext().getFocusController().requestFocus('pad_portrait_kb_input');
                } catch (_) {
                  try { focusControl.requestFocus('pad_portrait_kb_input'); } catch (_e) {}
                }
              }, 60);
            })
            .hitTestBehavior(HitTestMode.Block)

            if (!this.isHarmonyPc()) {
              Text('横屏 ↻')
                .height(30)
                .padding({ left: 10, right: 12 })
                .textAlign(TextAlign.Center)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .backgroundColor(this.bgInset())
                .fontColor(this.fgInk())
                .borderRadius({ topLeft: 0, bottomLeft: 0, topRight: 15, bottomRight: 15 })
                .border({ width: { top: 0.5, right: 0.5, bottom: 0.5, left: 0 }, color: this.lineStrong() })
                .onClick(() => {
                  this.hapticBubble('key');
                  this.toggleTouchpadOrientation();
                })
                .hitTestBehavior(HitTestMode.Block)
            }

            Text(this.showMoreMenu ? '✕ 关闭' : '⋯ 更多')
              .height(30)
              .padding({ left: 10, right: 12 })
              .textAlign(TextAlign.Center)
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .backgroundColor(this.showMoreMenu ? this.bgBtnActive() : this.bgInset())
              .fontColor(this.showMoreMenu ? this.fgBtnActive() : this.fgInk())
              .borderRadius({ topLeft: 0, bottomLeft: 0, topRight: 15, bottomRight: 15 })
              .border({ width: { top: 0.5, right: 0.5, bottom: 0.5, left: 0 }, color: this.showMoreMenu ? this.bgBtnActive() : this.lineStrong() })
              .onClick(() => {
                this.hapticBubble('key');
                this.showMoreMenu = !this.showMoreMenu;
              })
              .hitTestBehavior(HitTestMode.Block)

            if (this.hmControlActive) {
              Text('控鸿蒙电脑 · 退出')
                .height(30)
                .padding({ left: 10, right: 12 })
                .textAlign(TextAlign.Center)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .backgroundColor('#0F766E')
                .fontColor('#FFFFFF')
                .borderRadius({ topLeft: 0, bottomLeft: 0, topRight: 15, bottomRight: 15 })
                .onClick(() => {
                  this.toggleHarmonyRemoteControl();
                })
                .hitTestBehavior(HitTestMode.Block)
            }

            if (this.ringing) {
              Text('停止查找')
                .height(30)
                .padding({ left: 10, right: 12 })
                .textAlign(TextAlign.Center)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .backgroundColor(this.signalColor())
                .fontColor('#FFFFFF')
                .borderRadius({ topLeft: 0, bottomLeft: 0, topRight: 15, bottomRight: 15 })
                .onClick(() => {
                  this.ring.stopRing();
                })
                .hitTestBehavior(HitTestMode.Block)
            }
          }
          .alignItems(HorizontalAlign.Start)
          .margin({ top: Math.max(10, px2vp(this.statusBarHeightPx) + 6), left: 0 })
          .hitTestBehavior(HitTestMode.Transparent)
          .zIndex(30)
        } else {
          Row({ space: 6 }) {
            Text(this.showMoreMenu ? '✕ 关闭' : '⋯ 更多')
              .height(30)
              .padding({ left: 12, right: 12 })
              .textAlign(TextAlign.Center)
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .backgroundColor(this.showMoreMenu ? this.bgBtnActive() : this.bgInset())
              .fontColor(this.showMoreMenu ? this.fgBtnActive() : this.fgInk())
              .borderRadius(15)
              .border({ width: 0.5, color: this.showMoreMenu ? this.bgBtnActive() : this.lineStrong() })
              .onClick(() => {
                this.hapticBubble('key');
                this.showMoreMenu = !this.showMoreMenu;
              })
              .hitTestBehavior(HitTestMode.Block)

            if (this.hmControlActive) {
              Text('控鸿蒙电脑 · 退出')
                .height(30)
                .padding({ left: 12, right: 12 })
                .textAlign(TextAlign.Center)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .backgroundColor('#0F766E')
                .fontColor('#FFFFFF')
                .borderRadius(15)
                .onClick(() => {
                  this.toggleHarmonyRemoteControl();
                })
                .hitTestBehavior(HitTestMode.Block)
            }

            if (this.ringing) {
              Text('停止查找')
                .height(30)
                .padding({ left: 12, right: 12 })
                .textAlign(TextAlign.Center)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .backgroundColor(this.signalColor())
                .fontColor('#FFFFFF')
                .borderRadius(15)
                .onClick(() => {
                  this.ring.stopRing();
                })
                .hitTestBehavior(HitTestMode.Block)
            }
          }
          .margin({ top: 10, left: 10 })
          .hitTestBehavior(HitTestMode.Transparent)
          .zIndex(30)
        }
      }
    }
    .width('100%')
    .height('100%')
    .onAreaChange((_old: Area, cur: Area) => {
      const w: number = Number(cur.width);
      const h: number = Number(cur.height);
      if (w > 0 && h > 0) {
        this.padViewportWidthVp = w;
        this.padViewportHeightVp = h;
        const nextPortrait: boolean = this.detectWindowPortrait(w, h);
        if (this.padIsPortrait !== nextPortrait) {
          this.padIsPortrait = nextPortrait;
          if (!nextPortrait && this.showKbBar) {
            this.showKbBar = false;
          }
        }
      }
    })
    .backgroundColor(this.bgSurface())
  }

  @Builder
  buildGamepadView() {
    Column({ space: 0 }) {
      // Top Shoulder Bar: Wide LT/LB | View · Title · Menu · Exit | Wide RB/RT
      Row({ space: 8 }) {
        Row({ space: 8 }) {
          Text('LT')
            .width(86).height(42).textAlign(TextAlign.Center).fontSize(13).fontWeight(FontWeight.Bold)
            .backgroundColor(this.isGpActive('LT') ? this.signalColor() : this.bgBtn())
            .fontColor(this.isGpActive('LT') ? '#FFFFFF' : this.fgInk())
            .borderRadius(10).border({ width: 1.2, color: this.isGpActive('LT') ? this.signalColor() : this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpTriggerTouch('lt', ev))
          Text('LB')
            .width(74).height(38).textAlign(TextAlign.Center).fontSize(12.5).fontWeight(FontWeight.Medium)
            .backgroundColor(this.isGpActive('LB') ? this.bgBtnActive() : this.bgBtn())
            .fontColor(this.isGpActive('LB') ? this.fgBtnActive() : this.fgInk())
            .borderRadius(9).border({ width: 1, color: this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('LB', ev))
        }

        Blank()

        Row({ space: 6 }) {
          Text('View')
            .height(30).padding({ left: 10, right: 10 }).textAlign(TextAlign.Center).fontSize(11)
            .backgroundColor(this.isGpActive('BACK') ? this.bgBtnActive() : this.bgInset())
            .fontColor(this.isGpActive('BACK') ? this.fgBtnActive() : this.fgSub())
            .borderRadius(15).border({ width: 0.5, color: this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('BACK', ev))
          Text('Xbox 360 手柄')
            .fontSize(11.5).fontWeight(FontWeight.Medium).fontColor(this.fgMuted())
            .padding({ left: 4, right: 4 })
          Text('Menu')
            .height(30).padding({ left: 10, right: 10 }).textAlign(TextAlign.Center).fontSize(11)
            .backgroundColor(this.isGpActive('START') ? this.bgBtnActive() : this.bgInset())
            .fontColor(this.isGpActive('START') ? this.fgBtnActive() : this.fgSub())
            .borderRadius(15).border({ width: 0.5, color: this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('START', ev))
          Text('退出')
            .height(30).padding({ left: 12, right: 12 }).textAlign(TextAlign.Center).fontSize(11).fontWeight(FontWeight.Medium)
            .backgroundColor(this.signalSoft()).fontColor(this.signalColor())
            .borderRadius(15).border({ width: 0.5, color: this.signalBorder() })
            .onClick(() => {
              this.hapticBubble('key');
              this.setGamepadMode(false);
            })
        }

        Blank()

        Row({ space: 8 }) {
          Text('RB')
            .width(74).height(38).textAlign(TextAlign.Center).fontSize(12.5).fontWeight(FontWeight.Medium)
            .backgroundColor(this.isGpActive('RB') ? this.bgBtnActive() : this.bgBtn())
            .fontColor(this.isGpActive('RB') ? this.fgBtnActive() : this.fgInk())
            .borderRadius(9).border({ width: 1, color: this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('RB', ev))
          Text('RT')
            .width(86).height(42).textAlign(TextAlign.Center).fontSize(13).fontWeight(FontWeight.Bold)
            .backgroundColor(this.isGpActive('RT') ? this.signalColor() : this.bgBtn())
            .fontColor(this.isGpActive('RT') ? '#FFFFFF' : this.fgInk())
            .borderRadius(10).border({ width: 1.2, color: this.isGpActive('RT') ? this.signalColor() : this.lineStrong() })
            .onTouch((ev: TouchEvent) => this.handleGpTriggerTouch('rt', ev))
        }
      }
      .width('100%')
      .padding({ left: 18, right: 18, top: 8, bottom: 8 })
      .border({ width: { bottom: 0.5 }, color: this.lineColor() })

      // Handheld-Ergonomic Deck:
      // Left: L-Stick (top-outer) + D-Pad (bottom-inner) + LS
      // Right: ABXY (top-outer) + R-Stick (bottom-inner) + RS
      Row({ space: 0 }) {
        Column({ space: 6 }) {
          Row() {
            Stack() {
              Column()
                .width(134).height(134).borderRadius(67)
                .backgroundColor(this.bgInset())
                .border({ width: 1.5, color: this.lineStrong() })
              Row().width(96).height(1).backgroundColor(this.lineStrong())
              Column().width(1).height(96).backgroundColor(this.lineStrong())
              Column()
                .width(72).height(72).borderRadius(36)
                .border({ width: 0.8, color: this.lineColor() })
              Column() {
                Text('L').fontSize(14).fontWeight(FontWeight.Bold).fontColor(this.fgBtnActive())
              }
              .width(56).height(56).borderRadius(28)
              .justifyContent(FlexAlign.Center)
              .backgroundColor(this.bgBtnActive())
              .translate({ x: this.gpLeftKnobX, y: this.gpLeftKnobY })
            }
            .width(134).height(134)
            .onTouch((ev: TouchEvent) => this.handleGpStickTouch('left', 67, ev))

            Blank()
          }
          .width('100%')
          .padding({ left: 12 })

          Row({ space: 12 }) {
            Blank()
            Text('LS')
              .width(38).height(34).textAlign(TextAlign.Center).fontSize(11).fontWeight(FontWeight.Medium)
              .backgroundColor(this.isGpActive('LS') ? this.bgBtnActive() : this.bgInset())
              .fontColor(this.isGpActive('LS') ? this.fgBtnActive() : this.fgSub())
              .borderRadius(17).border({ width: 0.8, color: this.lineStrong() })
              .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('LS', ev))

            Column({ space: 3 }) {
              Text('▲')
                .width(42).height(36).textAlign(TextAlign.Center).fontSize(12)
                .backgroundColor(this.isGpActive('UP') ? this.bgBtnActive() : this.bgBtn())
                .fontColor(this.isGpActive('UP') ? this.fgBtnActive() : this.fgInk())
                .borderRadius(8).border({ width: 1, color: this.lineStrong() })
                .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('UP', ev))
              Row({ space: 3 }) {
                Text('◀')
                  .width(42).height(36).textAlign(TextAlign.Center).fontSize(12)
                  .backgroundColor(this.isGpActive('LEFT') ? this.bgBtnActive() : this.bgBtn())
                  .fontColor(this.isGpActive('LEFT') ? this.fgBtnActive() : this.fgInk())
                  .borderRadius(8).border({ width: 1, color: this.lineStrong() })
                  .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('LEFT', ev))
                Column().width(28).height(36)
                Text('▶')
                  .width(42).height(36).textAlign(TextAlign.Center).fontSize(12)
                  .backgroundColor(this.isGpActive('RIGHT') ? this.bgBtnActive() : this.bgBtn())
                  .fontColor(this.isGpActive('RIGHT') ? this.fgBtnActive() : this.fgInk())
                  .borderRadius(8).border({ width: 1, color: this.lineStrong() })
                  .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('RIGHT', ev))
              }
              Text('▼')
                .width(42).height(36).textAlign(TextAlign.Center).fontSize(12)
                .backgroundColor(this.isGpActive('DOWN') ? this.bgBtnActive() : this.bgBtn())
                .fontColor(this.isGpActive('DOWN') ? this.fgBtnActive() : this.fgInk())
                .borderRadius(8).border({ width: 1, color: this.lineStrong() })
                .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('DOWN', ev))
            }
            .alignItems(HorizontalAlign.Center)
          }
          .width('100%')
          .padding({ right: 16 })
          .alignItems(VerticalAlign.Bottom)
        }
        .layoutWeight(1)
        .height('100%')
        .justifyContent(FlexAlign.SpaceEvenly)

        Column() {
          Row().width(1).height(110).backgroundColor(this.lineColor())
        }
        .justifyContent(FlexAlign.Center)
        .height('100%')

        Column({ space: 6 }) {
          Row() {
            Blank()
            Column({ space: 4 }) {
              Text('Y')
                .width(48).height(48).textAlign(TextAlign.Center).fontSize(16).fontWeight(FontWeight.Bold)
                .backgroundColor(this.isGpActive('Y') ? '#D99B00' : this.bgBtn())
                .fontColor(this.isGpActive('Y') ? '#FFFFFF' : '#C88B00')
                .borderRadius(24).border({ width: 1.6, color: this.isGpActive('Y') ? '#D99B00' : this.lineStrong() })
                .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('Y', ev))
              Row({ space: 30 }) {
                Text('X')
                  .width(48).height(48).textAlign(TextAlign.Center).fontSize(16).fontWeight(FontWeight.Bold)
                  .backgroundColor(this.isGpActive('X') ? '#2563EB' : this.bgBtn())
                  .fontColor(this.isGpActive('X') ? '#FFFFFF' : '#2563EB')
                  .borderRadius(24).border({ width: 1.6, color: this.isGpActive('X') ? '#2563EB' : this.lineStrong() })
                  .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('X', ev))
                Text('B')
                  .width(48).height(48).textAlign(TextAlign.Center).fontSize(16).fontWeight(FontWeight.Bold)
                  .backgroundColor(this.isGpActive('B') ? this.signalColor() : this.bgBtn())
                  .fontColor(this.isGpActive('B') ? '#FFFFFF' : this.signalColor())
                  .borderRadius(24).border({ width: 1.6, color: this.isGpActive('B') ? this.signalColor() : this.lineStrong() })
                  .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('B', ev))
              }
              Text('A')
                .width(48).height(48).textAlign(TextAlign.Center).fontSize(16).fontWeight(FontWeight.Bold)
                .backgroundColor(this.isGpActive('A') ? this.okColor() : this.bgBtn())
                .fontColor(this.isGpActive('A') ? '#FFFFFF' : this.okColor())
                .borderRadius(24).border({ width: 1.6, color: this.isGpActive('A') ? this.okColor() : this.lineStrong() })
                .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('A', ev))
            }
            .alignItems(HorizontalAlign.Center)
          }
          .width('100%')
          .padding({ right: 16 })

          Row({ space: 12 }) {
            Stack() {
              Column()
                .width(120).height(120).borderRadius(60)
                .backgroundColor(this.bgInset())
                .border({ width: 1.5, color: this.lineStrong() })
              Row().width(86).height(1).backgroundColor(this.lineStrong())
              Column().width(1).height(86).backgroundColor(this.lineStrong())
              Column()
                .width(64).height(64).borderRadius(32)
                .border({ width: 0.8, color: this.lineColor() })
              Column() {
                Text('R').fontSize(14).fontWeight(FontWeight.Bold).fontColor(this.fgBtnActive())
              }
              .width(50).height(50).borderRadius(25)
              .justifyContent(FlexAlign.Center)
              .backgroundColor(this.bgBtnActive())
              .translate({ x: this.gpRightKnobX, y: this.gpRightKnobY })
            }
            .width(120).height(120)
            .onTouch((ev: TouchEvent) => this.handleGpStickTouch('right', 60, ev))

            Text('RS')
              .width(38).height(34).textAlign(TextAlign.Center).fontSize(11).fontWeight(FontWeight.Medium)
              .backgroundColor(this.isGpActive('RS') ? this.bgBtnActive() : this.bgInset())
              .fontColor(this.isGpActive('RS') ? this.fgBtnActive() : this.fgSub())
              .borderRadius(17).border({ width: 0.8, color: this.lineStrong() })
              .onTouch((ev: TouchEvent) => this.handleGpBtnTouch('RS', ev))

            Blank()
          }
          .width('100%')
          .padding({ left: 16 })
          .alignItems(VerticalAlign.Bottom)
        }
        .layoutWeight(1)
        .height('100%')
        .justifyContent(FlexAlign.SpaceEvenly)
      }
      .layoutWeight(1)
      .width('100%')
      .padding({ left: 10, right: 10, top: 4, bottom: 6 })
    }
    .width('100%')
    .height('100%')
    .backgroundColor(this.bgSurface())
  }

  @Builder
  buildSettingsOverlay() {
    Column() {
      // Settings Header
      Row({ space: 10 }) {
        Text('设置')
          .fontSize(22)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.fgInk())
        Blank()
        Button({ type: ButtonType.Normal }) {
          Image(this.darkMode ? $r('app.media.ic_close_dark') : $r('app.media.ic_close'))
            .width(16)
            .height(16)
        }
        .width(34)
        .height(34)
        .backgroundColor(this.bgInset())
        .borderRadius(17)
        .border({ width: 0.8, color: this.lineColor(), radius: 17 })
        .onClick(() => {
          this.showSettings = false;
        })
      }
      .width('100%')
      .padding({
        left: 20,
        right: 20,
        top: this.statusBarHeightPx > 0 ? px2vp(this.statusBarHeightPx) + 12 : 44,
        bottom: 14
      })
      .border({ width: { bottom: 0.5 }, color: this.lineColor() })

      Scroll() {
        Column({ space: 20 }) {
          // Section 0: Gradient Background & Liquid Glass (Synced across PC/Tablet/Phone)
          Column({ space: 10 }) {
            Text('主题强调色与玻璃质感（三端同步）')
              .fontSize(15)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgInk())
              .width('100%')
            Text('黑白灰为主基调，所选颜色主要应用于按钮、选中态、开关与徽章，并在背景边缘点缀微光；保存后三端同步生效。')
              .fontSize(12)
              .fontColor(this.fgMuted())
              .width('100%')

            // Row 1 presets
            Row({ space: 8 }) {
              Button('极光蓝紫')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#1e3a8a', 0], ['#6d28d9', 0.55], ['#0f172a', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'aurora' ? 2 : 0.8, color: this.bgPreset === 'aurora' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('aurora', '#1e3a8a', '#6d28d9', '#0f172a', 135); })
              Button('深海极青')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#0c4a6e', 0], ['#0d9488', 0.55], ['#082f49', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'ocean' ? 2 : 0.8, color: this.bgPreset === 'ocean' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('ocean', '#0c4a6e', '#0d9488', '#082f49', 135); })
              Button('落日绯红')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#9d174d', 0], ['#ea580c', 0.55], ['#1e1b4b', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'sunset' ? 2 : 0.8, color: this.bgPreset === 'sunset' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('sunset', '#9d174d', '#ea580c', '#1e1b4b', 135); })
            }.width('100%')

            // Row 2 presets
            Row({ space: 8 }) {
              Button('翡翠极光')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#065f46', 0], ['#0284c7', 0.55], ['#042f2e', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'emerald' ? 2 : 0.8, color: this.bgPreset === 'emerald' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('emerald', '#065f46', '#0284c7', '#042f2e', 135); })
              Button('星云紫韵')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#581c87', 0], ['#db2777', 0.55], ['#172554', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'violet' ? 2 : 0.8, color: this.bgPreset === 'violet' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('violet', '#581c87', '#db2777', '#172554', 135); })
              Button('曜石流光')
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor('#FFFFFF')
                .linearGradient({ angle: 135, colors: [['#1e293b', 0], ['#2563eb', 0.55], ['#090d16', 1]] })
                .borderRadius(10)
                .border({ width: this.bgPreset === 'midnight' ? 2 : 0.8, color: this.bgPreset === 'midnight' ? '#FFFFFF' : '#66FFFFFF' })
                .onClick(() => { this.applyBgPreset('midnight', '#1e293b', '#2563eb', '#090d16', 135); })
            }.width('100%')

            // Custom Hex Inputs
            Row({ space: 6 }) {
              TextInput({ text: this.bgColor1, placeholder: '#1e3a8a' })
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor(this.fgInk())
                .backgroundColor(this.bgInput())
                .borderRadius(8)
                .onChange((val: string) => {
                  this.bgEditingDirty = true;
                  this.bgColor1 = val.trim();
                  if (this.isValidHex(this.bgColor1)) {
                    this.bgPreset = 'custom';
                  }
                })
              TextInput({ text: this.bgColor2, placeholder: '#6d28d9' })
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor(this.fgInk())
                .backgroundColor(this.bgInput())
                .borderRadius(8)
                .onChange((val: string) => {
                  this.bgEditingDirty = true;
                  this.bgColor2 = val.trim();
                  if (this.isValidHex(this.bgColor2)) {
                    this.bgPreset = 'custom';
                  }
                })
              TextInput({ text: this.bgColor3, placeholder: '#0f172a' })
                .layoutWeight(1)
                .height(36)
                .fontSize(12)
                .fontColor(this.fgInk())
                .backgroundColor(this.bgInput())
                .borderRadius(8)
                .onChange((val: string) => {
                  this.bgEditingDirty = true;
                  this.bgColor3 = val.trim();
                  if (this.isValidHex(this.bgColor3)) {
                    this.bgPreset = 'custom';
                  }
                })
            }.width('100%')

            // Angle Slider (supports 0..360° including 0°)
            Row({ space: 8 }) {
              Text(`角度 ${this.bgAngle}°`)
                .fontSize(12)
                .fontColor(this.fgSub())
                .width(68)
              Slider({ value: this.bgAngle, min: 0, max: 360, step: 5 })
                .layoutWeight(1)
                .selectedColor(this.bgBtnActive())
                .onChange((val: number) => {
                  this.bgEditingDirty = true;
                  const normAng: number = isNaN(val) ? 135 : ((Math.round(val) % 360) + 360) % 360;
                  this.bgAngle = normAng;
                  this.bgPreset = 'custom';
                })
            }.width('100%').alignItems(VerticalAlign.Center)

            Button(this.bgSaveBusy ? '同步中...' : '保存并同步三端')
              .width('100%')
              .height(38)
              .fontSize(13)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgBtnActive())
              .backgroundColor(this.bgBtnActive())
              .borderRadius(10)
              .enabled(!this.bgSaveBusy)
              .onClick(() => {
                this.saveBgThemeToPc();
              })
          }
          .width('100%')
          .padding(14)
          .backgroundColor(this.bgInset())
          .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
            colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
          })
          .borderRadius(14)
          .border({ width: 0.8, color: this.lineColor(), radius: 14 })
          .clip(true)

          // Section 1: Trusted Devices (One-time auth per device)
          Column({ space: 10 }) {
            Row({ space: 8 }) {
              Image(this.darkMode ? $r('app.media.ic_laptop_dark') : $r('app.media.ic_laptop'))
                .width(16)
                .height(16)
              Text(`已连接与已信任设备 (${this.pairedPeers.length})`)
                .fontSize(15)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgInk())
            }.width('100%')

            Text('每台设备仅需输入一次 6 位配对码完成认证，之后在同一局域网下将自动免密重连。点击任意设备可查看详情或撤销信任。')
              .fontSize(12)
              .fontColor(this.fgMuted())
              .lineHeight(18)
              .width('100%')

            if (this.pairedPeers.length === 0) {
              Column({ space: 4 }) {
                Text('暂无已认证设备')
                  .fontSize(13.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgSub())
                Text('在主页输入电脑端显示的 6 位配对码连接后，设备会自动保存在这里')
                  .fontSize(12)
                  .fontColor(this.fgMuted())
              }
              .width('100%')
              .padding(16)
              .backgroundColor(this.bgInset())
              .borderRadius(10)
              .border({ width: 0.5, color: this.lineColor() })
              .alignItems(HorizontalAlign.Start)
            } else {
              Column({ space: 8 }) {
                ForEach(this.pairedPeers, (peer: PairedPeer) => {
                  Column({ space: 8 }) {
                    Row({ space: 10 }) {
                      Row()
                        .width(8)
                        .height(8)
                        .borderRadius(4)
                        .backgroundColor(this.isPeerOnline(peer.id) ? this.okColor() : this.fgMuted())
                      Column({ space: 2 }) {
                        Text(peer.name || 'Windows PC')
                          .fontSize(14)
                          .fontWeight(FontWeight.Medium)
                          .fontColor(this.fgInk())
                        Text(`${this.isPeerOnline(peer.id) ? '在线' : '离线'} · 首次认证：${this.formatPairedTime(peer.pairedAt)}`)
                          .fontSize(11.5)
                          .fontColor(this.isPeerOnline(peer.id) ? this.okColor() : this.fgMuted())
                      }
                      .alignItems(HorizontalAlign.Start)
                      .layoutWeight(1)

                      Text(this.selectedPeerId === peer.id ? '收起' : '详情')
                        .fontSize(12)
                        .fontColor(this.fgSub())
                    }
                    .width('100%')
                    .onClick(() => {
                      this.selectedPeerId = this.selectedPeerId === peer.id ? '' : peer.id;
                    })

                    if (this.selectedPeerId === peer.id) {
                      Column({ space: 8 }) {
                        Row() {
                          Text('认证状态').fontSize(12).fontColor(this.fgMuted())
                          Blank()
                          Text('已一次认证 · 支持自动重连').fontSize(12).fontColor(this.okColor())
                        }.width('100%')
                        Row() {
                          Text('设备标识').fontSize(12).fontColor(this.fgMuted())
                          Blank()
                          Text(peer.id).fontSize(12).fontColor(this.fgSub())
                        }.width('100%')
                        Button('移除该设备信任')
                          .width('100%')
                          .height(34)
                          .fontSize(12.5)
                          .fontWeight(FontWeight.Medium)
                          .backgroundColor(this.signalSoft())
                          .fontColor(this.signalColor())
                          .borderRadius(8)
                          .border({ width: 0.5, color: this.signalBorder() })
                          .onClick(() => {
                            this.pairing.revokePeer(peer.id);
                            if (this.pairing.getPeers().length === 0) {
                              this.pcOutboundToken = '';
                              try {
                                if (this.themePrefs) {
                                  this.themePrefs.putSync('pcOutboundToken', '');
                                  this.themePrefs.flush();
                                }
                              } catch (_pe) {
                              }
                            }
                            this.selectedPeerId = '';
                            this.refreshPeers();
                            this.statusMsg = `已移除设备信任：${peer.name}`;
                          })
                      }
                      .width('100%')
                      .padding({ top: 8 })
                      .border({ width: { top: 0.5 }, color: this.lineColor() })
                    }
                  }
                  .width('100%')
                  .padding(14)
                  .backgroundColor(this.bgInset())
                  .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
                    colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
                  })
                  .borderRadius(12)
                  .border({ width: 0.8, color: this.lineColor(), radius: 12 })
                  .clip(true)
                }, (peer: PairedPeer) => peer.id)
              }.width('100%')
            }
          }.width('100%')

          // Section 2: Privacy Statement
          Column({ space: 10 }) {
            Row({ space: 8 }) {
              Image(this.darkMode ? $r('app.media.ic_shield_dark') : $r('app.media.ic_shield'))
                .width(16)
                .height(16)
              Text('隐私声明')
                .fontSize(15)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgInk())
            }.width('100%')

            Column({ space: 10 }) {
              Column({ space: 3 }) {
                Text('1. 纯局域网直连，零云端中转')
                  .fontSize(13).fontWeight(FontWeight.Medium).fontColor(this.fgInk())
                Text('My Computer 所有文件传输、剪贴板同步、触控板与游戏手柄指令均仅在当前 Wi-Fi 或热点局域网内点对点传输，不经过任何第三方或云端服务器，无需注册登录账号。')
                  .fontSize(12).fontColor(this.fgSub()).lineHeight(18)
              }.alignItems(HorizontalAlign.Start).width('100%')

              Column({ space: 3 }) {
                Text('2. 本地单向哈希认证')
                  .fontSize(13).fontWeight(FontWeight.Medium).fontColor(this.fgInk())
                Text('每台已信任设备的会话凭证仅以 SHA-256 哈希形式保存在本机应用沙盒内，您可随时在上方设备列表中单独撤销任意设备的连接权限。')
                  .fontSize(12).fontColor(this.fgSub()).lineHeight(18)
              }.alignItems(HorizontalAlign.Start).width('100%')

              Column({ space: 3 }) {
                Text('3. 权限最小化与零数据采集')
                  .fontSize(13).fontWeight(FontWeight.Medium).fontColor(this.fgInk())
                Text('本应用不采集、不上传任何设备识别码、位置信息或行为日志。剪贴板仅在您主动点击系统安全粘贴按钮时读取；文件与相册仅访问您主动选择或分享的内容。')
                  .fontSize(12).fontColor(this.fgSub()).lineHeight(18)
              }.alignItems(HorizontalAlign.Start).width('100%')
            }
            .width('100%')
            .padding(14)
            .backgroundColor(this.bgInset())
            .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
              colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
            })
            .borderRadius(12)
            .border({ width: 0.8, color: this.lineColor(), radius: 12 })
            .clip(true)
          }.width('100%')
        }
        .padding({
          left: 20,
          right: 20,
          top: 18,
          bottom: this.navBarHeightPx > 0 ? px2vp(this.navBarHeightPx) + 28 : 36
        })
      }
      .layoutWeight(1)
    }
    .width('100%')
    .height('100%')
    .backgroundColor(this.bgSurface())
    .linearGradient({
      angle: this.bgAngle,
      colors: this.darkMode
        ? [[this.accentTintHex('26'), 0.0], ['#0C0E13', 0.36], ['#101319', 0.72], ['#090B0E', 1.0]]
        : [[this.accentTintHex('14'), 0.0], ['#F5F7FA', 0.34], ['#EEF1F6', 0.72], ['#E8ECF2', 1.0]]
    })
  }

  @Builder
  buildAddPcOverlay() {
    Column() {
      Row() {
        Text('设备连接与切换')
          .fontSize(20)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.fgInk())
        Blank()
        Button({ type: ButtonType.Normal }) {
          Image(this.darkMode ? $r('app.media.ic_close_dark') : $r('app.media.ic_close'))
            .width(15)
            .height(15)
        }
        .width(34)
        .height(34)
        .backgroundColor(this.bgInset())
        .borderRadius(17)
        .border({ width: 0.8, color: this.lineColor(), radius: 17 })
        .onClick(() => {
          this.showAddPcModal = false;
        })
      }
      .width('100%')
      .padding({
        left: 20,
        right: 20,
        top: this.statusBarHeightPx > 0 ? px2vp(this.statusBarHeightPx) + 12 : 44,
        bottom: 14
      })

      Scroll() {
        Column({ space: 14 }) {
          // Local 6-digit Pairing PIN (for PC / Tablet -> Phone pairing)
          Column({ space: 8 }) {
            Row() {
              Text('本机 6 位配对码')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
              Blank()
              Text('供电脑/平板配对本机使用')
                .fontSize(11)
                .fontColor(this.fgMuted())
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Row({ space: 10 }) {
              Text(this.pinCode)
                .id('phoneLocalPinCode')
                .fontSize(22)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .letterSpacing(4)
              Blank()
              Button({ type: ButtonType.Normal }) {
                Text('刷新')
                  .fontSize(12)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgInk())
              }
              .id('phoneRefreshPinBtn')
              .height(30)
              .padding({ left: 12, right: 12 })
              .backgroundColor(this.bgBtn())
              .borderRadius(8)
              .border({ width: 0.8, color: this.lineStrong(), radius: 8 })
              .onClick(() => {
                this.pinCode = this.pairing.rotatePin();
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)
          }
          .width('100%')
          .padding({ left: 14, right: 14, top: 12, bottom: 12 })
          .backgroundColor(this.bgInset())
          .borderRadius(14)
          .border({ width: 0.8, color: this.lineColor(), radius: 14 })

          // Connected & Paired Devices inside Add/Manage Device Modal
          Column({ space: 8 }) {
            Text(`已配对设备 (${this.pairedPeers.length})`)
              .fontSize(13.5)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.fgInk())
              .width('100%')

            if (this.pairedPeers.length === 0) {
              Text('暂未连接设备，请在下方输入电脑端 6 位配对码添加')
                .fontSize(12.5)
                .fontColor(this.fgMuted())
                .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                .backgroundColor(this.bgInset())
                .borderRadius(10)
                .border({ width: 0.5, color: this.lineColor(), radius: 10 })
                .width('100%')
            } else {
              ForEach(this.pairedPeers, (peer: PairedPeer) => {
                Row({ space: 10 }) {
                  Row()
                    .width(9)
                    .height(9)
                    .borderRadius(4.5)
                    .backgroundColor(this.isPeerOnline(peer.id)
                      ? this.okColor() : (this.isPeerActive(peer) ? this.signalColor() : this.fgMuted()))

                  Column({ space: 2 }) {
                    Text(peer.name)
                      .fontSize(14)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.fgInk())
                      .maxLines(1)
                      .textOverflow({ overflow: TextOverflow.Ellipsis })
                    Text(this.isPeerActive(peer)
                      ? (this.isPeerOnline(peer.id)
                        ? `${this.getPeerHostLabel(peer).length > 0 ? this.getPeerHostLabel(peer) + ' · ' : ''}控制通道在线 · 当前控制中`
                        : `${this.getPeerHostLabel(peer).length > 0 ? this.getPeerHostLabel(peer) + ' · ' : ''}当前目标（等待连接）`)
                      : (this.isPeerOnline(peer.id)
                        ? '已在线 · 点击切换控制'
                        : '已配对 · 点击设为当前'))
                      .fontSize(11.5)
                      .fontColor(this.isPeerActive(peer)
                        ? (this.isPeerOnline(peer.id) ? this.okColor() : this.signalColor())
                        : (this.isPeerOnline(peer.id) ? this.okColor() : this.fgMuted()))
                  }
                  .layoutWeight(1)
                  .alignItems(HorizontalAlign.Start)

                  if (!this.isPeerActive(peer)) {
                    Text('切换')
                      .fontSize(12)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.fgBtnActive())
                      .padding({ left: 10, right: 10, top: 5, bottom: 5 })
                      .backgroundColor(this.bgBtnActive())
                      .borderRadius(8)
                      .onClick(() => {
                        this.hapticBubble('click');
                        this.activePeerId = peer.id;
                        this.connectedPcName = peer.name;
                        if (peer.host && peer.host.length > 0) {
                          this.pcHostInput = peer.host;
                        }
                        this.server.setActiveCtrlPeer(peer.id);
                        this.pcConnected = this.server.isControlConnected();
                        this.connectedPeerIds = this.server.getConnectedPeerIds();
                        if (this.themePrefs) {
                          try {
                            this.themePrefs.putSync('lastPeerId', peer.id);
                            this.themePrefs.putSync('lastPcName', peer.name);
                            if (peer.host && peer.host.length > 0) {
                              this.themePrefs.putSync('lastPcHost', peer.host);
                            }
                            this.themePrefs.flush();
                          } catch (_e) {}
                        }
                        this.showAddPcModal = false;
                        this.statusMsg = this.pcConnected
                          ? `已切换控制目标：${peer.name}`
                          : `已切换到 ${peer.name}（等待该设备连接）`;
                      })
                  }
                }
                .width('100%')
                .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                .backgroundColor(this.bgInset())
                .borderRadius(12)
                .border({
                  width: 1,
                  color: this.isPeerActive(peer)
                    ? (this.isPeerOnline(peer.id) ? this.okBorder() : this.signalBorder())
                    : this.lineColor(),
                  radius: 12
                })
              }, (peer: PairedPeer) => `${peer.id}_${this.activePeerId}_${this.connectedPeerIds.join(',')}`)
            }
          }
          .width('100%')

          Divider().color(this.lineColor()).strokeWidth(0.5)

          Column({ space: 8 }) {
            Row() {
              Text('附近发现的电脑')
                .fontSize(13.5)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .layoutWeight(1)
              Button({ type: ButtonType.Normal }) {
                Text('刷新扫描')
                  .fontSize(11.5)
                  .fontColor(this.fgSub())
              }
              .height(28)
              .padding({ left: 10, right: 10 })
              .backgroundColor(this.bgBtn())
              .borderRadius(8)
              .border({ width: 0.8, color: this.lineStrong(), radius: 8 })
              .onClick(() => {
                this.discovery.probePcs();
                this.statusMsg = '正在扫描同一 Wi-Fi 下的电脑...';
              })
            }
            .width('100%')

            if (this.discoveredPcs.length === 0) {
              Text('暂未发现附近电脑 · 确认与电脑同 Wi-Fi，并在电脑端首页点「一键放行防火墙」')
                .fontSize(12)
                .fontColor(this.fgMuted())
                .lineHeight(18)
                .width('100%')
                .padding({ left: 10, right: 10, top: 8, bottom: 8 })
                .backgroundColor(this.bgInset())
                .borderRadius(8)
                .border({ width: 0.5, color: this.lineColor() })
            } else {
              Flex({ wrap: FlexWrap.Wrap }) {
                ForEach(this.discoveredPcs, (pc: DiscoveredPc) => {
                  Column({ space: 2 }) {
                    Text(pc.pcName)
                      .fontSize(13)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.fgInk())
                    Text(`${pc.host}:${pc.port}`)
                      .fontSize(11)
                      .fontColor(this.fgMuted())
                  }
                  .alignItems(HorizontalAlign.Start)
                  .margin({ right: 8, bottom: 8 })
                  .padding({ left: 12, right: 12, top: 8, bottom: 8 })
                  .backgroundColor(this.bgInset())
                  .borderRadius(10)
                  .border({
                    width: 1,
                    color: this.pcHostInput.trim() === pc.host ? this.okBorder() : this.lineStrong()
                  })
                  .onClick(() => {
                    this.pcHostInput = pc.host;
                    this.statusMsg = `已填入 ${pc.pcName}，请输入 6 位配对码`;
                    this.hapticBubble('key');
                  })
                }, (pc: DiscoveredPc) => `${pc.host}:${pc.port}`)
              }
              .width('100%')
            }
          }
          .width('100%')

          Row({ space: 10 }) {
            Text('一步连接电脑')
              .fontSize(13.5)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.fgInk())
              .layoutWeight(1)
            if (!this.isHarmonyPc()) {
              Button({ type: ButtonType.Normal }) {
                Text('扫码配对电脑')
                  .fontSize(12.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgBtnActive())
              }
              .height(32)
              .padding({ left: 14, right: 14 })
              .backgroundColor(this.bgBtnActive())
              .borderRadius(9)
              .enabled(!this.pcPairBusy)
              .onClick(() => {
                this.hapticBubble('click');
                this.scanPcQrCode();
              })
            }
          }
          .width('100%')

          Row({ space: 6 }) {
            Text('Wi-Fi 局域网连接')
              .fontSize(11.5)
              .fontWeight(FontWeight.Bold)
              .fontColor('#0F766E')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor(this.darkMode ? '#123332' : '#E6F7F5')
              .borderRadius(6)
            Text('全功能：键鼠 · 剪贴板 · 文件互传 · 投屏反控')
              .fontSize(11.5)
              .fontColor(this.fgSub())
              .layoutWeight(1)
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)

          if (this.discoveredPcs.length > 0 && this.pcHostInput.trim().length > 0) {
            Text(`✓ 已自动定位电脑（${this.pcHostInput}），免填 IP，直接输入下方 6 位配对码即可`)
              .fontSize(12.5)
              .fontColor(this.okColor())
              .lineHeight(19)
              .width('100%')
          } else {
            Text('同一 Wi-Fi 下会自动搜到电脑；如果首次使用，请先在电脑端首页点一下「允许设备连接」。')
              .fontSize(12.5)
              .fontColor(this.fgSub())
              .lineHeight(19)
              .width('100%')
          }

          Column({ space: 6 }) {
            Text('电脑端 6 位配对码')
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgSub())
              .width('100%')
            TextInput({ text: this.pcPinInput, placeholder: '输入 6 位数字配对码' })
              .type(InputType.Number)
              .maxLength(6)
              .height(48)
              .fontSize(20)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.fgInk())
              .placeholderColor(this.fgMuted())
              .backgroundColor(this.bgInset())
              .borderRadius(10)
              .border({ width: 0.5, color: this.lineStrong() })
              .padding({ left: 14, right: 14 })
              .onChange((v: string) => {
                this.pcPinInput = v;
              })
              .onSubmit(() => {
                this.pairWithPcByPin();
              })
          }

          Text(this.showManualIpInput ? '收起手动地址 ▲' : '没自动搜到？手动输入电脑地址 ▾')
            .fontSize(12)
            .fontColor(this.fgMuted())
            .width('100%')
            .onClick(() => {
              this.showManualIpInput = !this.showManualIpInput;
            })

          if (this.showManualIpInput) {
            Column({ space: 6 }) {
              Text('电脑局域网地址')
                .fontSize(12.5)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgSub())
                .width('100%')
              TextInput({ text: this.pcHostInput, placeholder: '电脑 IP（如 192.168.1.100）' })
                .height(44)
                .fontSize(14.5)
                .fontColor(this.fgInk())
                .placeholderColor(this.fgMuted())
                .backgroundColor(this.bgInset())
                .borderRadius(10)
                .border({ width: 0.5, color: this.lineStrong() })
                .padding({ left: 12, right: 12 })
                .onChange((v: string) => {
                  this.pcHostInput = v;
                })
            }
          }

          Button({ type: ButtonType.Normal }) {
            Text(this.pcPairBusy ? '正在配对连接...' : '确认配对并连接')
              .fontSize(15)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgBtnActive())
          }
          .width('100%')
          .height(46)
          .backgroundColor(this.bgBtnActive())
          .borderRadius(10)
          .enabled(!this.pcPairBusy)
          .onClick(() => {
            this.pairWithPcByPin();
          })

          if (this.statusMsg.length > 0) {
            Text(this.statusMsg)
              .fontSize(12.5)
              .fontColor(this.signalColor())
              .width('100%')
          }

          Column({ space: 8 }) {
            Row({ space: 6 }) {
              Text('鸿蒙直连')
                .fontSize(11)
                .fontWeight(FontWeight.Bold)
                .fontColor('#0F766E')
                .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                .backgroundColor(this.darkMode ? '#113030' : '#CCFBF1')
                .borderRadius(6)
              Text('鸿蒙电脑 / 鸿蒙平板直连')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .layoutWeight(1)
              if (this.hmPeerToken.length > 0) {
                Button({ type: ButtonType.Normal }) {
                  Text('断开')
                    .fontSize(11.5)
                    .fontColor(this.signalColor())
                }
                .height(26)
                .padding({ left: 10, right: 10 })
                .backgroundColor(this.bgInset())
                .borderRadius(8)
                .onClick(() => {
                  this.disconnectHarmonyPeer();
                })
              }
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text(this.hmPeerToken.length > 0
              ? `✓ 已直连：${this.hmPeerName} (${this.hmPeerHost}) · 免 Windows 互传剪贴板与文件`
              : '免 Windows 电脑：输入另一台鸿蒙设备（鸿蒙电脑/平板/手机）的局域网 IP 和 6 位配对码即可互传剪贴板与文件。')
              .fontSize(11.5)
              .fontColor(this.hmPeerToken.length > 0 ? this.okColor() : this.fgSub())
              .lineHeight(17)
              .width('100%')

            Row({ space: 8 }) {
              TextInput({ text: this.hmPeerHost, placeholder: '对方局域网 IP' })
                .layoutWeight(1.35)
                .height(38)
                .fontSize(13)
                .fontColor(this.fgInk())
                .placeholderColor(this.fgMuted())
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .onChange((v: string) => {
                  this.hmPeerHost = v;
                })
              TextInput({ text: this.hmPeerPin, placeholder: '6 位码' })
                .layoutWeight(1)
                .height(38)
                .fontSize(13)
                .fontColor(this.fgInk())
                .placeholderColor(this.fgMuted())
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .maxLength(6)
                .onChange((v: string) => {
                  this.hmPeerPin = v;
                })
            }
            .width('100%')

            Button({ type: ButtonType.Normal }) {
              Text(this.hmPeerBusy ? '处理中...' : (this.hmPeerToken.length > 0 ? '重新配对鸿蒙设备' : '配对并直连鸿蒙设备'))
                .fontSize(13.5)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.fgBtnActive())
            }
            .width('100%')
            .height(38)
            .backgroundColor(this.bgBtnActive())
            .borderRadius(10)
            .enabled(!this.hmPeerBusy)
            .onClick(() => {
              this.pairHarmonyPeer();
            })

            if (this.hmPeerToken.length > 0) {
              Row({ space: 8 }) {
                Button({ type: ButtonType.Normal }) {
                  Text('↓ 拉取剪贴板')
                    .fontSize(12)
                    .fontColor(this.fgInk())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .border({ width: 1, color: this.lineColor(), radius: 9 })
                .enabled(!this.hmPeerBusy)
                .onClick(() => {
                  this.pullHarmonyPeerClipboard();
                })

                Button({ type: ButtonType.Normal }) {
                  Text('↑ 发剪贴板')
                    .fontSize(12)
                    .fontColor(this.fgInk())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .border({ width: 1, color: this.lineColor(), radius: 9 })
                .enabled(!this.hmPeerBusy)
                .onClick(() => {
                  this.pushHarmonyPeerClipboard();
                })
              }
              .width('100%')

              Row({ space: 8 }) {
                Button({ type: ButtonType.Normal }) {
                  Text('刷新对方文件')
                    .fontSize(12)
                    .fontColor(this.fgInk())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .border({ width: 1, color: this.lineColor(), radius: 9 })
                .enabled(!this.hmPeerBusy)
                .onClick(() => {
                  this.refreshHarmonyPeerFiles();
                })

                Button({ type: ButtonType.Normal }) {
                  Text('发文件给对方')
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgBtnActive())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.bgBtnActive())
                .borderRadius(9)
                .enabled(!this.hmPeerBusy)
                .onClick(() => {
                  this.sendFileToHarmonyPeer();
                })
              }
              .width('100%')

              Row({ space: 8 }) {
                Button({ type: ButtonType.Normal }) {
                  Text('响铃查找对方')
                    .fontSize(12)
                    .fontColor(this.fgInk())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .border({ width: 1, color: this.lineColor(), radius: 9 })
                .enabled(!this.hmPeerBusy)
                .onClick(() => {
                  this.ringHarmonyPeer('start');
                })

                Button({ type: ButtonType.Normal }) {
                  Text(this.hmControlActive ? '✓ 正控鸿蒙电脑' : '键鼠控鸿蒙电脑')
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.hmControlActive ? '#FFFFFF' : this.fgInk())
                }
                .layoutWeight(1)
                .height(34)
                .backgroundColor(this.hmControlActive ? '#0F766E' : this.bgInset())
                .borderRadius(9)
                .border({ width: 1, color: this.hmControlActive ? '#0F766E' : this.lineColor(), radius: 9 })
                .onClick(() => {
                  this.toggleHarmonyRemoteControl();
                })
              }
              .width('100%')

              if (this.hmPeerFiles.length > 0) {
                Column({ space: 6 }) {
                  ForEach(this.hmPeerFiles.slice(0, 8), (f: SharedFileItem) => {
                    Row({ space: 8 }) {
                      Text(f.name)
                        .fontSize(12)
                        .fontColor(this.fgInk())
                        .maxLines(1)
                        .textOverflow({ overflow: TextOverflow.Ellipsis })
                        .layoutWeight(1)
                      Button({ type: ButtonType.Normal }) {
                        Text('下载')
                          .fontSize(11.5)
                          .fontColor(this.fgInk())
                      }
                      .height(26)
                      .padding({ left: 10, right: 10 })
                      .backgroundColor(this.bgSurface())
                      .borderRadius(7)
                      .border({ width: 1, color: this.lineColor(), radius: 7 })
                      .enabled(!this.hmPeerBusy)
                      .onClick(() => {
                        this.downloadHarmonyPeerFile(f.name);
                      })
                    }
                    .width('100%')
                    .padding({ left: 10, right: 8, top: 6, bottom: 6 })
                    .backgroundColor(this.bgInset())
                    .borderRadius(8)
                    .alignItems(VerticalAlign.Center)
                  }, (f: SharedFileItem) => `${f.name}_${f.size}`)
                }
                .width('100%')
              }
            }

            if (this.hmPeerMsg.length > 0) {
              Text(this.hmPeerMsg)
                .fontSize(11.5)
                .fontColor(this.fgSub())
                .width('100%')
            }
          }
          .width('100%')
          .padding(12)
          .backgroundColor(this.darkMode ? '#141B29' : '#F4F7FC')
          .borderRadius(12)
          .border({ width: 1, color: this.lineColor(), radius: 12 })

          // Find-My-Device Sound + Vibration Settings Card
          Column({ space: 8 }) {
            Row({ space: 6 }) {
              Text('查找提醒')
                .fontSize(11)
                .fontWeight(FontWeight.Bold)
                .fontColor('#B45309')
                .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                .backgroundColor(this.darkMode ? '#3B280E' : '#FEF3C7')
                .borderRadius(6)
              Text('声音响铃查找设置')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .layoutWeight(1)
              Button({ type: ButtonType.Normal }) {
                Text(this.ringing ? '停止试听' : '试听 3 秒')
                  .fontSize(11.5)
                  .fontColor(this.ringing ? this.signalColor() : this.fgInk())
              }
              .height(26)
              .padding({ left: 10, right: 10 })
              .backgroundColor(this.bgInset())
              .borderRadius(8)
              .border({ width: 1, color: this.lineColor(), radius: 8 })
              .onClick(() => {
                if (this.ringing) {
                  this.ring.stopRing();
                } else {
                  this.ring.startRing(3, this.ringSilentDefault);
                }
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Row({ space: 8 }) {
              Column({ space: 2 }) {
                Text(this.ringSilentDefault ? '当前模式：静音（仅震动不发声）' : '当前模式：声音 + 震动（默认）')
                  .fontSize(12.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgInk())
                Text('开启静音开关后，查找本机或远程查找对方时仅震动不播放铃声。')
                  .fontSize(11)
                  .fontColor(this.fgSub())
              }
              .layoutWeight(1)
              .alignItems(HorizontalAlign.Start)

              Toggle({ type: ToggleType.Switch, isOn: this.ringSilentDefault })
                .selectedColor(this.bgBtnActive())
                .onChange((isOn: boolean) => {
                  this.setRingSilentPreference(isOn);
                })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)
          }
          .width('100%')
          .padding(12)
          .backgroundColor(this.darkMode ? '#141B29' : '#F4F7FC')
          .borderRadius(12)
          .border({ width: 1, color: this.lineColor(), radius: 12 })

          // HarmonyOS PC Wireless-Debugging (HDC / uinput) Mouse & Keyboard Takeover Card
          Column({ space: 8 }) {
            Row({ space: 6 }) {
              Text('HDC / uinput')
                .fontSize(11)
                .fontWeight(FontWeight.Bold)
                .fontColor('#1D4ED8')
                .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                .backgroundColor(this.darkMode ? '#172554' : '#DBEAFE')
                .borderRadius(6)
              Text('鸿蒙电脑键鼠接管（无线调试）')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .layoutWeight(1)
              if (this.hdcConnected) {
                Button({ type: ButtonType.Normal }) {
                  Text('断开')
                    .fontSize(11.5)
                    .fontColor(this.signalColor())
                }
                .height(26)
                .padding({ left: 10, right: 10 })
                .backgroundColor(this.bgInset())
                .borderRadius(8)
                .onClick(() => {
                  this.disconnectLocalHdc();
                })
              }
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text(this.hdcStatusMsg)
              .fontSize(11.5)
              .fontColor(this.hdcConnected ? this.okColor() : this.fgSub())
              .lineHeight(17)
              .width('100%')

            Row({ space: 8 }) {
              TextInput({ text: this.hdcPortInput, placeholder: '无线调试端口（留空自动探测）' })
                .layoutWeight(1.2)
                .height(36)
                .fontSize(12.5)
                .fontColor(this.fgInk())
                .placeholderColor(this.fgMuted())
                .backgroundColor(this.bgInset())
                .borderRadius(9)
                .type(InputType.Number)
                .onChange((v: string) => {
                  this.hdcPortInput = v;
                })
              Button({ type: ButtonType.Normal }) {
                Text(this.hdcBusy ? '连接中...' : (this.hdcConnected ? '重新连接' : '连接本机无线调试'))
                  .fontSize(12.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgBtnActive())
              }
              .layoutWeight(1)
              .height(36)
              .backgroundColor(this.bgBtnActive())
              .borderRadius(9)
              .enabled(!this.hdcBusy)
              .onClick(() => {
                this.connectLocalHdc();
              })
            }
            .width('100%')
          }
          .width('100%')
          .padding(12)
          .backgroundColor(this.darkMode ? '#141B29' : '#F4F7FC')
          .borderRadius(12)
          .border({ width: 1, color: this.lineColor(), radius: 12 })

          if (this.btClient.isSupported()) {
            Column({ space: 8 }) {
              Row({ space: 6 }) {
                Text('蓝牙 SPP')
                  .fontSize(11)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#4F46E5')
                  .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                  .backgroundColor(this.darkMode ? '#23204A' : '#EEF2FF')
                  .borderRadius(6)
                Text('蓝牙无网直连')
                  .fontSize(13)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.fgInk())
                Blank()
                if (this.btConnected) {
                  Button({ type: ButtonType.Normal }) {
                    Text('断开蓝牙')
                      .fontSize(11.5)
                      .fontColor(this.signalColor())
                  }
                  .height(28)
                  .padding({ left: 10, right: 10 })
                  .backgroundColor(this.bgInset())
                  .borderRadius(8)
                  .margin({ right: 6 })
                  .onClick(() => {
                    this.disconnectBt();
                  })
                }
                Button({ type: ButtonType.Normal }) {
                  Text('刷新设备')
                    .fontSize(11.5)
                    .fontColor(this.fgInk())
                }
                .height(28)
                .padding({ left: 10, right: 10 })
                .backgroundColor(this.bgInset())
                .borderRadius(8)
                .onClick(() => {
                  this.hapticBubble('click');
                  this.refreshBtDevices();
                })
              }
              .width('100%')

              Text('仅支持：键鼠触控、手柄与剪贴板同步')
                .fontSize(11.5)
                .fontColor(this.fgSub())
                .width('100%')

              Row({ space: 6 }) {
                Text('提示')
                  .fontSize(10.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#B45309')
                  .padding({ left: 5, right: 5, top: 1, bottom: 1 })
                  .backgroundColor(this.darkMode ? '#3B280D' : '#FEF3C7')
                  .borderRadius(4)
                Text('蓝牙连接不支持投屏反控与大文件传输，需投屏反控请改用 Wi-Fi 局域网或 USB 连接。')
                  .fontSize(11.5)
                  .fontColor(this.darkMode ? '#FBBF24' : '#92400E')
                  .lineHeight(17)
                  .layoutWeight(1)
              }
              .width('100%')
              .padding({ left: 8, right: 8, top: 6, bottom: 6 })
              .backgroundColor(this.darkMode ? '#291E0B' : '#FFFBEB')
              .borderRadius(8)
              .border({ width: 0.5, color: this.darkMode ? '#6B4612' : '#FDE68A' })

              Text(this.btConnected
                ? `✓ 蓝牙已连接：${this.btDeviceName}（SPP 通道就绪，不支持投屏反控）`
                : '无 Wi-Fi/AP 隔离时可用：先在系统蓝牙中配对电脑，并在电脑端开启「蓝牙无网通道」。')
                .fontSize(12)
                .fontColor(this.btConnected ? this.okColor() : this.fgSub())
                .width('100%')

              if (!this.btConnected && this.resolvePcAuthToken().length === 0) {
                Row({ space: 8 }) {
                  Text('首次配对码')
                    .fontSize(12)
                    .fontColor(this.fgSub())
                  TextInput({ placeholder: '输入电脑端 6 位配对码', text: this.pcPinInput })
                    .type(InputType.Number)
                    .maxLength(6)
                    .fontSize(13)
                    .height(34)
                    .layoutWeight(1)
                    .backgroundColor(this.bgInset())
                    .borderRadius(8)
                    .onChange((v: string) => {
                      this.pcPinInput = v.replace(/\D/g, '').slice(0, 6);
                    })
                }
                .width('100%')
              }

              if (this.btDevices.length > 0) {
                Flex({ wrap: FlexWrap.Wrap }) {
                  ForEach(this.btDevices, (dev: BtDeviceItem) => {
                    Button({ type: ButtonType.Normal }) {
                      Text(dev.name)
                        .fontSize(12)
                        .fontColor(this.btConnected && this.btDeviceName === dev.name
                          ? this.fgBtnActive()
                          : this.fgInk())
                    }
                    .height(30)
                    .padding({ left: 10, right: 10 })
                    .margin({ right: 6, bottom: 6 })
                    .backgroundColor(this.btConnected && this.btDeviceName === dev.name
                      ? this.bgBtnActive()
                      : this.bgInset())
                    .borderRadius(8)
                    .enabled(!this.btBusy)
                    .onClick(() => {
                      this.hapticBubble('click');
                      this.connectBtDevice(dev);
                    })
                  }, (dev: BtDeviceItem) => dev.address)
                }
                .width('100%')
              }
            }
            .width('100%')
            .margin({ top: 6 })
          }
        }
        .width('100%')
        .padding({
          left: 20,
          right: 20,
          top: 4,
          bottom: this.navBarHeightPx > 0 ? px2vp(this.navBarHeightPx) + 32 : 44
        })
      }
      .layoutWeight(1)
      .scrollBar(BarState.Off)
    }
    .width('100%')
    .height('100%')
    .backgroundColor(this.bgSurface())
    .linearGradient({
      angle: this.bgAngle,
      colors: this.darkMode
        ? [[this.accentTintHex('26'), 0.0], ['#0B0E17', 0.36], ['#0F131F', 0.72], ['#090B11', 1.0]]
        : [[this.accentTintHex('14'), 0.0], ['#F5F7FA', 0.34], ['#EEF1F6', 0.72], ['#E8ECF2', 1.0]]
    })
  }

  @Builder
  buildPcMirrorView() {
    Stack({ alignContent: Alignment.TopEnd }) {
      if (this.pcMirrorUrl.length > 0) {
        Web({ src: this.pcMirrorUrl, controller: this.pcMirrorWebCtrl })
          .width('100%')
          .height('100%')
          .backgroundColor('#000000')
          .javaScriptAccess(true)
          .domStorageAccess(true)
          .imageAccess(true)
          .onlineImageAccess(true)
          .mixedMode(MixedMode.All)
          .cacheMode(CacheMode.Online)
          .zoomAccess(false)
          .onPageEnd(() => {
            this.pcMirrorReconnectAttempts = 0;
            this.clearPcMirrorReconnectTimer();
          })
          .onErrorReceive((ev) => {
            if (ev && ev.request) {
              const errCode: number = ev.error ? ev.error.getErrorCode() : 0;
              const errInfo: string = ev.error ? ev.error.getErrorInfo() : '';
              // Ignore intentional stream aborts (e.g., JS AbortController.abort() on quality switch / restart)
              if (errCode === -3 || errInfo.indexOf('ERR_ABORTED') >= 0) {
                return;
              }
              if (ev.request.isMainFrame()) {
                this.schedulePcMirrorReconnect('Wi-Fi 抖动，自动重连中');
              }
            }
          })
          .onHttpErrorReceive((ev) => {
            if (ev && ev.request && ev.response) {
              const code: number = ev.response.getResponseCode();
              const reqUrl: string = ev.request.getRequestUrl();
              if ((ev.request.isMainFrame() && code >= 400) ||
                (reqUrl.indexOf('/api/screen/') >= 0 && (code === 401 || code === 403))) {
                this.schedulePcMirrorReconnect('投屏会话重连中');
              }
            }
          })
          .onRenderExited(() => {
            this.schedulePcMirrorReconnect('渲染恢复中');
          })
      }

      // Expanded Right-Side Drawer (all mirror buttons tucked into right-side "更多")
      if (this.pcMirrorMenuOpen) {
        Stack({ alignContent: Alignment.End }) {
          Column()
            .width('100%')
            .height('100%')
            .backgroundColor('rgba(0, 0, 0, 0.36)')
            .onClick(() => {
              this.pcMirrorMenuOpen = false;
            })
            .hitTestBehavior(HitTestMode.Block)

          Column({ space: 8 }) {
            if (!this.pcMirrorIsTabletView) {
              Row({ space: 6 }) {
                Button('极速', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor(this.pcMirrorQuality === 'turbo' ? '#0f172a' : '#e2e8f0')
                  .backgroundColor(this.pcMirrorQuality === 'turbo' ? '#22c55e' : 'rgba(255,255,255,0.10)')
                  .borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.switchPcMirrorQuality('turbo');
                  })
                Button('流畅', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor(this.pcMirrorQuality === 'fast' ? '#0f172a' : '#e2e8f0')
                  .backgroundColor(this.pcMirrorQuality === 'fast' ? '#38bdf8' : 'rgba(255,255,255,0.10)')
                  .borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.switchPcMirrorQuality('fast');
                  })
                Button('清晰', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor(this.pcMirrorQuality === 'sharp' ? '#0f172a' : '#e2e8f0')
                  .backgroundColor(this.pcMirrorQuality === 'sharp' ? '#38bdf8' : 'rgba(255,255,255,0.10)')
                  .borderRadius(8)
                  .onClick(() => {
                    this.hapticBubble('key');
                    this.switchPcMirrorQuality('sharp');
                  })
              }.width('100%')

              Row({ space: 6 }) {
                Button(this.pcMirrorCtrlMode === 'direct' ? '点触' : '光标', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor(this.pcMirrorCtrlMode === 'direct' ? '#0f172a' : '#e2e8f0')
                  .backgroundColor(this.pcMirrorCtrlMode === 'direct' ? '#38bdf8' : 'rgba(255,255,255,0.10)')
                  .borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('ctrlMode', false))
                Button(this.pcMirrorFitMode === 'cover' ? '铺满' : '自适应', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor(this.pcMirrorFitMode === 'cover' ? '#0f172a' : '#e2e8f0')
                  .backgroundColor(this.pcMirrorFitMode === 'cover' ? '#38bdf8' : 'rgba(255,255,255,0.10)')
                  .borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('fit', false))
              }.width('100%')

              Row({ space: 6 }) {
                Button('右键', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('rclick'))
                Button('双击', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('dblclick'))
                Button('键盘', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('kb'))
              }.width('100%')

              Row({ space: 6 }) {
                Button('Win', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('win'))
                Button('切窗', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('alttab'))
                Button('Esc', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('esc'))
              }.width('100%')

              Row({ space: 6 }) {
                Button('复制', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('copy'))
                Button('粘贴', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('paste'))
                Button('1×', { type: ButtonType.Normal })
                  .layoutWeight(1).height(30).fontSize(11.5)
                  .fontColor('#f1f5f9').backgroundColor('rgba(255,255,255,0.10)').borderRadius(8)
                  .onClick(() => this.runPcMirrorAction('zoomReset'))
              }.width('100%')
            }

            Button('退出镜像', { type: ButtonType.Normal })
              .width('100%').height(32).fontSize(12).fontWeight(FontWeight.Medium)
              .fontColor('#ffffff').backgroundColor('rgba(220, 38, 38, 0.88)').borderRadius(8)
              .onClick(() => {
                this.hapticBubble('key');
                this.setPcMirrorMode(false);
              })
          }
          .width(214)
          .padding(10)
          .margin({ right: 48 })
          .backgroundColor('rgba(15, 23, 42, 0.90)')
          .borderRadius(14)
          .border({ width: 0.8, color: 'rgba(148, 163, 184, 0.28)' })
          .onClick(() => {
            // Absorb clicks on drawer padding without blocking child Button clicks!
          })
        }
        .width('100%')
        .height('100%')
        .zIndex(20)
      }

      // Right-edge "更多" Handle: Long-press (320ms) auto-expands / collapses
      Column({ space: 2 }) {
        Text(this.pcMirrorMenuOpen ? '▸' : '⋯')
          .fontSize(12)
          .fontWeight(FontWeight.Bold)
          .fontColor(this.pcMirrorMenuOpen ? '#38BDF8' : '#E2E8F0')
        Text(this.pcMirrorMenuOpen ? '收\n起' : '更\n多')
          .fontSize(11)
          .lineHeight(14)
          .fontWeight(FontWeight.Medium)
          .textAlign(TextAlign.Center)
          .fontColor(this.pcMirrorMenuOpen ? '#E0F2FE' : '#CBD5E1')
      }
      .width(38)
      .padding({ top: 12, bottom: 12, left: 6, right: 4 })
      .justifyContent(FlexAlign.Center)
      .alignItems(HorizontalAlign.Center)
      .backgroundColor(this.pcMirrorMenuOpen ? 'rgba(2, 132, 199, 0.88)' : 'rgba(15, 23, 42, 0.72)')
      .borderRadius({ topLeft: 16, bottomLeft: 16, topRight: 0, bottomRight: 0 })
      .border({
        width: { top: 0.8, left: 0.8, bottom: 0.8, right: 0 },
        color: this.pcMirrorMenuOpen ? '#38BDF8' : 'rgba(148, 163, 184, 0.30)'
      })
      .margin({ top: 14 })
      .gesture(
        LongPressGesture({ repeat: false, duration: 320 })
          .onAction(() => {
            this.hapticBubble('key');
            this.pcMirrorMenuOpen = !this.pcMirrorMenuOpen;
          })
      )
      .hitTestBehavior(HitTestMode.Block)
      .zIndex(30)
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#000000')
  }

  @Builder
  buildFlyMouseTestBadge(forceDark: boolean = false) {
    Text('测试')
      .fontSize(9.5)
      .fontWeight(FontWeight.Medium)
      .fontColor((forceDark || this.darkMode) ? '#D4D4D8' : '#52525B')
      .backgroundColor((forceDark || this.darkMode) ? '#27272A' : '#E4E4E7')
      .border({ width: 0.8, color: (forceDark || this.darkMode) ? '#3F3F46' : '#D4D4D8', radius: 6 })
      .borderRadius(6)
      .padding({ left: 5, right: 5, top: 1.5, bottom: 1.5 })
      .maxLines(1)
  }

  @Builder
  buildOpticalMouseView() {
    Stack({ alignContent: Alignment.Center }) {
      Column({ space: 0 }) {
        if (this.opticalErrorText.length > 0) {
          Text(this.opticalErrorText)
            .width('100%')
            .padding({ left: 14, right: 14, top: Math.max(10, px2vp(this.statusBarHeightPx) + 4), bottom: 8 })
            .fontSize(12)
            .fontColor('#FCA5A5')
            .backgroundColor('#3B1219')
        }

        if (this.opticalEngine === 'accel') {
          // DISPLACEMENT MOUSE: Collapsible Left/Right buttons; collapsed => Volume- = Left, Volume+ = Right
          Column({ space: 10 }) {
            Row({ space: 6 }) {
              Text('位移飞鼠')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#F8FAFC')
                .maxLines(1)
              this.buildFlyMouseTestBadge(true)
            }
            .justifyContent(FlexAlign.Center)
            .alignItems(VerticalAlign.Center)

            Row({ space: 10 }) {
              if (!this.mouseBtnsCollapsed) {
                // Left Mouse Button (supports hold-to-drag while sliding phone)
                Column({ space: 6 }) {
                  Text('左键')
                    .fontSize(20)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalLeftDown ? '#FFFFFF' : '#E2E8F0')
                    .maxLines(1)
                  Text('长按可拖拽')
                    .fontSize(11)
                    .fontColor(this.opticalLeftDown ? '#BAE6FD' : '#64748B')
                    .maxLines(1)
                }
                .layoutWeight(1)
                .height('100%')
                .justifyContent(FlexAlign.Center)
                .backgroundColor(this.opticalLeftDown ? '#0284C7' : '#161D2B')
                .borderRadius(20)
                .border({ width: 1, color: this.opticalLeftDown ? '#38BDF8' : '#263145', radius: 20 })
                .clip(true)
                .onTouch((ev: TouchEvent) => {
                  if (this.mouseMoreMenuOpen) return;
                  const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
                  const ch: TouchObject | undefined = chList.length > 0 ? chList[0] : (ev.touches && ev.touches.length > 0 ? ev.touches[0] : undefined);
                  if (ev.type === TouchType.Down) {
                    if (!this.opticalLeftDown && ch) {
                      this.opticalLeftFingerId = ch.id;
                      this.opticalLeftDown = true;
                      this.notifyActiveImuClickImpulse();
                      this.hapticBubble('click');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'down' }));
                    }
                  } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
                    let matched: boolean = ev.type === TouchType.Cancel || chList.length === 0;
                    for (let i = 0; !matched && i < chList.length; i++) {
                      if (chList[i].id === this.opticalLeftFingerId) {
                        matched = true;
                      }
                    }
                    if (this.opticalLeftDown && matched) {
                      this.opticalLeftFingerId = -1;
                      this.opticalLeftDown = false;
                      this.hapticBubble('release');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'up' }));
                    }
                  }
                })
              }

              // Center Scrollable Wheel Strip
              Column({ space: 8 }) {
                Text('▲')
                  .fontSize(10)
                  .fontColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
                Column({ space: 9 }) {
                  ForEach([0, 1, 2, 3, 4, 5, 6, 7], (idx: number) => {
                    Row()
                      .width(idx % 2 === 0 ? 34 : 24)
                      .height(3)
                      .borderRadius(1.5)
                      .backgroundColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
                  })
                }
                .translate({ y: this.opticalWheelOffset * 0.35 })
                Text('滚轮')
                  .fontSize(10.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.opticalWheelActive ? '#BAE6FD' : '#64748B')
                Text('▼')
                  .fontSize(10)
                  .fontColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
              }
              .width(this.mouseBtnsCollapsed ? 120 : 72)
              .height('100%')
              .justifyContent(FlexAlign.SpaceBetween)
              .padding({ top: 18, bottom: 18 })
              .backgroundColor(this.opticalWheelActive ? '#13243A' : '#111722')
              .borderRadius(20)
              .border({ width: 1, color: this.opticalWheelActive ? '#38BDF8' : '#263145', radius: 20 })
              .clip(true)
              .onTouch((ev: TouchEvent) => this.handleOpticalWheelTouch(ev))

              if (!this.mouseBtnsCollapsed) {
                // Right Mouse Button
                Column({ space: 6 }) {
                  Text('右键')
                    .fontSize(20)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalRightDown ? '#FFFFFF' : '#E2E8F0')
                    .maxLines(1)
                  Text('菜单 / 辅助')
                    .fontSize(11)
                    .fontColor(this.opticalRightDown ? '#DDD6FE' : '#64748B')
                    .maxLines(1)
                }
                .layoutWeight(1)
                .height('100%')
                .justifyContent(FlexAlign.Center)
                .backgroundColor(this.opticalRightDown ? '#6D28D9' : '#161D2B')
                .borderRadius(20)
                .border({ width: 1, color: this.opticalRightDown ? '#A78BFA' : '#263145', radius: 20 })
                .clip(true)
                .onTouch((ev: TouchEvent) => {
                  if (this.mouseMoreMenuOpen) return;
                  const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
                  const ch: TouchObject | undefined = chList.length > 0 ? chList[0] : (ev.touches && ev.touches.length > 0 ? ev.touches[0] : undefined);
                  if (ev.type === TouchType.Down) {
                    if (!this.opticalRightDown && ch) {
                      this.opticalRightFingerId = ch.id;
                      this.opticalRightDown = true;
                      this.notifyActiveImuClickImpulse();
                      this.hapticBubble('click');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'down' }));
                    }
                  } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
                    let matched: boolean = ev.type === TouchType.Cancel || chList.length === 0;
                    for (let i = 0; !matched && i < chList.length; i++) {
                      if (chList[i].id === this.opticalRightFingerId) {
                        matched = true;
                      }
                    }
                    if (this.opticalRightDown && matched) {
                      this.opticalRightFingerId = -1;
                      this.opticalRightDown = false;
                      this.hapticBubble('release');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'up' }));
                    }
                  }
                })
              }
            }
            .width('100%')
            .layoutWeight(1)
            .justifyContent(FlexAlign.Center)

            // Unified collapse/expand toggle pill for Displacement Mouse
            Row({ space: 8 }) {
              if (this.mouseBtnsCollapsed) {
                Text('音量−左')
                  .fontSize(12)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.opticalLeftDown ? '#FFFFFF' : '#38BDF8')
                Text('·')
                  .fontSize(12)
                  .fontColor('#64748B')
                Text('音量+右')
                  .fontSize(12)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.opticalRightDown ? '#FFFFFF' : '#A78BFA')
                Text('展开左右键 ▴')
                  .fontSize(12)
                  .fontWeight(FontWeight.Medium)
                  .fontColor('#E2E8F0')
                  .padding({ left: 10, right: 10, top: 4, bottom: 4 })
                  .backgroundColor('#1E293B')
                  .borderRadius(10)
              } else {
                Text('▾ 折叠左右键（改用音量键：下左 / 上右）')
                  .fontSize(12)
                  .fontColor('#94A3B8')
              }
            }
            .height(34)
            .padding({ left: 14, right: 10 })
            .alignItems(VerticalAlign.Center)
            .backgroundColor('#131B2A')
            .borderRadius(17)
            .border({ width: 1, color: (this.mouseBtnsCollapsed && (this.opticalLeftDown || this.opticalRightDown)) ? '#38BDF8' : '#263145', radius: 17 })
            .onClick(() => {
              this.setMouseBtnsCollapsed(!this.mouseBtnsCollapsed);
            })
          }
          .width('100%')
          .layoutWeight(52)
          .alignItems(HorizontalAlign.Center)
          .padding({ left: 12, right: 12, top: Math.max(10, px2vp(this.statusBarHeightPx) + 6), bottom: 10 })
          .backgroundColor('#0B0F17')
          .clip(true)
        } else {
          // GYRO AIR MOUSE: Unified collapsible/expandable Left & Right buttons; collapsed => Volume- = Left, Volume+ = Right!
          Column({ space: 12 }) {
            Column({ space: 4 }) {
              Row({ space: 6 }) {
                Text(this.mouseBtnsCollapsed ? '空中飞鼠 · 音量键操控' : '空中飞鼠 · 触屏左右键')
                  .fontSize(17)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#F8FAFC')
                  .maxLines(1)
                this.buildFlyMouseTestBadge(true)
              }
              .justifyContent(FlexAlign.Center)
              .alignItems(VerticalAlign.Center)
              Text(this.mouseBtnsCollapsed
                ? (this.mouseVolKeyHint.length > 0 ? this.mouseVolKeyHint : '音量− 左键 · 音量+ 右键 · 支持长按拖拽')
                : '触屏左/右键可长按拖拽 · 可折叠改用音量键')
                .fontSize(11)
                .fontColor(this.mouseBtnsCollapsed ? (this.mouseVolKeyReady ? '#38BDF8' : '#F59E0B') : '#94A3B8')
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
            }
            .width('100%')
            .alignItems(HorizontalAlign.Center)

            if (!this.mouseBtnsCollapsed) {
              Row({ space: 12 }) {
                Column({ space: 4 }) {
                  Text('左键')
                    .fontSize(17)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalLeftDown ? '#FFFFFF' : '#E2E8F0')
                    .maxLines(1)
                  Text('长按精瞄拖拽')
                    .fontSize(10.5)
                    .fontColor(this.opticalLeftDown ? '#BAE6FD' : '#64748B')
                    .maxLines(1)
                }
                .layoutWeight(1)
                .height(64)
                .justifyContent(FlexAlign.Center)
                .backgroundColor(this.opticalLeftDown ? '#0284C7' : '#161D2B')
                .borderRadius(16)
                .border({ width: 1, color: this.opticalLeftDown ? '#38BDF8' : '#263145', radius: 16 })
                .onTouch((ev: TouchEvent) => {
                  if (this.mouseMoreMenuOpen) return;
                  const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
                  const ch: TouchObject | undefined = chList.length > 0 ? chList[0] : (ev.touches && ev.touches.length > 0 ? ev.touches[0] : undefined);
                  if (ev.type === TouchType.Down) {
                    if (!this.opticalLeftDown && ch) {
                      this.opticalLeftFingerId = ch.id;
                      this.opticalLeftDown = true;
                      this.notifyActiveImuClickImpulse();
                      this.hapticBubble('click');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'down' }));
                    }
                  } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
                    let matched: boolean = ev.type === TouchType.Cancel || chList.length === 0;
                    for (let i = 0; !matched && i < chList.length; i++) {
                      if (chList[i].id === this.opticalLeftFingerId) {
                        matched = true;
                      }
                    }
                    if (this.opticalLeftDown && matched) {
                      this.opticalLeftFingerId = -1;
                      this.opticalLeftDown = false;
                      this.hapticBubble('release');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'left', state: 'up' }));
                    }
                  }
                })

                Column({ space: 4 }) {
                  Text('右键')
                    .fontSize(17)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalRightDown ? '#FFFFFF' : '#E2E8F0')
                    .maxLines(1)
                  Text('菜单 / 辅助')
                    .fontSize(10.5)
                    .fontColor(this.opticalRightDown ? '#DDD6FE' : '#64748B')
                    .maxLines(1)
                }
                .layoutWeight(1)
                .height(64)
                .justifyContent(FlexAlign.Center)
                .backgroundColor(this.opticalRightDown ? '#6D28D9' : '#161D2B')
                .borderRadius(16)
                .border({ width: 1, color: this.opticalRightDown ? '#A78BFA' : '#263145', radius: 16 })
                .onTouch((ev: TouchEvent) => {
                  if (this.mouseMoreMenuOpen) return;
                  const chList: TouchObject[] = ev.changedTouches ? ev.changedTouches : [];
                  const ch: TouchObject | undefined = chList.length > 0 ? chList[0] : (ev.touches && ev.touches.length > 0 ? ev.touches[0] : undefined);
                  if (ev.type === TouchType.Down) {
                    if (!this.opticalRightDown && ch) {
                      this.opticalRightFingerId = ch.id;
                      this.opticalRightDown = true;
                      this.notifyActiveImuClickImpulse();
                      this.hapticBubble('click');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'down' }));
                    }
                  } else if (ev.type === TouchType.Up || ev.type === TouchType.Cancel) {
                    let matched: boolean = ev.type === TouchType.Cancel || chList.length === 0;
                    for (let i = 0; !matched && i < chList.length; i++) {
                      if (chList[i].id === this.opticalRightFingerId) {
                        matched = true;
                      }
                    }
                    if (this.opticalRightDown && matched) {
                      this.opticalRightFingerId = -1;
                      this.opticalRightDown = false;
                      this.hapticBubble('release');
                      this.server.enqueuePcCommand(JSON.stringify({ type: 'mouse_btn', button: 'right', state: 'up' }));
                    }
                  }
                })
              }
              .width('88%')
              .justifyContent(FlexAlign.Center)

              Row({ space: 6 }) {
                Text('▾ 折叠左右键（改用音量键：下左 / 上右）')
                  .fontSize(12)
                  .fontColor('#94A3B8')
              }
              .height(32)
              .padding({ left: 14, right: 14 })
              .alignItems(VerticalAlign.Center)
              .backgroundColor('#131B2A')
              .borderRadius(16)
              .border({ width: 1, color: '#263145', radius: 16 })
              .onClick(() => {
                this.setMouseBtnsCollapsed(true);
              })
            } else {
              Row({ space: 10 }) {
                Row({ space: 6 }) {
                  Text('音量 −')
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalLeftDown ? '#FFFFFF' : '#38BDF8')
                    .maxLines(1)
                  Text('左键')
                    .fontSize(12.5)
                    .fontColor(this.opticalLeftDown ? '#E0F2FE' : '#94A3B8')
                    .maxLines(1)
                }
                .height(38)
                .padding({ left: 14, right: 14 })
                .alignItems(VerticalAlign.Center)
                .backgroundColor(this.opticalLeftDown ? '#0284C7' : '#131B2A')
                .borderRadius(14)
                .border({ width: 1, color: this.opticalLeftDown ? '#38BDF8' : '#263145', radius: 14 })

                Row({ space: 6 }) {
                  Text('音量 +')
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.opticalRightDown ? '#FFFFFF' : '#A78BFA')
                    .maxLines(1)
                  Text('右键')
                    .fontSize(12.5)
                    .fontColor(this.opticalRightDown ? '#EDE9FE' : '#94A3B8')
                    .maxLines(1)
                }
                .height(38)
                .padding({ left: 14, right: 14 })
                .alignItems(VerticalAlign.Center)
                .backgroundColor(this.opticalRightDown ? '#6D28D9' : '#131B2A')
                .borderRadius(14)
                .border({ width: 1, color: this.opticalRightDown ? '#A78BFA' : '#263145', radius: 14 })

                Text('展开 ▴')
                  .fontSize(12.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#F8FAFC')
                  .height(38)
                  .padding({ left: 14, right: 14 })
                  .textAlign(TextAlign.Center)
                  .backgroundColor('#1E293B')
                  .borderRadius(14)
                  .border({ width: 1, color: '#334155', radius: 14 })
                  .onClick(() => {
                    this.setMouseBtnsCollapsed(false);
                  })
              }
              .justifyContent(FlexAlign.Center)
            }

            // Optional center scroll strip for easy thumb scrolling in air-mouse mode
            Column({ space: 6 }) {
              Text('▲')
                .fontSize(10)
                .fontColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
              Column({ space: 7 }) {
                ForEach([0, 1, 2, 3, 4], (idx: number) => {
                  Row()
                    .width(idx % 2 === 0 ? 40 : 28)
                    .height(3)
                    .borderRadius(1.5)
                    .backgroundColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
                })
              }
              .translate({ y: this.opticalWheelOffset * 0.35 })
              Text('滚轮 · 轻点中键')
                .fontSize(11)
                .fontColor(this.opticalWheelActive ? '#BAE6FD' : '#64748B')
                .maxLines(1)
              Text('▼')
                .fontSize(10)
                .fontColor(this.opticalWheelActive ? '#38BDF8' : '#475569')
            }
            .width(120)
            .height(124)
            .justifyContent(FlexAlign.SpaceBetween)
            .padding({ top: 10, bottom: 10 })
            .backgroundColor(this.opticalWheelActive ? '#13243A' : '#111722')
            .borderRadius(22)
            .border({ width: 1, color: this.opticalWheelActive ? '#38BDF8' : '#263145', radius: 22 })
            .clip(true)
            .onTouch((ev: TouchEvent) => this.handleOpticalWheelTouch(ev))
          }
          .width('100%')
          .layoutWeight(52)
          .justifyContent(FlexAlign.Center)
          .padding({ left: 16, right: 16, top: Math.max(14, px2vp(this.statusBarHeightPx) + 6), bottom: 8 })
          .backgroundColor('#090C12')
          .clip(true)
          .hitTestBehavior(HitTestMode.Default)
        }

        // LOWER HALF: Anti-mis-touch palm rest + Lower-Middle Large Circular Swipe-to-Open "更多" + Bottom Status Text
        Column({ space: 0 }) {
          // Lower-Middle Circular Swipe "更多" Ring (120x120vp, requires ~260° circular finger swipe)
          Column() {
            Stack({ alignContent: Alignment.Center }) {
              Progress({ value: this.mouseMoreRingProgress, total: 100, type: ProgressType.Ring })
                .width(120)
                .height(120)
                .color(this.mouseMoreRingProgress > 0 ? '#38BDF8' : '#263145')
                .backgroundColor('#1A2232')
                .style({ strokeWidth: 5 })

              Column({ space: 4 }) {
                Text('更多')
                  .fontSize(18)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(this.mouseMoreRingProgress > 0 ? '#38BDF8' : '#CBD5E1')
                Text(this.mouseMoreRingProgress > 0
                  ? `${this.mouseMoreRingProgress}%`
                  : '划圈打开')
                  .fontSize(11)
                  .fontColor(this.mouseMoreRingProgress > 0 ? '#7DD3FC' : '#64748B')
              }
              .width(102)
              .height(102)
              .borderRadius(51)
              .justifyContent(FlexAlign.Center)
              .backgroundColor(this.mouseMoreRingProgress > 0 ? '#112238' : '#111722')
              .border({ width: 1, color: this.mouseMoreRingProgress > 0 ? '#38BDF8' : '#263145', radius: 51 })
            }
            .width(140)
            .height(140)
            .hitTestBehavior(HitTestMode.Block)
            .onTouch((ev: TouchEvent) => {
              this.handleMouseMoreRingTouch(ev);
            })
          }
          .layoutWeight(1)
          .width('100%')
          .justifyContent(FlexAlign.Center)
          .alignItems(HorizontalAlign.Center)

          // Bottom Compact Status Text (静止锁定 / 追踪中 / Hz / DPI)
          Column({ space: 3 }) {
            Row({ space: 6 }) {
              Row()
                .width(7)
                .height(7)
                .borderRadius(3.5)
                .backgroundColor(this.opticalErrorText.length > 0
                  ? '#EF4444'
                  : (this.opticalTrackingOk ? '#22C55E' : '#F59E0B'))
              Text(this.opticalStatusText)
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor('#94A3B8')
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
                .constraintSize({ maxWidth: '70%' })
              Text(`· DPI ${this.opticalDpi.toFixed(1)}x`)
                .fontSize(11)
                .fontColor('#64748B')
                .maxLines(1)
            }
            .width('100%')
            .padding({ left: 12, right: 12 })
            .justifyContent(FlexAlign.Center)

            if (this.opticalMetricText.length > 0) {
              Text(this.opticalMetricText)
                .fontSize(10.5)
                .fontColor('#475569')
                .maxLines(1)
                .textAlign(TextAlign.Center)
                .padding({ left: 16, right: 16 })
            }
          }
          .width('100%')
          .padding({ top: 6, bottom: Math.max(14, px2vp(this.navBarHeightPx) + 6) })
        }
        .width('100%')
        .layoutWeight(48)
        .backgroundColor('#090C12')
        .border({ width: { top: this.opticalEngine === 'accel' ? 1 : 0 }, color: '#1A2232' })
        .hitTestBehavior(HitTestMode.Default)
        .onTouch((_ev: TouchEvent) => {
          // Swallow palm/finger touches outside the circular "更多" ring without blocking child ring hit-tests
        })
      }
      .width('100%')
      .height('100%')

      // "更多" Settings & Action Sheet (DPI, 重新校准, 暂停/反向, 退出)
      if (this.mouseMoreMenuOpen) {
        Stack({ alignContent: Alignment.Center }) {
          Column()
            .width('100%')
            .height('100%')
            .backgroundColor('#AA000000')
            .onClick(() => {
              this.mouseMoreMenuOpen = false;
            })
            .hitTestBehavior(HitTestMode.Block)

          Column({ space: 14 }) {
            Row() {
              Row({ space: 6 }) {
                Text(this.opticalEngine === 'accel' ? '位移飞鼠设置' : '空中飞鼠设置')
                  .fontSize(16)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#F8FAFC')
                  .maxLines(1)
                this.buildFlyMouseTestBadge(true)
              }
              .alignItems(VerticalAlign.Center)
              .layoutWeight(1)
              Text('✕')
                .fontSize(16)
                .fontColor('#94A3B8')
                .padding({ left: 10, right: 4, top: 2, bottom: 2 })
                .onClick(() => {
                  this.hapticBubble('key');
                  this.mouseMoreMenuOpen = false;
                })
            }
            .width('100%')

            // DPI Slider (0.4x ~ 6.0x)
            Column({ space: 6 }) {
              Row() {
                Text('灵敏度 (DPI)')
                  .fontSize(13)
                  .fontColor('#CBD5E1')
                  .layoutWeight(1)
                Text(`${this.opticalDpi.toFixed(1)}x`)
                  .fontSize(13)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#38BDF8')
              }
              .width('100%')

              Slider({
                value: this.opticalDpi,
                min: 0.4,
                max: 6.0,
                step: 0.1,
                style: SliderStyle.OutSet
              })
                .width('100%')
                .trackColor('#1E293B')
                .selectedColor('#38BDF8')
                .blockColor('#F8FAFC')
                .onChange((val: number, mode: SliderChangeMode) => {
                  this.opticalDpi = Math.round(val * 10) / 10;
                  this.accelTracker.setDpiScale(this.opticalDpi);
                  this.gyroTracker.setDpiScale(this.opticalDpi);
                  if (mode === SliderChangeMode.End || mode === SliderChangeMode.Click) {
                    try {
                      if (this.themePrefs) {
                        this.themePrefs.putSync('flyMouseDpi', this.opticalDpi);
                        this.themePrefs.flush();
                      }
                    } catch (_e) {}
                  }
                })
            }
            .width('100%')
            .padding(12)
            .backgroundColor('#0F172A')
            .borderRadius(14)

            // Action Buttons: 重新校准 / 暂停 / 反向
            Row({ space: 8 }) {
              Button('重新校准', { type: ButtonType.Normal })
                .layoutWeight(1)
                .height(40)
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F8FAFC')
                .backgroundColor('#1E293B')
                .borderRadius(12)
                .border({ width: 0.8, color: '#38BDF8', radius: 12 })
                .onClick(() => {
                  this.recalibrateActiveImu();
                  this.mouseMoreMenuOpen = false;
                })

              Button(this.opticalPaused ? '恢复追踪' : '暂停', { type: ButtonType.Normal })
                .layoutWeight(1)
                .height(40)
                .fontSize(13)
                .fontColor(this.opticalPaused ? '#0B0F17' : '#CBD5E1')
                .backgroundColor(this.opticalPaused ? '#38BDF8' : '#1E293B')
                .borderRadius(12)
                .onClick(() => {
                  this.opticalPaused = !this.opticalPaused;
                  this.accelTracker.setPaused(this.opticalPaused);
                  this.gyroTracker.setPaused(this.opticalPaused);
                  this.hapticBubble('key');
                })

              Button(this.opticalInvertAxes ? '反向 ✓' : '反向', { type: ButtonType.Normal })
                .width(74)
                .height(40)
                .fontSize(13)
                .fontColor(this.opticalInvertAxes ? '#0B0F17' : '#CBD5E1')
                .backgroundColor(this.opticalInvertAxes ? '#A78BFA' : '#1E293B')
                .borderRadius(12)
                .onClick(() => {
                  this.opticalInvertAxes = !this.opticalInvertAxes;
                  this.accelTracker.setInvertAxes(this.opticalInvertAxes);
                  this.gyroTracker.setInvertAxes(this.opticalInvertAxes);
                  try {
                    if (this.themePrefs) {
                      this.themePrefs.putSync('flyMouseInvertAxes', this.opticalInvertAxes);
                      this.themePrefs.flush();
                    }
                  } catch (_e) {}
                  this.hapticBubble('key');
                })
            }
            .width('100%')

            Button('退出飞鼠', { type: ButtonType.Normal })
              .width('100%')
              .height(44)
              .fontSize(14)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
              .backgroundColor('#DC2626')
              .borderRadius(12)
              .onClick(() => {
                this.hapticBubble('key');
                this.mouseMoreMenuOpen = false;
                this.setOpticalMouseMode(false);
              })
          }
          .width('86%')
          .constraintSize({ maxWidth: 340 })
          .padding(18)
          .backgroundColor('#161D2B')
          .borderRadius(20)
          .border({ width: 1, color: '#263145', radius: 20 })
          .onClick(() => {
            // Absorb clicks inside modal card
          })
        }
        .width('100%')
        .height('100%')
        .zIndex(30)
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#090C12')
  }

  build() {
    if (this.pcMirrorOpen) {
      this.buildPcMirrorView()
    } else if (this.gamepadOpen) {
      this.buildGamepadView()
    } else if (this.opticalMouseOpen && !this.isWideFormFactor()) {
      this.buildOpticalMouseView()
    } else if (this.landscapePadOpen) {
      this.buildLandscapeTouchpad()
    } else if (this.showSettings) {
      this.buildSettingsOverlay()
    } else if (this.showAddPcModal) {
      this.buildAddPcOverlay()
    } else {
    Column() {
      // Top Header (Seamless full-screen surface following light/dark theme)
      Column() {
        // Header Bar: Settings (Top-Left) | Brand Motif & Status (Center) | Theme Toggle (Top-Right)
        Row({ space: 8 }) {
          Button({ type: ButtonType.Normal }) {
            Image(this.darkMode ? $r('app.media.ic_settings_dark') : $r('app.media.ic_settings'))
              .width(16)
              .height(16)
          }
          .width(34)
          .height(34)
          .backgroundColor(this.bgInset())
          .borderRadius(17)
          .border({ width: 0.8, color: this.lineColor(), radius: 17 })
          .onClick(() => {
            this.hapticBubble('key');
            this.refreshPeers();
            this.selectedPeerId = '';
            this.showSettings = true;
          })

          Row({ space: 0 }) {
            Row()
              .width(6)
              .height(6)
              .borderRadius(3)
              .backgroundColor(this.pcConnected ? this.okColor() : (this.btConnected ? '#6366F1' : (this.peerCount > 0 ? this.accentColor() : this.fgMuted())))
            Row()
              .width(18)
              .height(2)
              .backgroundColor(this.pcConnected ? this.okColor() : (this.btConnected ? '#6366F1' : (this.peerCount > 0 ? this.accentColor() : this.fgMuted())))
            Row()
              .width(6)
              .height(6)
              .borderRadius(3)
              .border({ width: 1.6, color: this.pcConnected ? this.okColor() : (this.btConnected ? '#6366F1' : (this.peerCount > 0 ? this.accentColor() : this.fgMuted())), radius: 3 })
              .backgroundColor(this.bgSurface())
          }

          Blank()

          Button({ type: ButtonType.Normal }) {
            Text('+ 添加设备')
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgBtnActive())
          }
          .height(34)
          .padding({ left: 13, right: 13 })
          .backgroundColor(this.bgBtnActive())
          .borderRadius(17)
          .onClick(() => {
            this.hapticBubble('key');
            this.showAddPcModal = true;
          })

          Button({ type: ButtonType.Normal }) {
            Image(this.darkMode ? $r('app.media.ic_sun_dark') : $r('app.media.ic_moon'))
              .width(16)
              .height(16)
          }
          .width(34)
          .height(34)
          .backgroundColor(this.bgInset())
          .borderRadius(17)
          .border({ width: 0.8, color: this.lineColor(), radius: 17 })
          .onClick(() => {
            this.toggleTheme();
          })
        }
        .width('100%')

        Column({ space: 4 }) {
          Row({ space: 8 }) {
            Text('My Computer')
              .fontSize(28)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.fgInk())
            if (this.btConnected) {
              Text('蓝牙模式 · 不可反控')
                .fontSize(10.5)
                .fontWeight(FontWeight.Bold)
                .fontColor('#4F46E5')
                .padding({ left: 7, right: 7, top: 3, bottom: 3 })
                .backgroundColor(this.darkMode ? '#23204A' : '#EEF2FF')
                .borderRadius(6)
            } else {
              Text('局域网全功能')
                .fontSize(10.5)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.accentColor())
                .padding({ left: 7, right: 7, top: 3, bottom: 3 })
                .backgroundColor(this.accentTintHex(this.darkMode ? '28' : '18'))
                .borderRadius(6)
            }
          }
          .alignItems(VerticalAlign.Center)

          Text(this.btConnected
            ? `蓝牙 SPP 已连 ${this.btDeviceName}（仅键鼠/剪贴板，不支持投屏反控）`
            : this.formatLanSubtitle())
            .fontSize(12.5)
            .fontColor(this.btConnected ? '#6366F1' : this.fgMuted())
        }
        .width('100%')
        .alignItems(HorizontalAlign.Start)
        .margin({ top: 10 })
      }
      .width('100%')
      .padding({
        left: 20,
        right: 20,
        top: this.statusBarHeightPx > 0 ? px2vp(this.statusBarHeightPx) + 12 : 44,
        bottom: 14
      })

      // Ring Alert Banner
      if (this.ringing) {
        Row() {
          Text(this.ringSilent ? '远程正在静音震动查找此设备' : '远程正在响铃查找此设备（声音 + 震动）')
            .fontSize(14)
            .fontWeight(FontWeight.Medium)
            .fontColor('#FFFFFF')
          Blank()
          Button('停止')
            .fontSize(12)
            .backgroundColor('#FFFFFF')
            .fontColor(this.signalColor())
            .height(30)
            .onClick(() => {
              this.ring.stopRing();
            })
        }
        .width('90%')
        .padding(14)
        .margin({ bottom: 12 })
        .backgroundColor(this.signalColor())
        .borderRadius(10)
      }

      // Transfer / External Share Feedback Banner
      if (this.transferBannerVisible) {
        Row({ space: 10 }) {
          Row()
            .width(3.5)
            .height(40)
            .borderRadius(2)
            .backgroundColor(this.transferBannerOk ? this.okColor() : this.signalColor())

          Image(this.transferBannerOk ? $r('app.media.ic_check_ok') : $r('app.media.ic_alert_err'))
            .width(20)
            .height(20)

          Column({ space: 2 }) {
            Row({ space: 6 }) {
              Text(this.transferBannerTitle)
                .fontSize(13.5)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.transferBannerOk ? this.okColor() : this.signalColor())
              Text(this.transferBannerTime)
                .fontSize(11)
                .fontColor(this.fgMuted())
            }
            Text(this.transferBannerDetail)
              .fontSize(12)
              .fontColor(this.fgSub())
              .maxLines(2)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
          }
          .layoutWeight(1)
          .alignItems(HorizontalAlign.Start)

          Text('知道了')
            .fontSize(12)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.fgInk())
            .padding({ left: 8, right: 8, top: 6, bottom: 6 })
            .onClick(() => {
              this.transferBannerVisible = false;
            })
        }
        .width('90%')
        .padding({ left: 12, right: 10, top: 10, bottom: 10 })
        .margin({ bottom: 12 })
        .backgroundColor(this.transferBannerOk ? this.okSoft() : this.signalSoft())
        .borderRadius(10)
        .border({ width: 0.5, color: this.transferBannerOk ? this.okBorder() : this.signalBorder() })
      }

      Scroll() {
        Column({ space: 0 }) {
          // Primary CTA Row: Form-factor aware (Phone / Tablet / HarmonyOS PC 2in1 without virtual display)
          if (this.isHarmonyPc()) {
            Row({ space: 8 }) {
              Button({ type: ButtonType.Normal }) {
                Row({ space: 6 }) {
                  Text(this.pcMirrorLoading ? '连接中...' : '远程查看电脑主屏（无虚拟屏）')
                    .fontSize(13.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgBtnActive())
                    .maxLines(1)
                }
              }
              .layoutWeight(1)
              .height(48)
              .backgroundColor(this.bgBtnActive())
              .borderRadius(10)
              .onClick(() => {
                this.openPcMirror();
              })
            }
            .width('100%')
          } else {
          Row({ space: 8 }) {
            Button({ type: ButtonType.Normal }) {
              Row({ space: 6 }) {
                Image($r('app.media.ic_touchpad_on_ink'))
                  .width(16)
                  .height(16)
                Text('触控板')
                  .fontSize(13.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgBtnActive())
                  .maxLines(1)
              }
            }
            .layoutWeight(1)
            .height(50)
            .backgroundColor(this.bgBtnActive())
            .borderRadius(10)
            .onClick(() => this.setLandscapeMode(true))

            Button({ type: ButtonType.Normal }) {
              Row({ space: 5 }) {
                Image(this.darkMode ? $r('app.media.ic_laptop_dark') : $r('app.media.ic_laptop'))
                  .width(15)
                  .height(15)
                Text(this.pcMirrorLoading ? '连接中...' : '电脑镜像')
                  .fontSize(13.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgInk())
                  .maxLines(1)
              }
            }
            .layoutWeight(1)
            .height(50)
            .backgroundColor(this.bgBtn())
            .borderRadius(12)
            .border({ width: 0.8, color: this.lineStrong(), radius: 12 })
            .onClick(() => {
              this.hapticBubble('key');
              this.openPcMirror();
            })

            if (this.isHarmonyTablet()) {
              Button({ type: ButtonType.Normal }) {
                Row({ space: 5 }) {
                  Text('扩展副屏')
                    .fontSize(13.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                    .maxLines(1)
                }
              }
              .layoutWeight(1)
              .height(50)
              .backgroundColor(this.bgBtn())
              .borderRadius(12)
              .border({ width: 0.8, color: this.lineStrong(), radius: 12 })
              .onClick(() => {
                this.hapticBubble('key');
                this.openHarmonyTabletExtendView();
              })
            } else {
              Button({ type: ButtonType.Normal }) {
                Row({ space: 5 }) {
                  Image(this.darkMode ? $r('app.media.ic_gamepad_dark') : $r('app.media.ic_gamepad'))
                    .width(15)
                    .height(15)
                  Text('手柄模式')
                    .fontSize(13.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                    .maxLines(1)
                }
              }
              .layoutWeight(1)
              .height(50)
              .backgroundColor(this.bgBtn())
              .borderRadius(12)
              .border({ width: 0.8, color: this.lineStrong(), radius: 12 })
              .onClick(() => {
                this.hapticBubble('key');
                this.setGamepadMode(true);
              })
            }
          }
          .width('100%')
          }

          // Physical Mouse Modes: 位移飞鼠 (Accel) | 空中飞鼠 (Gyro)；平板/鸿蒙电脑不提供飞鼠
          if (!this.isWideFormFactor()) {
            Row({ space: 8 }) {
              Button({ type: ButtonType.Normal }) {
                Row({ space: 6 }) {
                  Text('◎')
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.accentColor())
                  Text('位移飞鼠')
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                    .maxLines(1)
                  this.buildFlyMouseTestBadge(false)
                }
                .alignItems(VerticalAlign.Center)
              }
              .layoutWeight(1)
              .height(44)
              .backgroundColor(this.bgInset())
              .borderRadius(12)
              .border({ width: 0.8, color: this.lineColor(), radius: 12 })
              .onClick(() => {
                this.hapticBubble('key');
                this.setOpticalMouseMode(true, 'accel');
              })

              Button({ type: ButtonType.Normal }) {
                Row({ space: 6 }) {
                  Text('◈')
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.okColor())
                  Text('空中飞鼠')
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                    .maxLines(1)
                  this.buildFlyMouseTestBadge(false)
                }
                .alignItems(VerticalAlign.Center)
              }
              .layoutWeight(1)
              .height(44)
              .backgroundColor(this.bgInset())
              .borderRadius(12)
              .border({ width: 0.8, color: this.lineColor(), radius: 12 })
              .onClick(() => {
                this.hapticBubble('key');
                this.setOpticalMouseMode(true, 'gyro');
              })
            }
            .width('100%')
            .margin({ top: 10 })
          }

          // Quick Type-to-Device Row
          Row({ space: 8 }) {
            TextInput({
              text: this.pcTextInput,
              placeholder: this.connectedPcName.length > 0 && this.connectedPcName.length <= 10
                ? `发送到 ${this.connectedPcName}...`
                : '输入文字发送到当前设备...'
            })
              .layoutWeight(1)
              .height(42)
              .fontSize(13.5)
              .fontColor(this.fgInk())
              .placeholderColor(this.fgMuted())
              .backgroundColor(this.bgInput())
              .borderRadius(10)
              .border({ width: 0.8, color: this.lineColor(), radius: 10 })
              .onChange((val: string) => {
                this.pcTextInput = val;
              })
            Button({ type: ButtonType.Normal }) {
              Row({ space: 5 }) {
                Image(this.darkMode ? $r('app.media.ic_send_dark') : $r('app.media.ic_send'))
                  .width(14)
                  .height(14)
                Text('发送')
                  .fontSize(13)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgInk())
              }
            }
            .height(42)
            .padding({ left: 14, right: 14 })
            .backgroundColor(this.bgBtn())
            .borderRadius(10)
            .border({ width: 0.8, color: this.lineStrong(), radius: 10 })
            .onClick(() => {
              if (this.pcTextInput.length > 0) {
                this.server.enqueuePcCommand(JSON.stringify({ type: 'text', text: this.pcTextInput }));
                this.statusMsg = `已发送 (${this.pcTextInput.length} 字)`;
                this.showTransferFeedback(true, '文字已发送', this.pcTextInput);
                this.pcTextInput = '';
              }
            })
          }
          .width('100%')
          .margin({ top: 10, bottom: 16 })

          // Prominent Connected Device Status Banner (reflects real control-channel online state)
          Row({ space: 10 }) {
            Row()
              .width(10)
              .height(10)
              .borderRadius(5)
              .backgroundColor(this.pcConnected ? this.okColor() : (this.btConnected ? '#6366F1' : (this.peerCount > 0 ? this.signalColor() : this.fgMuted())))

            Column({ space: 2 }) {
              Text(this.pcConnected
                ? `当前已连接：${this.connectedPcName.length > 0 ? this.connectedPcName : (this.pairedPeers.length > 0 ? this.pairedPeers[this.pairedPeers.length - 1].name : 'Windows PC')}`
                : (this.btConnected
                  ? `蓝牙直连：${this.btDeviceName.length > 0 ? this.btDeviceName : 'Windows PC'}`
                  : (this.peerCount > 0
                    ? `已配对（等待连接）：${this.connectedPcName.length > 0 ? this.connectedPcName : this.pairedPeers[this.pairedPeers.length - 1].name}`
                    : '暂未连接设备')))
                .fontSize(14.5)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.fgInk())
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
              Text(this.pcConnected
                ? `${this.getPeerHostLabel(this.getActivePeer()).length > 0 ? this.getPeerHostLabel(this.getActivePeer()) + ' · ' : ''}控制通道在线${this.connectedPeerIds.length > 1 ? ` · ${this.connectedPeerIds.length} 台设备在线` : ''}`
                : (this.btConnected
                  ? '蓝牙 SPP 通道就绪 · 支持键鼠/手柄/剪贴板（不支持投屏反控与文件传输）'
                  : (this.serverRunning
                    ? (this.peerCount > 0 ? `${this.statusMsg}` : '点右上角「+ 添加设备」输入 6 位配对码')
                    : `服务未就绪 · ${this.statusMsg}`)))
                .fontSize(11.5)
                .fontColor(this.pcConnected ? this.okColor() : (this.btConnected ? '#6366F1' : this.fgMuted()))
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
            }
            .layoutWeight(1)
            .alignItems(HorizontalAlign.Start)

            Text(this.peerCount > 0 ? '切换' : '连接')
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.fgInk())
              .padding({ left: 11, right: 11, top: 6, bottom: 6 })
              .backgroundColor(this.bgBtn())
              .borderRadius(9)
              .border({ width: 0.8, color: this.lineStrong(), radius: 9 })
              .onClick(() => {
                this.hapticBubble('key');
                this.lanIp = this.detectLanIp();
                this.showAddPcModal = true;
              })
          }
          .width('100%')
          .padding({ left: 14, right: 12, top: 12, bottom: 12 })
          .backgroundColor(this.pcConnected ? (this.darkMode ? '#BF0E291E' : '#DCEAF7EF') : this.bgInset())
          .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
            colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
          })
          .borderRadius(16)
          .border({ width: 1, color: this.pcConnected ? this.okBorder() : this.lineColor(), radius: 16 })
          .shadow({ radius: 18, color: this.darkMode ? '#48000000' : '#140F172A', offsetX: 0, offsetY: 6 })
          .clip(true)
          .margin({ bottom: 14 })

          // Hairline Section 1: Clipboard Sync
          Column({ space: 10 }) {
            Row() {
              Column({ space: 2 }) {
                Row({ space: 6 }) {
                  Image(this.darkMode ? $r('app.media.ic_clipboard_dark') : $r('app.media.ic_clipboard'))
                    .width(15)
                    .height(15)
                  Text('剪贴板')
                    .fontSize(15)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                }
                Text(this.isHarmonyPc()
                  ? '电脑复制自动实时同步到本机；本机同步到电脑请点右侧「粘贴」'
                  : (this.isHarmonyTablet()
                    ? '电脑复制自动实时同步到平板；平板同步到电脑请点右侧「粘贴」'
                    : '电脑复制自动实时同步到手机；手机同步到电脑请点右侧「粘贴」'))
                  .fontSize(12)
                  .fontColor(this.fgMuted())
                  .maxLines(2)
              }.alignItems(HorizontalAlign.Start).layoutWeight(1)

              if (this.btConnected) {
                Button({ type: ButtonType.Capsule }) {
                  Text('↓ 拉取')
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                }
                .height(36)
                .padding({ left: 11, right: 11 })
                .margin({ right: 6 })
                .backgroundColor(this.bgBtn())
                .border({ width: 0.8, color: this.lineStrong(), radius: 18 })
                .onClick(() => {
                  this.hapticBubble('click');
                  this.pullPcClipboardOverBt();
                })
              }

              PasteButton({
                icon: PasteIconStyle.LINES,
                text: PasteDescription.PASTE,
                buttonType: ButtonType.Capsule
              })
                .height(36)
                .backgroundColor(this.bgBtnActive())
                .fontColor(this.fgBtnActive())
                .iconColor(this.fgBtnActive())
                .onClick((_event: ClickEvent, result: PasteButtonOnClickResult) => {
                  if (result === PasteButtonOnClickResult.SUCCESS) {
                    try {
                      const pb: pasteboard.SystemPasteboard = pasteboard.getSystemPasteboard();
                      const data: pasteboard.PasteData = pb.getDataSync();
                      const txt: string = data.getPrimaryText();
                      if (txt && txt.length > 0) {
                        this.server.pushPhoneClipboard(txt);
                        let btSent: boolean = false;
                        if (this.btConnected && this.btClient.isConnected()) {
                          const curTok: string = this.resolvePcAuthToken();
                          if (curTok.length > 0) {
                            btSent = this.btClient.sendClipboard(curTok, txt);
                          }
                        }
                        this.lastClipboard = txt;
                        this.showTransferFeedback(true, btSent && !this.pcConnected ? '已通过蓝牙推送到电脑剪贴板' : '剪贴板已推送到电脑', txt);
                      } else {
                        this.statusMsg = '当前剪贴板无纯文本内容';
                      }
                    } catch (err) {
                      this.statusMsg = `读取剪贴板失败: ${String(err)}`;
                    }
                  }
                })
            }.width('100%')

            if (this.lastClipboard.length > 0) {
              Column() {
                Text(this.lastClipboard)
                  .fontSize(12.5)
                  .fontColor(this.fgSub())
                  .maxLines(3)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
              }
              .width('100%')
              .padding(10)
              .backgroundColor(this.bgInput())
              .borderRadius(10)
              .border({ width: 0.8, color: this.lineColor(), radius: 10 })
              .alignItems(HorizontalAlign.Start)
            }
          }
          .width('100%')
          .padding(14)
          .margin({ bottom: 12 })
          .backgroundColor(this.bgInset())
          .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
            colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
          })
          .borderRadius(16)
          .border({ width: 1, color: this.lineColor(), radius: 16 })
          .shadow({ radius: 18, color: this.darkMode ? '#48000000' : '#140F172A', offsetX: 0, offsetY: 6 })
          .clip(true)

          // Hairline Section 2: Files & Photos
          Column({ space: 12 }) {
            Row() {
              Row({ space: 6 }) {
                Image(this.darkMode ? $r('app.media.ic_file_dark') : $r('app.media.ic_file'))
                  .width(15)
                  .height(15)
                Text(`文件 (${this.sharedFiles.length})`)
                  .fontSize(15)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.fgInk())
              }
              Blank()
              Text('支持其他应用「用其他应用打开」直传')
                .fontSize(11.5)
                .fontColor(this.fgMuted())
            }.width('100%')

            Row({ space: 10 }) {
              Button({ type: ButtonType.Normal }) {
                Row({ space: 6 }) {
                  Image(this.darkMode ? $r('app.media.ic_photo_dark') : $r('app.media.ic_photo'))
                    .width(15)
                    .height(15)
                  Text('发送相册')
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                }
              }
              .height(40)
              .layoutWeight(1)
              .backgroundColor(this.bgBtn())
              .borderRadius(10)
              .border({ width: 0.8, color: this.lineStrong(), radius: 10 })
              .onClick(() => {
                this.pickPhotosToPC();
              })

              Button({ type: ButtonType.Normal }) {
                Row({ space: 6 }) {
                  Image(this.darkMode ? $r('app.media.ic_file_dark') : $r('app.media.ic_file'))
                    .width(15)
                    .height(15)
                  Text('发送文件')
                    .fontSize(13)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                }
              }
              .height(40)
              .layoutWeight(1)
              .backgroundColor(this.bgBtn())
              .borderRadius(10)
              .border({ width: 0.8, color: this.lineStrong(), radius: 10 })
              .onClick(() => {
                this.pickDocsToPC();
              })
            }.width('100%')

            if (this.sharedFiles.length === 0) {
              Text('暂无文件记录，电脑发来或从其他应用打开的文件会出现在这里')
                .fontSize(12)
                .fontColor(this.fgMuted())
                .width('100%')
            } else {
              ForEach(this.sharedFiles.slice(0, 12), (item: SharedFileItem) => {
                Row({ space: 8 }) {
                  Column({ space: 2 }) {
                    Text(item.name)
                      .fontSize(13.5)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.fgInk())
                      .maxLines(1)
                      .textOverflow({ overflow: TextOverflow.Ellipsis })
                    Text(`${item.direction === 'from_pc' ? '来自电脑' : '已发往电脑'} · ${this.formatSize(item.size)}`)
                      .fontSize(11.5)
                      .fontColor(this.fgMuted())
                  }.alignItems(HorizontalAlign.Start).layoutWeight(1)

                  Button({ type: ButtonType.Normal }) {
                    Row({ space: 4 }) {
                      Image(this.darkMode ? $r('app.media.ic_export_dark') : $r('app.media.ic_export'))
                        .width(12)
                        .height(12)
                      Text('导出')
                        .fontSize(11.5)
                        .fontColor(this.fgInk())
                    }
                  }
                  .height(30)
                  .padding({ left: 10, right: 10 })
                  .backgroundColor(this.bgBtn())
                  .borderRadius(8)
                  .border({ width: 0.8, color: this.lineStrong(), radius: 8 })
                  .onClick(() => {
                    this.exportFileToSystem(item.name);
                  })

                  Button({ type: ButtonType.Normal }) {
                    Image($r('app.media.ic_trash'))
                      .width(13)
                      .height(13)
                  }
                  .height(30)
                  .width(32)
                  .backgroundColor(this.signalSoft())
                  .borderRadius(8)
                  .border({ width: 0.8, color: this.signalBorder(), radius: 8 })
                  .onClick(() => {
                    this.server.deleteLocalFile(item.name);
                  })
                }
                .width('100%')
                .padding({ top: 10, bottom: 10 })
                .border({ width: { bottom: 0.5 }, color: this.lineSubtle() })
              }, (item: SharedFileItem) => `${item.name}_${item.mtime}`)
            }
          }
          .width('100%')
          .padding(14)
          .margin({ bottom: 12 })
          .backgroundColor(this.bgInset())
          .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
            colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
          })
          .borderRadius(16)
          .border({ width: 1, color: this.lineColor(), radius: 16 })
          .shadow({ radius: 18, color: this.darkMode ? '#48000000' : '#140F172A', offsetX: 0, offsetY: 6 })
          .clip(true)

          // Hairline Section 3: Wireless Debug Mode
          Column({ space: 10 }) {
            Row() {
              Column({ space: 2 }) {
                Row({ space: 6 }) {
                  Image(this.darkMode ? $r('app.media.ic_wifi_dark') : $r('app.media.ic_wifi'))
                    .width(15)
                    .height(15)
                  Text('无线调试增强')
                    .fontSize(15)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.fgInk())
                  Text(this.geekMode ? '已生效' : '未开启')
                    .fontSize(10.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.geekMode ? '#0F766E' : this.fgMuted())
                    .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                    .backgroundColor(this.geekMode
                      ? (this.darkMode ? '#123332' : '#E6F7F5')
                      : this.bgInset())
                    .borderRadius(6)
                }
              }.alignItems(HorizontalAlign.Start).layoutWeight(1)

              Toggle({ type: ToggleType.Switch, isOn: this.geekMode })
                .selectedColor(this.bgBtnActive())
                .onChange((isOn: boolean) => {
                  this.geekMode = isOn;
                  this.server.setGeekMode(isOn);
                  this.discovery.configure(deviceInfo.marketName || this.defaultHarmonyDeviceName(), DEFAULT_HTTP_PORT, isOn);
                  this.statusMsg = isOn ? '已开启无线调试增强' : '已切回标准模式';
                })
            }
            .width('100%')

            if (this.geekMode) {
              Column({ space: 6 }) {
                Row({ space: 6 }) {
                  Circle({ width: 8, height: 8 })
                    .fill('#10B981')
                  Text('无线调试增强已生效')
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(this.okColor())
                    .layoutWeight(1)
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                Text(this.lanIp.includes('.')
                  ? `本机地址：${this.lanIp}:${DEFAULT_HTTP_PORT}`
                  : `本机端口：${DEFAULT_HTTP_PORT}（同一局域网）`)
                  .fontSize(11.5)
                  .fontColor(this.fgInk())
                  .width('100%')

                Text('请在系统「开发者选项 → 无线调试」中开启，电脑端将自动连接。')
                  .fontSize(11.5)
                  .fontColor(this.fgSub())
                  .lineHeight(17)
                  .width('100%')
              }
              .width('100%')
              .padding(12)
              .backgroundColor(this.darkMode ? '#B8102A2A' : '#CCEEFDFB')
              .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
                colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
              })
              .borderRadius(12)
              .border({ width: 1, color: this.darkMode ? '#4234D399' : '#995EEAD4', radius: 12 })
              .shadow({ radius: 18, color: this.darkMode ? '#48000000' : '#140F172A', offsetX: 0, offsetY: 6 })
              .clip(true)
            }
          }
          .width('100%')
          .padding(14)
          .margin({ bottom: 12 })
          .backgroundColor(this.bgInset())
          .backgroundBlurStyle(this.darkMode ? BlurStyle.Thin : BlurStyle.Regular, {
            colorMode: this.darkMode ? ThemeColorMode.DARK : ThemeColorMode.LIGHT
          })
          .borderRadius(16)
          .border({ width: 1, color: this.lineColor(), radius: 16 })
          .shadow({ radius: 18, color: this.darkMode ? '#48000000' : '#140F172A', offsetX: 0, offsetY: 6 })
          .clip(true)
        }
        .padding({
          left: 20,
          right: 20,
          bottom: this.navBarHeightPx > 0 ? px2vp(this.navBarHeightPx) + 24 : 32
        })
      }
      .layoutWeight(1)
    }
    .width('100%')
    .height('100%')
    .backgroundColor(this.bgSurface())
    .linearGradient({
      angle: this.bgAngle,
      colors: this.darkMode
        ? [[this.accentTintHex('26'), 0.0], ['#0C0E13', 0.36], ['#101319', 0.72], ['#090B0E', 1.0]]
        : [[this.accentTintHex('14'), 0.0], ['#F5F7FA', 0.34], ['#EEF1F6', 0.72], ['#E8ECF2', 1.0]]
    })
    }
  }
}
