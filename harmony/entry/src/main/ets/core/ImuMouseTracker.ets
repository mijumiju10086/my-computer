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
 * Physics-correct push-and-stop velocity integrator:
 * 1) Stationary zero-bias calibration (~0.6s / 60 samples).
 * 2) Pure velocity integration (v += a * dt) during push (NO heavy mid-push damping).
 * 3) Zero-Crossing Clamp + 130ms Anti-Rebound Brake on each axis: when braking
 *    deceleration brings velocity back to 0, hard-clamp v=0 so stopping NEVER springs
 *    the cursor back to the starting point!
 * 4) ZUPT (Zero-Velocity Update) + slow thermal bias tracking when physically still.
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
  // Anti-rebound lock: after axis brakes to 0, block opposite-sign tail deceleration for 130ms
  private brakeLockUntilX: number = 0;
  private brakeBlockSignX: number = 0;
  private brakeLockUntilY: number = 0;
  private brakeBlockSignY: number = 0;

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
    this.brakeLockUntilX = 0;
    this.brakeBlockSignX = 0;
    this.brakeLockUntilY = 0;
    this.brakeBlockSignY = 0;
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

  private integrateAxis(
    v: number,
    a: number,
    dt: number,
    nowMs: number,
    lockUntil: number,
    blockSign: number
  ): number[] {
    // Returns [newV, newLockUntil, newBlockSign]
    let nextLock: number = lockUntil;
    let nextBlock: number = blockSign;

    // During anti-rebound window, ignore residual braking tail in the blocked direction
    if (nowMs < lockUntil && blockSign !== 0 && a * blockSign > 0) {
      return [0, nextLock, nextBlock];
    }
    if (nowMs >= lockUntil) {
      nextBlock = 0;
    }

    if (Math.abs(v) > 0.004 && a * v < 0) {
      // Braking phase: acceleration opposes current velocity
      const prevSign: number = v > 0 ? 1 : -1;
      const cand: number = v + a * dt;
      if (cand * prevSign <= 0 || Math.abs(cand) < 0.012) {
        // Crossed zero -> hard stop and block opposite-direction rebound tail for 130ms!
        return [0, nowMs + 130, -prevSign];
      }
      return [cand, nextLock, nextBlock];
    }

    // Acceleration / cruise phase: tiny natural decay (0.992) so velocity stays true until braking
    let nextV: number = v * 0.992 + a * dt;
    if (nextV > 1.5) nextV = 1.5;
    if (nextV < -1.5) nextV = -1.5;
    return [nextV, nextLock, nextBlock];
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

    let ax: number = rawX - this.biasX;
    let ay: number = rawY - this.biasY;
    const deadzone: number = Math.max(0.10, this.noiseFloor * 1.7);
    const aMag: number = Math.sqrt(ax * ax + ay * ay);

    let sendX: number = 0;
    let sendY: number = 0;

    if (aMag < deadzone) {
      this.stillFrames++;
      // Gentle coast decay if still frames < 4, then ZUPT hard-lock at 40ms
      if (this.stillFrames >= 4) {
        this.vx = 0;
        this.vy = 0;
        this.accDx = 0;
        this.accDy = 0;
        this.biasX = this.biasX * 0.985 + rawX * 0.015;
        this.biasY = this.biasY * 0.985 + rawY * 0.015;
      } else {
        this.vx *= 0.85;
        this.vy *= 0.85;
      }
    } else {
      this.stillFrames = 0;
      const rx: number[] = this.integrateAxis(
        this.vx, Math.abs(ax) >= deadzone * 0.65 ? ax : 0, dt, now, this.brakeLockUntilX, this.brakeBlockSignX
      );
      this.vx = rx[0];
      this.brakeLockUntilX = rx[1];
      this.brakeBlockSignX = rx[2];

      const ry: number[] = this.integrateAxis(
        this.vy, Math.abs(ay) >= deadzone * 0.65 ? ay : 0, dt, now, this.brakeLockUntilY, this.brakeBlockSignY
      );
      this.vy = ry[0];
      this.brakeLockUntilY = ry[1];
      this.brakeBlockSignY = ry[2];
    }

    const vSpeed: number = Math.sqrt(this.vx * this.vx + this.vy * this.vy);
    if (vSpeed > 0.008) {
      let mx: number = this.vx;
      let my: number = -this.vy;
      if (this.invertAxes) {
        mx = -mx;
        my = -my;
      }
      const pxGain: number = 2200.0 * this.dpiScale * dt;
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
      vSpeed > 0.015 ? '速度积分追踪中' : '静止锁定 (ZUPT)',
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
 * Full 2D (Horizontal + boosted Vertical pitch) with 15-sample sliding-window
 * variance stationary detector that snaps bias to exact mean whenever the hand
 * pauses -> mathematically eliminates directional drift!
 */
export class GyroMouseTracker {
  private readonly CALIB_SAMPLES: number = 25;
  private readonly WIN_LEN: number = 15; // ~150ms sliding window for stationary auto-zero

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

  // Ring buffer for 15-sample variance-based stationary auto-zero
  private winX: Float32Array = new Float32Array(15);
  private winY: Float32Array = new Float32Array(15);
  private winZ: Float32Array = new Float32Array(15);
  private winIdx: number = 0;
  private winCount: number = 0;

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
    this.winIdx = 0;
    this.winCount = 0;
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

    // Push into sliding window for variance-based stationary detection
    this.winX[this.winIdx] = data.x;
    this.winY[this.winIdx] = data.y;
    this.winZ[this.winIdx] = data.z;
    this.winIdx = (this.winIdx + 1) % this.WIN_LEN;
    if (this.winCount < this.WIN_LEN) {
      this.winCount++;
    }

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
        this.emitTelemetry('体感飞鼠就绪 · 上下俯仰/左右转腕', `${this.currentHz}Hz · 自动零漂锁`, true, 0, 0, true);
      }
      return;
    }

    if (this.paused) {
      this.emitTelemetry('已暂停', `陀螺仪 ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    // Variance-based stationary auto-zero: if hand is steady for 150ms (all 3 axes spread < 0.045 rad/s),
    // immediately snap bias to window mean so constant directional drift can NEVER persist!
    if (this.winCount >= this.WIN_LEN) {
      let minX: number = 999, maxX: number = -999, sX: number = 0;
      let minY: number = 999, maxY: number = -999, sY: number = 0;
      let minZ: number = 999, maxZ: number = -999, sZ: number = 0;
      for (let i = 0; i < this.WIN_LEN; i++) {
        const vx: number = this.winX[i];
        const vy: number = this.winY[i];
        const vz: number = this.winZ[i];
        if (vx < minX) minX = vx;
        if (vx > maxX) maxX = vx;
        if (vy < minY) minY = vy;
        if (vy > maxY) maxY = vy;
        if (vz < minZ) minZ = vz;
        if (vz > maxZ) maxZ = vz;
        sX += vx;
        sY += vy;
        sZ += vz;
      }
      const maxSpread: number = Math.max(maxX - minX, Math.max(maxY - minY, maxZ - minZ));
      if (maxSpread < 0.045) {
        this.biasX = sX / this.WIN_LEN;
        this.biasY = sY / this.WIN_LEN;
        this.biasZ = sZ / this.WIN_LEN;
        this.accDx = 0;
        this.accDy = 0;
        this.emitTelemetry('体感飞鼠 · 静止归零锁', `零漂锁定 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }

    const wx: number = data.x - this.biasX;
    const wy: number = data.y - this.biasY;
    const wz: number = data.z - this.biasZ;

    // Natural portrait air-mouse mapping:
    // Horizontal (left/right): yaw around Z (flat) + Y (tilted)
    // Vertical (up/down): pitch around X (boosted 1.85x to match horizontal wrist range!)
    let rawDx: number = -(wz + wy * 0.65);
    let rawDy: number = -wx * 1.85;
    if (this.invertAxes) {
      rawDx = -rawDx;
      rawDy = -rawDy;
    }

    const speed: number = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
    const deadzone: number = 0.032;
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
      '体感飞鼠 · 全向追踪中',
      `ω=(${wx.toFixed(2)},${wz.toFixed(2)}) · ${this.currentHz}Hz`,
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
