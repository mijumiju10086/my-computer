import { sensor } from '@kit.SensorServiceKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const TAG: string = 'ImuMouseTracker';
const DOMAIN: number = 0x0000;

export interface ImuMouseTelemetry {
  running: boolean;
  calibrating: boolean;
  calibProgress: number; // 0..100
  hz: number;
  statusText: string;
  metricText: string;
  trackingOk: boolean;
  lastDx: number;
  lastDy: number;
}

/**
 * Mode 1: Flat-on-desk Linear Accelerometer Mouse.
 * 1) Prompts user to rest phone still on desk (~0.6s / 60 samples) to lock exact zero-bias & noise floor.
 * 2) Integrates bias-corrected horizontal acceleration (ax, ay) -> velocity (vx, vy) -> cursor (dx, dy).
 * 3) Applies ZUPT (Zero-Velocity Update) + gentle damping + adaptive bias tracking when stationary.
 */
export class AccelMouseTracker {
  private readonly CALIB_SAMPLES: number = 60;
  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;

  private calibrating: boolean = true;
  private calibCount: number = 0;
  private calibSumX: number = 0;
  private calibSumY: number = 0;
  private calibMinX: number = 999;
  private calibMaxX: number = -999;
  private calibMinY: number = 999;
  private calibMaxY: number = -999;

  private biasX: number = 0;
  private biasY: number = 0;
  private noiseFloor: number = 0.08;

  private vx: number = 0;
  private vy: number = 0;
  private accDx: number = 0;
  private accDy: number = 0;
  private stillFrames: number = 0;
  private lastTsNs: number = 0;

  private sampleCount: number = 0;
  private hzWindowStart: number = 0;
  private currentHz: number = 0;
  private lastTelemetryMs: number = 0;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: ImuMouseTelemetry) => void) | null = null;
  private boundCallback: ((data: sensor.LinearAccelerometerResponse) => void) | null = null;

  public setCallbacks(
    onDelta: (dx: number, dy: number) => void,
    onTelemetry: (t: ImuMouseTelemetry) => void
  ): void {
    this.onDelta = onDelta;
    this.onTelemetry = onTelemetry;
  }

  public setDpiScale(scale: number): void {
    this.dpiScale = Math.max(0.4, Math.min(3.0, scale));
  }

  public setInvertAxes(inv: boolean): void {
    this.invertAxes = inv;
  }

  public setPaused(p: boolean): void {
    this.paused = p;
    if (p) {
      this.vx = 0;
      this.vy = 0;
      this.accDx = 0;
      this.accDy = 0;
    }
  }

  public recalibrate(): void {
    this.calibrating = true;
    this.calibCount = 0;
    this.calibSumX = 0;
    this.calibSumY = 0;
    this.calibMinX = 999;
    this.calibMaxX = -999;
    this.calibMinY = 999;
    this.calibMaxY = -999;
    this.vx = 0;
    this.vy = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.stillFrames = 0;
    this.emitTelemetry('请静放桌面 1 秒校准零偏...', '校准 0%', false, 0, 0, true);
  }

  public start(): string {
    if (this.running) {
      return '';
    }
    this.recalibrate();
    this.lastTsNs = 0;
    this.sampleCount = 0;
    this.hzWindowStart = Date.now();
    this.currentHz = 0;

    this.boundCallback = (data: sensor.LinearAccelerometerResponse) => {
      this.onSample(data);
    };

    try {
      sensor.on(sensor.SensorId.LINEAR_ACCELEROMETER, this.boundCallback, { interval: 10000000 });
      this.running = true;
      hilog.info(DOMAIN, TAG, 'AccelMouseTracker started (LINEAR_ACCELEROMETER 100Hz)');
      return '';
    } catch (e) {
      this.boundCallback = null;
      hilog.error(DOMAIN, TAG, 'AccelMouseTracker failed: %{public}s', JSON.stringify(e));
      return `线性加速度传感器启动失败: ${JSON.stringify(e)}`;
    }
  }

  public stop(): void {
    if (!this.running) {
      return;
    }
    this.running = false;
    try {
      if (this.boundCallback) {
        sensor.off(sensor.SensorId.LINEAR_ACCELEROMETER, this.boundCallback);
      } else {
        sensor.off(sensor.SensorId.LINEAR_ACCELEROMETER);
      }
    } catch (_e) {
    }
    this.boundCallback = null;
    this.vx = 0;
    this.vy = 0;
  }

  private onSample(data: sensor.LinearAccelerometerResponse): void {
    if (!this.running) {
      return;
    }
    const now: number = Date.now();
    this.sampleCount++;
    if (now - this.hzWindowStart >= 1000) {
      this.currentHz = Math.round((this.sampleCount * 1000) / Math.max(1, now - this.hzWindowStart));
      this.sampleCount = 0;
      this.hzWindowStart = now;
    }

    const rawX: number = data.x;
    const rawY: number = data.y;

    let dt: number = 0.01;
    if (this.lastTsNs > 0 && data.timestamp > this.lastTsNs) {
      const dSec: number = (data.timestamp - this.lastTsNs) / 1e9;
      if (dSec > 0.001 && dSec < 0.1) {
        dt = dSec;
      }
    }
    this.lastTsNs = data.timestamp;

    if (this.calibrating) {
      this.calibCount++;
      this.calibSumX += rawX;
      this.calibSumY += rawY;
      if (rawX < this.calibMinX) this.calibMinX = rawX;
      if (rawX > this.calibMaxX) this.calibMaxX = rawX;
      if (rawY < this.calibMinY) this.calibMinY = rawY;
      if (rawY > this.calibMaxY) this.calibMaxY = rawY;

      const spread: number = Math.max(this.calibMaxX - this.calibMinX, this.calibMaxY - this.calibMinY);
      if (spread > 0.65) {
        // User bumped phone while calibrating; restart cleanly
        this.calibCount = 0;
        this.calibSumX = 0;
        this.calibSumY = 0;
        this.calibMinX = 999;
        this.calibMaxX = -999;
        this.calibMinY = 999;
        this.calibMaxY = -999;
        this.emitTelemetry('检测到晃动，请保持手机静止...', '等待静止', false, 0, 0, false);
        return;
      }

      const pct: number = Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES));
      if (this.calibCount >= this.CALIB_SAMPLES) {
        this.biasX = this.calibSumX / this.calibCount;
        this.biasY = this.calibSumY / this.calibCount;
        this.noiseFloor = Math.max(0.06, spread * 0.65);
        this.calibrating = false;
        this.vx = 0;
        this.vy = 0;
        this.stillFrames = 0;
        hilog.info(DOMAIN, TAG, 'Accel calibrated: bias=(%{public}s,%{public}s) noise=%{public}s',
          this.biasX.toFixed(4), this.biasY.toFixed(4), this.noiseFloor.toFixed(4));
        this.emitTelemetry('校准完成 · 推动手机即可移动', `噪底 ${this.noiseFloor.toFixed(2)} · ${this.currentHz}Hz`, true, 0, 0, true);
      } else {
        this.emitTelemetry(`静放校准中 ${pct}%...`, `请勿触碰手机`, false, 0, 0, false);
      }
      return;
    }

    if (this.paused) {
      this.vx = 0;
      this.vy = 0;
      this.emitTelemetry('已暂停', `a=(${rawX.toFixed(2)}, ${rawY.toFixed(2)}) · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    // Bias-corrected linear acceleration (m/s^2)
    let ax: number = rawX - this.biasX;
    let ay: number = rawY - this.biasY;
    const aMag: number = Math.sqrt(ax * ax + ay * ay);
    const deadzone: number = Math.max(0.09, this.noiseFloor * 1.6);

    let sendX: number = 0;
    let sendY: number = 0;

    if (aMag < deadzone) {
      this.stillFrames++;
      // Exponential brake when acceleration drops into deadzone
      this.vx *= 0.80;
      this.vy *= 0.80;
      if (this.stillFrames >= 5) {
        // ZUPT: hard zero velocity & gently track slow thermal bias drift
        this.vx = 0;
        this.vy = 0;
        this.accDx = 0;
        this.accDy = 0;
        this.biasX = this.biasX * 0.985 + rawX * 0.015;
        this.biasY = this.biasY * 0.985 + rawY * 0.015;
      }
    } else {
      this.stillFrames = 0;
      // Subtract deadzone smoothly so low-speed push starts cleanly without jump
      const scaleA: number = (aMag - deadzone * 0.7) / aMag;
      ax *= scaleA;
      ay *= scaleA;

      // Integrate acceleration -> velocity (m/s), with viscous damping to prevent runaway coasting
      const damp: number = Math.pow(0.92, dt * 100);
      this.vx = this.vx * damp + ax * dt;
      this.vy = this.vy * damp + ay * dt;

      // Clamp velocity to avoid wild spikes on sudden impacts
      const maxV: number = 1.6;
      const vMag: number = Math.sqrt(this.vx * this.vx + this.vy * this.vy);
      if (vMag > maxV) {
        this.vx = (this.vx / vMag) * maxV;
        this.vy = (this.vy / vMag) * maxV;
      }
    }

    // Integrate velocity -> screen cursor pixels
    // Portrait phone flat screen-up: +X = right, +Y = up (so screen dy = -vy)
    const vSpeed: number = Math.sqrt(this.vx * this.vx + this.vy * this.vy);
    if (vSpeed > 0.008) {
      let mx: number = this.vx;
      let my: number = -this.vy;
      if (this.invertAxes) {
        mx = -mx;
        my = -my;
      }
      // Pixels per meter scaled by DPI (base ~2400 px/m feels natural on 1080p-2K screens)
      const pxGain: number = 2400.0 * this.dpiScale * dt;
      this.accDx += mx * pxGain;
      this.accDy += my * pxGain;

      sendX = Math.round(this.accDx);
      sendY = Math.round(this.accDy);
      this.accDx -= sendX;
      this.accDy -= sendY;

      if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
        this.onDelta(sendX, sendY);
      }
    }

    this.emitTelemetry(
      vSpeed > 0.015 ? '滑动追踪中' : '静止锁定 (ZUPT)',
      `v=(${(this.vx * 100).toFixed(0)},${(this.vy * 100).toFixed(0)})cm/s · ${this.currentHz}Hz`,
      true,
      sendX,
      sendY,
      false
    );
  }

  private emitTelemetry(
    statusText: string,
    metricText: string,
    trackingOk: boolean,
    dx: number,
    dy: number,
    force: boolean
  ): void {
    if (!this.onTelemetry) {
      return;
    }
    const now: number = Date.now();
    if (!force && now - this.lastTelemetryMs < 120) {
      return;
    }
    this.lastTelemetryMs = now;
    this.onTelemetry({
      running: this.running,
      calibrating: this.calibrating,
      calibProgress: this.calibrating ? Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES)) : 100,
      hz: this.currentHz,
      statusText: statusText,
      metricText: metricText,
      trackingOk: trackingOk,
      lastDx: dx,
      lastDy: dy
    });
  }
}

/**
 * Mode 2: Gyroscope Air-Mouse (体感飞鼠).
 * Maps angular velocity directly to cursor displacement (no double integration -> zero drift).
 */
export class GyroMouseTracker {
  private readonly CALIB_SAMPLES: number = 25;
  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;

  private calibrating: boolean = true;
  private calibCount: number = 0;
  private sumX: number = 0;
  private sumY: number = 0;
  private sumZ: number = 0;
  private biasX: number = 0;
  private biasY: number = 0;
  private biasZ: number = 0;

  private accDx: number = 0;
  private accDy: number = 0;
  private lastTsNs: number = 0;
  private sampleCount: number = 0;
  private hzWindowStart: number = 0;
  private currentHz: number = 0;
  private lastTelemetryMs: number = 0;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: ImuMouseTelemetry) => void) | null = null;
  private boundCallback: ((data: sensor.GyroscopeResponse) => void) | null = null;

  public setCallbacks(
    onDelta: (dx: number, dy: number) => void,
    onTelemetry: (t: ImuMouseTelemetry) => void
  ): void {
    this.onDelta = onDelta;
    this.onTelemetry = onTelemetry;
  }

  public setDpiScale(scale: number): void {
    this.dpiScale = Math.max(0.4, Math.min(3.0, scale));
  }

  public setInvertAxes(inv: boolean): void {
    this.invertAxes = inv;
  }

  public setPaused(p: boolean): void {
    this.paused = p;
    if (p) {
      this.accDx = 0;
      this.accDy = 0;
    }
  }

  public recalibrate(): void {
    this.calibrating = true;
    this.calibCount = 0;
    this.sumX = 0;
    this.sumY = 0;
    this.sumZ = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.emitTelemetry('陀螺仪快速归零中...', '请保持静止 0.3 秒', false, 0, 0, true);
  }

  public start(): string {
    if (this.running) {
      return '';
    }
    this.recalibrate();
    this.lastTsNs = 0;
    this.sampleCount = 0;
    this.hzWindowStart = Date.now();
    this.currentHz = 0;

    this.boundCallback = (data: sensor.GyroscopeResponse) => {
      this.onSample(data);
    };

    try {
      sensor.on(sensor.SensorId.GYROSCOPE, this.boundCallback, { interval: 10000000 });
      this.running = true;
      hilog.info(DOMAIN, TAG, 'GyroMouseTracker started (GYROSCOPE 100Hz)');
      return '';
    } catch (e) {
      this.boundCallback = null;
      hilog.error(DOMAIN, TAG, 'GyroMouseTracker failed: %{public}s', JSON.stringify(e));
      return `陀螺仪启动失败: ${JSON.stringify(e)}`;
    }
  }

  public stop(): void {
    if (!this.running) {
      return;
    }
    this.running = false;
    try {
      if (this.boundCallback) {
        sensor.off(sensor.SensorId.GYROSCOPE, this.boundCallback);
      } else {
        sensor.off(sensor.SensorId.GYROSCOPE);
      }
    } catch (_e) {
    }
    this.boundCallback = null;
  }

  private onSample(data: sensor.GyroscopeResponse): void {
    if (!this.running) {
      return;
    }
    const now: number = Date.now();
    this.sampleCount++;
    if (now - this.hzWindowStart >= 1000) {
      this.currentHz = Math.round((this.sampleCount * 1000) / Math.max(1, now - this.hzWindowStart));
      this.sampleCount = 0;
      this.hzWindowStart = now;
    }

    let dt: number = 0.01;
    if (this.lastTsNs > 0 && data.timestamp > this.lastTsNs) {
      const dSec: number = (data.timestamp - this.lastTsNs) / 1e9;
      if (dSec > 0.001 && dSec < 0.1) {
        dt = dSec;
      }
    }
    this.lastTsNs = data.timestamp;

    if (this.calibrating) {
      this.calibCount++;
      this.sumX += data.x;
      this.sumY += data.y;
      this.sumZ += data.z;
      if (this.calibCount >= this.CALIB_SAMPLES) {
        this.biasX = this.sumX / this.calibCount;
        this.biasY = this.sumY / this.calibCount;
        this.biasZ = this.sumZ / this.calibCount;
        this.calibrating = false;
        this.emitTelemetry('体感飞鼠就绪 · 轻转手腕控光标', `${this.currentHz}Hz · 零漂移`, true, 0, 0, true);
      }
      return;
    }

    if (this.paused) {
      this.emitTelemetry('已暂停', `陀螺仪 ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    const wx: number = data.x - this.biasX;
    const wy: number = data.y - this.biasY;
    const wz: number = data.z - this.biasZ;

    // Gentle auto-bias tracking when hand is steady
    const wMag: number = Math.sqrt(wx * wx + wy * wy + wz * wz);
    if (wMag < 0.03) {
      this.biasX = this.biasX * 0.99 + data.x * 0.01;
      this.biasY = this.biasY * 0.99 + data.y * 0.01;
      this.biasZ = this.biasZ * 0.99 + data.z * 0.01;
      this.emitTelemetry('体感飞鼠 · 稳定中', `ω=0.00 rad/s · ${this.currentHz}Hz`, true, 0, 0, false);
      return;
    }

    // Natural handheld portrait air-mouse mapping:
    // Turning wrist right = negative Z (flat) + negative Y (tilted up) -> +dx
    // Pitching phone up = positive X -> -dy
    let rawDx: number = -(wz + wy * 0.65);
    let rawDy: number = -wx;
    if (this.invertAxes) {
      rawDx = -rawDx;
      rawDy = -rawDy;
    }

    const speed: number = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
    const deadzone: number = 0.028;
    let sendX: number = 0;
    let sendY: number = 0;

    if (speed > deadzone) {
      const effective: number = (speed - deadzone) / speed;
      const accel: number = speed > 1.8 ? 1.55 : (speed > 0.7 ? 1.2 : 0.95);
      const gain: number = 680.0 * this.dpiScale * accel * dt;

      this.accDx += rawDx * effective * gain;
      this.accDy += rawDy * effective * gain;

      sendX = Math.round(this.accDx);
      sendY = Math.round(this.accDy);
      this.accDx -= sendX;
      this.accDy -= sendY;

      if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
        this.onDelta(sendX, sendY);
      }
    }

    this.emitTelemetry(
      '体感飞鼠 · 追踪中',
      `ω=${speed.toFixed(2)} rad/s · ${this.currentHz}Hz`,
      true,
      sendX,
      sendY,
      false
    );
  }

  private emitTelemetry(
    statusText: string,
    metricText: string,
    trackingOk: boolean,
    dx: number,
    dy: number,
    force: boolean
  ): void {
    if (!this.onTelemetry) {
      return;
    }
    const now: number = Date.now();
    if (!force && now - this.lastTelemetryMs < 120) {
      return;
    }
    this.lastTelemetryMs = now;
    this.onTelemetry({
      running: this.running,
      calibrating: this.calibrating,
      calibProgress: this.calibrating ? Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES)) : 100,
      hz: this.currentHz,
      statusText: statusText,
      metricText: metricText,
      trackingOk: trackingOk,
      lastDx: dx,
      lastDy: dy
    });
  }
}
