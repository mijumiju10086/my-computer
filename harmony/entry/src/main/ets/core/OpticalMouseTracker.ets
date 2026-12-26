import { camera } from '@kit.CameraKit';
import { image } from '@kit.ImageKit';
import { common } from '@kit.AbilityKit';
import { sensor } from '@kit.SensorServiceKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const TAG: string = 'OpticalMouseTracker';
const DOMAIN: number = 0x0000;

export type OpticalTorchMode = 'off' | 'auto' | 'on';

export interface OpticalMouseTelemetry {
  running: boolean;
  fps: number;
  meanLuma: number;
  textureScore: number;
  torchActive: boolean;
  torchMode: OpticalTorchMode;
  trackingOk: boolean;
  statusText: string;
  lastDx: number;
  lastDy: number;
}

/**
 * Rear-camera physical optical mouse tracker.
 * Reads YUV_Y luminance planes from an ImageReceiver attached to a low-resolution
 * rear-camera preview stream, computes sub-pixel 2D block-matching optical flow
 * (coarse-to-fine SAD + parabolic refinement), and emits desktop-relative (dx, dy)
 * deltas in real time. No frames are ever saved or transmitted.
 */
export class OpticalMouseTracker {
  private readonly GRID: number = 48;
  private readonly MARGIN: number = 12; // inner 24x24 template, search range [-10..10]
  private readonly MAX_SHIFT: number = 10;

  private cameraManager: camera.CameraManager | null = null;
  private cameraInput: camera.CameraInput | null = null;
  private previewOutput: camera.PreviewOutput | null = null;
  private session: camera.VideoSession | camera.PhotoSession | null = null;
  private receiver: image.ImageReceiver | null = null;

  private running: boolean = false;
  private startSeq: number = 0;
  private lifecycleTail: Promise<void> = Promise.resolve();
  private processing: boolean = false;
  private paused: boolean = false;
  private hasPrev: boolean = false;
  private prevGrid: Int16Array = new Int16Array(48 * 48);
  private currGrid: Int16Array = new Int16Array(48 * 48);
  private prevMeanLuma: number = -1;

  private sensorOrientation: number = 90;
  private torchMode: OpticalTorchMode = 'off'; // Default OFF per raised-camera-bump side-light design
  private torchActive: boolean = false;
  private darkStreak: number = 0;
  private overexposeStreak: number = 0;
  private lastTorchToggleMs: number = 0;

  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;
  private accDx: number = 0;
  private accDy: number = 0;

  private frameCount: number = 0;
  private fpsWindowStart: number = 0;
  private currentFps: number = 0;
  private lastTelemetryMs: number = 0;
  private lastDiagLogMs: number = 0;
  private loggedFirstFrame: boolean = false;
  private rawGrid: Uint8Array = new Uint8Array(48 * 48);

  // IMU physical motion gate + 2-frame optical flow consistency filter
  private imuGateActive: boolean = false;
  private lastImuMotionMs: number = 0;
  private imuAccelCb: ((d: sensor.LinearAccelerometerResponse) => void) | null = null;
  private imuGyroCb: ((d: sensor.GyroscopeResponse) => void) | null = null;
  private prevFlowDx: number = 0;
  private prevFlowDy: number = 0;
  private hasPrevFlow: boolean = false;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: OpticalMouseTelemetry) => void) | null = null;

  public setCallbacks(
    onDelta: (dx: number, dy: number) => void,
    onTelemetry: (t: OpticalMouseTelemetry) => void
  ): void {
    this.onDelta = onDelta;
    this.onTelemetry = onTelemetry;
  }

  public setDpiScale(scale: number): void {
    this.dpiScale = Math.max(0.4, Math.min(3.0, scale));
  }

  public setPaused(p: boolean): void {
    this.paused = p;
    if (p) {
      this.hasPrev = false;
      this.hasPrevFlow = false;
      this.prevMeanLuma = -1;
      this.accDx = 0;
      this.accDy = 0;
    }
  }

  public setInvertAxes(inv: boolean): void {
    this.invertAxes = inv;
  }

  public getTorchMode(): OpticalTorchMode {
    return this.torchMode;
  }

  public setTorchMode(mode: OpticalTorchMode): void {
    this.torchMode = mode;
    this.darkStreak = 0;
    this.overexposeStreak = 0;
    if (mode === 'off') {
      this.applyTorchHardware(false);
    } else if (mode === 'on') {
      this.applyTorchHardware(true);
    } else {
      // 'auto': start off and let luminance/texture monitor decide
      this.applyTorchHardware(false);
    }
  }

  public isRunning(): boolean {
    return this.running;
  }

  public async start(ctx: common.UIAbilityContext): Promise<string> {
    if (this.running) {
      return '';
    }
    const mySeq: number = ++this.startSeq;
    const prevOp: Promise<void> = this.lifecycleTail;
    let resolveOp: () => void = () => {};
    const myOp: Promise<void> = new Promise<void>((resolve) => {
      resolveOp = resolve;
    });
    this.lifecycleTail = myOp;

    let localReceiver: image.ImageReceiver | null = null;
    let localInput: camera.CameraInput | null = null;
    let localPreview: camera.PreviewOutput | null = null;
    let localSession: camera.VideoSession | camera.PhotoSession | null = null;
    try {
      // Serialize against any earlier in-flight start() or stop() so camera hardware is never opened concurrently
      try {
        await prevOp;
      } catch (_e) {
      }
      if (mySeq !== this.startSeq || this.running) {
        return '';
      }

      const localMgr: camera.CameraManager = camera.getCameraManager(ctx);
      const cameras: Array<camera.CameraDevice> = localMgr.getSupportedCameras();
      if (!cameras || cameras.length === 0) {
        return '未检测到可用摄像头';
      }

      // Prefer rear default/wide camera (largest aperture for desk side-light)
      let chosen: camera.CameraDevice | null = null;
      for (let i = 0; i < cameras.length; i++) {
        const c: camera.CameraDevice = cameras[i];
        if (c.cameraPosition === camera.CameraPosition.CAMERA_POSITION_BACK) {
          if (!chosen || c.cameraType === camera.CameraType.CAMERA_TYPE_WIDE_ANGLE ||
            c.cameraType === camera.CameraType.CAMERA_TYPE_DEFAULT) {
            chosen = c;
            if (c.cameraType === camera.CameraType.CAMERA_TYPE_DEFAULT) {
              break;
            }
          }
        }
      }
      if (!chosen) {
        chosen = cameras[0];
      }
      const orient: number = chosen.cameraOrientation ? chosen.cameraOrientation : 90;

      // Pick NORMAL_VIDEO if supported (better continuous preview FPS + steady flash/torch), else NORMAL_PHOTO
      const modes: Array<camera.SceneMode> = localMgr.getSupportedSceneModes(chosen);
      let sceneMode: camera.SceneMode = camera.SceneMode.NORMAL_PHOTO;
      for (let i = 0; i < modes.length; i++) {
        if (modes[i] === camera.SceneMode.NORMAL_VIDEO) {
          sceneMode = camera.SceneMode.NORMAL_VIDEO;
          break;
        }
      }

      const cap: camera.CameraOutputCapability = localMgr.getSupportedOutputCapability(chosen, sceneMode);
      const profiles: Array<camera.Profile> = cap.previewProfiles || [];
      if (profiles.length === 0) {
        return '摄像头无可用预览流配置';
      }

      // Select smallest YUV_420_SP profile with width >= 320 for <1.5ms optical-flow latency
      let chosenProfile: camera.Profile | null = null;
      let bestArea: number = 999999999;
      for (let i = 0; i < profiles.length; i++) {
        const p: camera.Profile = profiles[i];
        if (p.format !== camera.CameraFormat.CAMERA_FORMAT_YUV_420_SP) {
          continue;
        }
        const area: number = p.size.width * p.size.height;
        if (p.size.width >= 320 && p.size.height >= 240 && area < bestArea) {
          bestArea = area;
          chosenProfile = p;
        }
      }
      if (!chosenProfile) {
        // Fallback: smallest profile of any size
        for (let i = 0; i < profiles.length; i++) {
          const p: camera.Profile = profiles[i];
          const area: number = p.size.width * p.size.height;
          if (area < bestArea) {
            bestArea = area;
            chosenProfile = p;
          }
        }
      }
      if (!chosenProfile) {
        return '无法匹配摄像头预览分辨率';
      }

      const imgSize: image.Size = { width: chosenProfile.size.width, height: chosenProfile.size.height };
      localReceiver = image.createImageReceiver(imgSize, image.ImageFormat.JPEG, 4);
      const surfaceId: string = await localReceiver.getReceivingSurfaceId();
      if (mySeq !== this.startSeq) {
        await this.releaseLocalCamera(localSession, localInput, localPreview, localReceiver);
        return '';
      }

      localInput = localMgr.createCameraInput(chosen);
      await localInput.open();
      if (mySeq !== this.startSeq) {
        await this.releaseLocalCamera(localSession, localInput, localPreview, localReceiver);
        return '';
      }

      localPreview = localMgr.createPreviewOutput(chosenProfile, surfaceId);
      if (sceneMode === camera.SceneMode.NORMAL_VIDEO) {
        localSession = localMgr.createSession<camera.VideoSession>(camera.SceneMode.NORMAL_VIDEO);
      } else {
        localSession = localMgr.createSession<camera.PhotoSession>(camera.SceneMode.NORMAL_PHOTO);
      }

      localSession.beginConfig();
      localSession.addInput(localInput);
      localSession.addOutput(localPreview);
      await localSession.commitConfig();
      if (mySeq !== this.startSeq) {
        await this.releaseLocalCamera(localSession, localInput, localPreview, localReceiver);
        return '';
      }

      // Lock/stabilize focus if supported so AF hunting doesn't cause cursor drift
      try {
        if (localSession.isFocusModeSupported(camera.FocusMode.FOCUS_MODE_MANUAL)) {
          localSession.setFocusMode(camera.FocusMode.FOCUS_MODE_MANUAL);
        } else if (localSession.isFocusModeSupported(camera.FocusMode.FOCUS_MODE_LOCKED)) {
          localSession.setFocusMode(camera.FocusMode.FOCUS_MODE_LOCKED);
        }
      } catch (_e) {
      }

      await localSession.start();
      if (mySeq !== this.startSeq) {
        await this.releaseLocalCamera(localSession, localInput, localPreview, localReceiver);
        return '';
      }

      // Commit local resources to instance ONLY after all awaits pass mySeq === this.startSeq
      this.cameraManager = localMgr;
      this.receiver = localReceiver;
      this.cameraInput = localInput;
      this.previewOutput = localPreview;
      this.session = localSession;
      this.sensorOrientation = orient;
      this.hasPrev = false;
      this.hasPrevFlow = false;
      this.prevMeanLuma = -1;
      this.accDx = 0;
      this.accDy = 0;
      this.frameCount = 0;
      this.fpsWindowStart = Date.now();
      this.currentFps = 0;
      this.darkStreak = 0;
      this.overexposeStreak = 0;
      this.loggedFirstFrame = false;
      this.processing = false;

      this.receiver.on('imageArrival', () => {
        this.handleImageArrival();
      });
      this.running = true;

      // Start lightweight IMU motion gate (50Hz) to eliminate stationary optical drift
      this.startImuMotionGate();

      // Apply initial torch preference (default OFF)
      this.setTorchMode(this.torchMode);

      hilog.info(DOMAIN, TAG, 'Started optical mouse: %{public}dx%{public}d orient=%{public}d',
        chosenProfile.size.width, chosenProfile.size.height, this.sensorOrientation);
      return '';
    } catch (e) {
      hilog.error(DOMAIN, TAG, 'Failed to start optical mouse: %{public}s', JSON.stringify(e));
      if (localSession !== null && this.session === localSession) {
        this.running = false;
        this.stopImuMotionGate();
        this.session = null;
        this.cameraInput = null;
        this.previewOutput = null;
        this.receiver = null;
        this.cameraManager = null;
      }
      await this.releaseLocalCamera(localSession, localInput, localPreview, localReceiver);
      return `摄像头启动失败: ${JSON.stringify(e)}`;
    } finally {
      resolveOp();
    }
  }

  private async releaseLocalCamera(
    sess: camera.VideoSession | camera.PhotoSession | null,
    inp: camera.CameraInput | null,
    prev: camera.PreviewOutput | null,
    recv: image.ImageReceiver | null
  ): Promise<void> {
    if (recv) {
      try {
        recv.off('imageArrival');
      } catch (_e) {
      }
    }
    if (sess) {
      try {
        await sess.stop();
      } catch (_e) {
      }
      try {
        await sess.release();
      } catch (_e) {
      }
    }
    if (inp) {
      try {
        await inp.close();
      } catch (_e) {
      }
    }
    if (prev) {
      try {
        await prev.release();
      } catch (_e) {
      }
    }
    if (recv) {
      try {
        await recv.release();
      } catch (_e) {
      }
    }
  }

  public async stop(): Promise<void> {
    this.startSeq++;
    this.running = false;
    this.processing = false;
    this.hasPrev = false;
    this.hasPrevFlow = false;
    this.prevFlowDx = 0;
    this.prevFlowDy = 0;
    this.prevMeanLuma = -1;
    this.darkStreak = 0;
    this.overexposeStreak = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.stopImuMotionGate();

    try {
      this.applyTorchHardware(false);
    } catch (_e) {
    }

    const sess = this.session;
    const inp = this.cameraInput;
    const prev = this.previewOutput;
    const recv = this.receiver;
    this.session = null;
    this.cameraInput = null;
    this.previewOutput = null;
    this.receiver = null;
    this.cameraManager = null;

    const prevOp: Promise<void> = this.lifecycleTail;
    let resolveOp: () => void = () => {};
    const myOp: Promise<void> = new Promise<void>((resolve) => {
      resolveOp = resolve;
    });
    this.lifecycleTail = myOp;

    try {
      try {
        await prevOp;
      } catch (_e) {
      }
      await this.releaseLocalCamera(sess, inp, prev, recv);
    } finally {
      resolveOp();
    }
  }

  private startImuMotionGate(): void {
    this.stopImuMotionGate();
    this.lastImuMotionMs = Date.now();
    try {
      this.imuAccelCb = (d: sensor.LinearAccelerometerResponse) => {
        const mag: number = Math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z);
        if (mag > 0.24) {
          this.lastImuMotionMs = Date.now();
        }
      };
      sensor.on(sensor.SensorId.LINEAR_ACCELEROMETER, this.imuAccelCb, { interval: 20000000 });
      this.imuGateActive = true;
    } catch (_e) {
      this.imuAccelCb = null;
    }
    try {
      this.imuGyroCb = (d: sensor.GyroscopeResponse) => {
        const mag: number = Math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z);
        if (mag > 0.08) {
          this.lastImuMotionMs = Date.now();
        }
      };
      sensor.on(sensor.SensorId.GYROSCOPE, this.imuGyroCb, { interval: 20000000 });
      this.imuGateActive = true;
    } catch (_e) {
      this.imuGyroCb = null;
    }
  }

  private stopImuMotionGate(): void {
    this.imuGateActive = false;
    if (this.imuAccelCb) {
      try {
        sensor.off(sensor.SensorId.LINEAR_ACCELEROMETER, this.imuAccelCb);
      } catch (_e) {
      }
      this.imuAccelCb = null;
    }
    if (this.imuGyroCb) {
      try {
        sensor.off(sensor.SensorId.GYROSCOPE, this.imuGyroCb);
      } catch (_e) {
      }
      this.imuGyroCb = null;
    }
  }

  private applyTorchHardware(on: boolean): void {
    let applied: boolean = false;
    if (this.session) {
      try {
        const targetFlash: camera.FlashMode = on
          ? camera.FlashMode.FLASH_MODE_ALWAYS_OPEN
          : camera.FlashMode.FLASH_MODE_CLOSE;
        if (this.session.hasFlash() && this.session.isFlashModeSupported(targetFlash)) {
          this.session.setFlashMode(targetFlash);
          applied = true;
        }
      } catch (_e) {
      }
    }
    if (!applied && this.cameraManager) {
      try {
        if (this.cameraManager.isTorchSupported()) {
          const targetTorch: camera.TorchMode = on ? camera.TorchMode.ON : camera.TorchMode.OFF;
          if (this.cameraManager.isTorchModeSupported(targetTorch)) {
            this.cameraManager.setTorchMode(targetTorch);
            applied = true;
          }
        }
      } catch (_e) {
      }
    }
    this.torchActive = on && applied;
    this.lastTorchToggleMs = Date.now();
  }

  private handleImageArrival(): void {
    if (!this.running || this.processing || !this.receiver) {
      return;
    }
    const seq: number = this.startSeq;
    const recv: image.ImageReceiver = this.receiver;
    this.processing = true;
    recv.readNextImage().then(async (img: image.Image) => {
      try {
        if (!this.running || seq !== this.startSeq || !img) {
          return;
        }
        // On HarmonyOS NEXT, ImageReceiver created with ImageFormat.JPEG delivers raw
        // YUV_420_SP preview frames inside ComponentType.JPEG (first rowStride*height bytes = Y plane).
        // Try ComponentType.JPEG first, then fall back to ComponentType.YUV_Y.
        let comp: image.Component | null = null;
        try {
          comp = await img.getComponent(image.ComponentType.JPEG);
        } catch (_e1) {
          comp = await img.getComponent(image.ComponentType.YUV_Y);
        }
        if (!comp || !comp.byteBuffer) {
          return;
        }
        const w: number = img.size.width;
        const h: number = img.size.height;
        if (w < 64 || h < 64) {
          return;
        }
        if (!this.loggedFirstFrame) {
          this.loggedFirstFrame = true;
          hilog.info(DOMAIN, TAG, 'First frame OK: %{public}dx%{public}d rowStride=%{public}d pixelStride=%{public}d bytes=%{public}d',
            w, h, comp.rowStride, comp.pixelStride, comp.byteBuffer.byteLength);
        }
        if (!this.running || seq !== this.startSeq) {
          return;
        }
        this.processLumaFrame(new Uint8Array(comp.byteBuffer), w, h, comp.rowStride, comp.pixelStride);
      } catch (_e) {
      } finally {
        try {
          if (img) {
            await img.release();
          }
        } catch (_e2) {
        }
        if (seq === this.startSeq) {
          this.processing = false;
        }
      }
    }).catch(() => {
      if (seq === this.startSeq) {
        this.processing = false;
      }
    });
  }

  private processLumaFrame(
    yData: Uint8Array,
    width: number,
    height: number,
    rowStride: number,
    pixelStride: number
  ): void {
    const now: number = Date.now();
    this.frameCount++;
    if (now - this.fpsWindowStart >= 1000) {
      this.currentFps = Math.round((this.frameCount * 1000) / Math.max(1, now - this.fpsWindowStart));
      this.frameCount = 0;
      this.fpsWindowStart = now;
    }

    const G: number = this.GRID;
    const stride: number = rowStride >= width ? rowStride : width;
    const pStride: number = pixelStride >= 1 ? pixelStride : 1;

    // Sample center 50% square crop (minimizes lens barrel distortion at edges)
    const cropSize: number = Math.min(width, height) >> 1;
    const startX: number = (width - cropSize) >> 1;
    const startY: number = (height - cropSize) >> 1;
    const step: number = cropSize / G;

    let lumaSum: number = 0;
    let minVal: number = 255;
    let maxVal: number = 0;
    const bufLen: number = yData.length;
    for (let gy = 0; gy < G; gy++) {
      const sy: number = startY + Math.floor(gy * step);
      const rowOff: number = sy * stride;
      const dstOff: number = gy * G;
      for (let gx = 0; gx < G; gx++) {
        const sx: number = startX + Math.floor(gx * step);
        const idx: number = rowOff + sx * pStride;
        const v: number = idx < bufLen ? yData[idx] : 0;
        this.rawGrid[dstOff + gx] = v;
        lumaSum += v;
        if (v < minVal) {
          minVal = v;
        }
        if (v > maxVal) {
          maxVal = v;
        }
      }
    }
    const meanLuma: number = lumaSum / (G * G);
    const span: number = maxVal - minVal;

    // High-pass spatial filter (subtract 5x5 local box mean) to remove smooth side-light
    // illumination gradients caused by the raised camera bump and eliminate auto-exposure drift.
    let hpEnergy: number = 0;
    for (let gy = 0; gy < G; gy++) {
      const y0: number = gy >= 2 ? gy - 2 : 0;
      const y1: number = gy + 2 < G ? gy + 2 : G - 1;
      for (let gx = 0; gx < G; gx++) {
        const x0: number = gx >= 2 ? gx - 2 : 0;
        const x1: number = gx + 2 < G ? gx + 2 : G - 1;
        let sum: number = 0;
        let cnt: number = 0;
        for (let yy = y0; yy <= y1; yy++) {
          const rOff: number = yy * G;
          for (let xx = x0; xx <= x1; xx++) {
            sum += this.rawGrid[rOff + xx];
            cnt++;
          }
        }
        // Scale by 8x to preserve sub-integer micro-texture precision in Int16Array
        const hp: number = this.rawGrid[gy * G + gx] * 8 - Math.round((sum * 8) / cnt);
        this.currGrid[gy * G + gx] = hp;
        hpEnergy += hp < 0 ? -hp : hp;
      }
    }
    const meanHp: number = hpEnergy / (G * G * 8.0);

    // Compute mean neighbor gradient on RAW luma for telemetry
    let gradSum: number = 0;
    for (let gy = 1; gy < G - 1; gy += 2) {
      const off: number = gy * G;
      for (let gx = 1; gx < G - 1; gx += 2) {
        const c: number = this.rawGrid[off + gx];
        gradSum += Math.abs(c - this.rawGrid[off + gx + 1]) + Math.abs(c - this.rawGrid[off + G + gx]);
      }
    }
    const sampleCount: number = ((G - 2) >> 1) * ((G - 2) >> 1) * 2;
    const textureScore: number = gradSum / Math.max(1, sampleCount);

    // Auto-torch state machine (with hysteresis & overexposure protection)
    if (this.torchMode === 'auto' && now - this.lastTorchToggleMs > 1800) {
      if (!this.torchActive) {
        if (meanLuma < 14 || span < 4) {
          this.darkStreak++;
          if (this.darkStreak >= 8) {
            this.darkStreak = 0;
            this.applyTorchHardware(true);
          }
        } else {
          this.darkStreak = 0;
        }
      } else {
        if (meanLuma > 240 && span < 6) {
          this.overexposeStreak++;
          if (this.overexposeStreak >= 8) {
            this.overexposeStreak = 0;
            this.applyTorchHardware(false);
          }
        } else {
          this.overexposeStreak = 0;
        }
      }
    }

    let sendX: number = 0;
    let sendY: number = 0;
    let trackingOk: boolean = false;
    let statusText: string = '追踪中';
    let lastConf: number = 0;

    // Guard against sudden brightness jumps (e.g. placing phone down / lifting up / toggling torch)
    const lumaJump: boolean = this.prevMeanLuma >= 0 && Math.abs(meanLuma - this.prevMeanLuma) > 18;
    this.prevMeanLuma = meanLuma;

    const imuMoving: boolean = !this.imuGateActive || (now - this.lastImuMotionMs <= 140);

    if (this.paused) {
      statusText = '已暂停';
      this.hasPrevFlow = false;
    } else if (lumaJump) {
      statusText = '光线稳定中';
      this.hasPrev = false;
      this.hasPrevFlow = false;
      this.accDx = 0;
      this.accDy = 0;
    } else if (!imuMoving) {
      trackingOk = true;
      statusText = '静止锁定 (IMU)';
      this.hasPrevFlow = false;
      this.accDx = 0;
      this.accDy = 0;
    } else if (span < 8 || meanHp < 0.35) {
      statusText = meanLuma < 12 ? '画面过暗（可开补光）' : '失焦/纹理不足';
      this.hasPrev = false;
      this.hasPrevFlow = false;
    } else if (this.hasPrev) {
      const flow: number[] = this.estimateOpticalFlow();
      const flowX: number = flow[0];
      const flowY: number = flow[1];
      const confidence: number = flow[2];
      const zeroGain: number = flow[3]; // (sad0 - fineSad) / sad0
      lastConf = zeroGain;

      // Strict optical-flow quality gate (prevents out-of-focus noise wandering!)
      if (confidence >= 0.14 && zeroGain >= 0.18) {
        trackingOk = true;
        let phoneDx: number = 0;
        let phoneDy: number = 0;
        if (this.sensorOrientation === 90) {
          phoneDx = flowY;
          phoneDy = -flowX;
        } else if (this.sensorOrientation === 270) {
          phoneDx = -flowY;
          phoneDy = flowX;
        } else if (this.sensorOrientation === 180) {
          phoneDx = flowX;
          phoneDy = flowY;
        } else {
          phoneDx = -flowX;
          phoneDy = -flowY;
        }
        if (this.invertAxes) {
          phoneDx = -phoneDx;
          phoneDy = -phoneDy;
        }

        const mag: number = Math.sqrt(phoneDx * phoneDx + phoneDy * phoneDy);
        if (mag >= 0.25 && mag <= 5.5) {
          // 2-frame directional agreement: reject sudden random 1-frame noise spikes (>120 deg flip)
          let consistent: boolean = true;
          if (this.hasPrevFlow) {
            const pMag: number = Math.sqrt(this.prevFlowDx * this.prevFlowDx + this.prevFlowDy * this.prevFlowDy);
            if (pMag > 0.6) {
              const cosAngle: number = (phoneDx * this.prevFlowDx + phoneDy * this.prevFlowDy) / (mag * pMag);
              if (cosAngle < -0.5) {
                consistent = false;
              }
            }
          }
          if (consistent) {
            const smX: number = this.hasPrevFlow ? (phoneDx * 0.65 + this.prevFlowDx * 0.35) : phoneDx;
            const smY: number = this.hasPrevFlow ? (phoneDy * 0.65 + this.prevFlowDy * 0.35) : phoneDy;
            this.prevFlowDx = smX;
            this.prevFlowDy = smY;
            this.hasPrevFlow = true;

            const accel: number = mag > 3.0 ? 1.35 : (mag > 1.2 ? 1.1 : 0.85);
            const gain: number = 8.0 * this.dpiScale * accel;
            this.accDx += smX * gain;
            this.accDy += smY * gain;

            sendX = Math.round(this.accDx);
            sendY = Math.round(this.accDy);
            this.accDx -= sendX;
            this.accDy -= sendY;

            if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
              this.onDelta(sendX, sendY);
            }
          } else {
            this.prevFlowDx = phoneDx;
            this.prevFlowDy = phoneDy;
            this.hasPrevFlow = true;
          }
        } else {
          this.hasPrevFlow = false;
        }
      } else {
        statusText = '纹理失焦 · 已过滤噪点';
        this.hasPrevFlow = false;
      }
    }

    // Swap grids (zero allocation)
    const tmp: Int16Array = this.prevGrid;
    this.prevGrid = this.currGrid;
    this.currGrid = tmp;
    this.hasPrev = !this.paused && !lumaJump && span >= 8 && meanHp >= 0.35;

    if (now - this.lastDiagLogMs >= 2000) {
      this.lastDiagLogMs = now;
      hilog.info(DOMAIN, TAG, 'Diag: luma=%{public}d span=%{public}d hp=%{public}s zGain=%{public}s dx=%{public}d dy=%{public}d fps=%{public}d',
        Math.round(meanLuma), span, meanHp.toFixed(2), lastConf.toFixed(3), sendX, sendY, this.currentFps);
    }

    if (this.onTelemetry && now - this.lastTelemetryMs >= 160) {
      this.lastTelemetryMs = now;
      this.onTelemetry({
        running: this.running,
        fps: this.currentFps,
        meanLuma: Math.round(meanLuma),
        textureScore: Math.round(textureScore * 10) / 10,
        torchActive: this.torchActive,
        torchMode: this.torchMode,
        trackingOk: trackingOk,
        statusText: statusText,
        lastDx: sendX,
        lastDy: sendY
      });
    }
  }

  /**
   * Coarse-to-fine 2D block matching (SAD) with parabolic sub-pixel refinement.
   * Returns [shiftX, shiftY, confidence(0..1)].
   */
  private estimateOpticalFlow(): number[] {
    const G: number = this.GRID;
    const M: number = this.MARGIN;
    const R: number = this.MAX_SHIFT;

    // 1. Coarse search (step 2 in shift & step 2 in template)
    let bestDx: number = 0;
    let bestDy: number = 0;
    let bestSad: number = 2147483647;

    for (let dy = -R; dy <= R; dy += 2) {
      for (let dx = -R; dx <= R; dx += 2) {
        let sad: number = 0;
        for (let y = M; y < G - M; y += 2) {
          const pRow: number = y * G;
          const cRow: number = (y + dy) * G + dx;
          for (let x = M; x < G - M; x += 2) {
            const d: number = this.prevGrid[pRow + x] - this.currGrid[cRow + x];
            sad += d < 0 ? -d : d;
          }
        }
        if (sad < bestSad) {
          bestSad = sad;
          bestDx = dx;
          bestDy = dy;
        }
      }
    }

    // 2. Fine search around coarse optimum (step 1 in shift & step 1 in template)
    let fineDx: number = bestDx;
    let fineDy: number = bestDy;
    let fineSad: number = 2147483647;
    let maxSad: number = 0;

    const minY: number = Math.max(-R, bestDy - 2);
    const maxY: number = Math.min(R, bestDy + 2);
    const minX: number = Math.max(-R, bestDx - 2);
    const maxX: number = Math.min(R, bestDx + 2);

    for (let dy = minY; dy <= maxY; dy++) {
      for (let dx = minX; dx <= maxX; dx++) {
        const sad: number = this.computeFullSad(dx, dy);
        if (sad < fineSad) {
          fineSad = sad;
          fineDx = dx;
          fineDy = dy;
        }
        if (sad > maxSad) {
          maxSad = sad;
        }
      }
    }

    // 3. Parabolic sub-pixel interpolation
    let subDx: number = fineDx;
    let subDy: number = fineDy;
    if (fineDx > -R && fineDx < R) {
      const sL: number = this.computeFullSad(fineDx - 1, fineDy);
      const sR: number = this.computeFullSad(fineDx + 1, fineDy);
      const denom: number = 2 * (sL - 2 * fineSad + sR);
      if (Math.abs(denom) > 1e-3) {
        const delta: number = (sL - sR) / denom;
        if (delta > -0.5 && delta < 0.5) {
          subDx += delta;
        }
      }
    }
    if (fineDy > -R && fineDy < R) {
      const sU: number = this.computeFullSad(fineDx, fineDy - 1);
      const sD: number = this.computeFullSad(fineDx, fineDy + 1);
      const denom: number = 2 * (sU - 2 * fineSad + sD);
      if (Math.abs(denom) > 1e-3) {
        const delta: number = (sU - sD) / denom;
        if (delta > -0.5 && delta < 0.5) {
          subDy += delta;
        }
      }
    }

    // Confidence: sharpness of minimum vs local neighborhood, plus zero-shift improvement ratio
    const sad0: number = this.computeFullSad(0, 0);
    const confidence: number = maxSad > 0 ? (maxSad - fineSad) / maxSad : 0;
    const zeroGain: number = sad0 > 0 ? (sad0 - fineSad) / sad0 : 0;
    return [subDx, subDy, confidence, zeroGain];
  }

  private computeFullSad(dx: number, dy: number): number {
    const G: number = this.GRID;
    const M: number = this.MARGIN;
    let sad: number = 0;
    for (let y = M; y < G - M; y++) {
      const pRow: number = y * G;
      const cRow: number = (y + dy) * G + dx;
      for (let x = M; x < G - M; x++) {
        const d: number = this.prevGrid[pRow + x] - this.currGrid[cRow + x];
        sad += d < 0 ? -d : d;
      }
    }
    return sad;
  }
}
