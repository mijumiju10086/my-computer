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
 * Mode 1: Gravity Tilt-Velocity Joystick Mouse (倾角加速飞鼠).
 * NOT desk-displacement double integration!
 * 1) Quick 0.45s neutral-pose calibration records unit gravity vector g0 (works flat OR handheld).
 * 2) Tilting the phone away from g0 in any direction drives cursor velocity smoothly
 *    like a ThinkPad TrackPoint / analog joystick (non-linear fine-to-fast curve).
 * 3) Returning inside the 3.7° deadzone halts instantly with zero drift & zero spring-back.
 */
export class AccelMouseTracker {
  private readonly CALIB_SAMPLES: number = 45;
  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;

  private calibrating: boolean = true;
  private calibCount: number = 0;
  private sumGx: number = 0;
  private sumGy: number = 0;
  private sumGz: number = 0;
  private minGx: number = 999;
  private maxGx: number = -999;
  private minGy: number = 999;
  private maxGy: number = -999;
  private minGz: number = 999;
  private maxGz: number = -999;

  // Orthonormal basis at calibrated neutral pose:
  // g0 = neutral unit gravity (up), ex = horizontal right, ey = forward/top along phone plane
  private g0x: number = 0;
  private g0y: number = 0;
  private g0z: number = 1;
  private exX: number = 1;
  private exY: number = 0;
  private exZ: number = 0;
  private eyX: number = 0;
  private eyY: number = 1;
  private eyZ: number = 0;

  // Low-pass filtered gravity vector
  private filtGx: number = 0;
  private filtGy: number = 0;
  private filtGz: number = 9.8;
  private hasFilt: boolean = false;

  private accDx: number = 0;
  private accDy: number = 0;
  private lastTsNs: number = 0;

  private sampleCount: number = 0;
  private hzWindowStart: number = 0;
  private currentHz: number = 0;
  private lastTelemetryMs: number = 0;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: ImuMouseTelemetry) => void) | null = null;
  private boundCallback: ((data: sensor.AccelerometerResponse) => void) | null = null;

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
    this.sumGx = 0;
    this.sumGy = 0;
    this.sumGz = 0;
    this.minGx = 999;
    this.maxGx = -999;
    this.minGy = 999;
    this.maxGy = -999;
    this.minGz = 999;
    this.maxGz = -999;
    this.hasFilt = false;
    this.accDx = 0;
    this.accDy = 0;
    this.emitTelemetry('保持舒适握姿 0.5 秒标定零点...', '校准 0%', false, 0, 0, true);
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

    this.boundCallback = (data: sensor.AccelerometerResponse) => {
      this.onSample(data);
    };

    try {
      sensor.on(sensor.SensorId.ACCELEROMETER, this.boundCallback, { interval: 10000000 });
      this.running = true;
      hilog.info(DOMAIN, TAG, 'AccelMouseTracker started (ACCELEROMETER tilt-velocity 100Hz)');
      return '';
    } catch (e) {
      this.boundCallback = null;
      hilog.error(DOMAIN, TAG, 'AccelMouseTracker failed: %{public}s', JSON.stringify(e));
      return `加速度传感器启动失败: ${JSON.stringify(e)}`;
    }
  }

  public stop(): void {
    if (!this.running) {
      return;
    }
    this.running = false;
    try {
      if (this.boundCallback) {
        sensor.off(sensor.SensorId.ACCELEROMETER, this.boundCallback);
      } else {
        sensor.off(sensor.SensorId.ACCELEROMETER);
      }
    } catch (_e) {
    }
    this.boundCallback = null;
    this.hasFilt = false;
    this.accDx = 0;
    this.accDy = 0;
  }

  private buildNeutralBasis(ux: number, uy: number, uz: number): void {
    this.g0x = ux;
    this.g0y = uy;
    this.g0z = uz;

    // Project phone +X (1, 0, 0) onto plane perpendicular to g0.
    // Near the exact ±X roll pole (rLen <= 0.05, within ~2.8° of 90° edge roll),
    // fall back to a sign-aligned orthogonal vector so dot(r_proj, r_fb) >= 0 for ALL
    // quadrants (uz > 0, uz < 0, uz == 0 with uy != 0, and exact pole (±1, 0, 0)):
    //   - |uz| >= |uy|: s * cross(+Y, g0) = s * (uz, 0, -ux), s = uz >= 0 ? 1 : -1  (dot = |uz|)
    //   - |uy| >  |uz|: s * cross(+Z, g0) = s * (uy, -ux, 0), s = uy >= 0 ? 1 : -1  (dot = |uy|)
    let rx: number = 1 - ux * ux;
    let ry: number = -ux * uy;
    let rz: number = -ux * uz;
    let rLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
    if (rLen <= 0.05) {
      if (Math.abs(uz) >= Math.abs(uy)) {
        const s: number = uz >= 0 ? 1 : -1;
        rx = s * uz;
        ry = 0;
        rz = -s * ux;
      } else {
        const s: number = uy >= 0 ? 1 : -1;
        rx = s * uy;
        ry = -s * ux;
        rz = 0;
      }
      rLen = Math.sqrt(rx * rx + ry * ry + rz * rz);
    }
    if (rLen > 1e-4) {
      this.exX = rx / rLen;
      this.exY = ry / rLen;
      this.exZ = rz / rLen;
    } else {
      this.exX = 0;
      this.exY = 0;
      this.exZ = ux >= 0 ? -1 : 1;
    }

    // ey = g0 x ex (when flat g0=(0,0,1), ex=(1,0,0) => ey=(0,1,0) = phone top/+Y)
    this.eyX = this.g0y * this.exZ - this.g0z * this.exY;
    this.eyY = this.g0z * this.exX - this.g0x * this.exZ;
    this.eyZ = this.g0x * this.exY - this.g0y * this.exX;
    const yLen: number = Math.sqrt(this.eyX * this.eyX + this.eyY * this.eyY + this.eyZ * this.eyZ);
    if (yLen > 1e-4) {
      this.eyX /= yLen;
      this.eyY /= yLen;
      this.eyZ /= yLen;
    }
  }

  private onSample(data: sensor.AccelerometerResponse): void {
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
      this.sumGx += data.x;
      this.sumGy += data.y;
      this.sumGz += data.z;
      if (data.x < this.minGx) this.minGx = data.x;
      if (data.x > this.maxGx) this.maxGx = data.x;
      if (data.y < this.minGy) this.minGy = data.y;
      if (data.y > this.maxGy) this.maxGy = data.y;
      if (data.z < this.minGz) this.minGz = data.z;
      if (data.z > this.maxGz) this.maxGz = data.z;

      const spread: number = Math.max(
        this.maxGx - this.minGx,
        Math.max(this.maxGy - this.minGy, this.maxGz - this.minGz)
      );
      if (spread > 1.8) {
        this.calibCount = 0;
        this.sumGx = 0;
        this.sumGy = 0;
        this.sumGz = 0;
        this.minGx = 999;
        this.maxGx = -999;
        this.minGy = 999;
        this.maxGy = -999;
        this.minGz = 999;
        this.maxGz = -999;
        this.emitTelemetry('检测到晃动，请保持握姿稳定...', '等待静止', false, 0, 0, false);
        return;
      }

      const pct: number = Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES));
      if (this.calibCount >= this.CALIB_SAMPLES) {
        const mx: number = this.sumGx / this.calibCount;
        const my: number = this.sumGy / this.calibCount;
        const mz: number = this.sumGz / this.calibCount;
        const mag: number = Math.sqrt(mx * mx + my * my + mz * mz);
        if (mag > 2.0) {
          this.buildNeutralBasis(mx / mag, my / mag, mz / mag);
          this.filtGx = mx;
          this.filtGy = my;
          this.filtGz = mz;
          this.hasFilt = true;
        }
        this.calibrating = false;
        hilog.info(DOMAIN, TAG, 'Accel tilt neutral calibrated: g0=(%{public}s,%{public}s,%{public}s)',
          this.g0x.toFixed(3), this.g0y.toFixed(3), this.g0z.toFixed(3));
        this.emitTelemetry('零点已定 · 倾斜手机控速，回平即停', `倾角摇杆 · ${this.currentHz}Hz`, true, 0, 0, true);
      } else {
        this.emitTelemetry(`标定基准握姿 ${pct}%...`, '请保持静止', false, 0, 0, false);
      }
      return;
    }

    if (this.paused) {
      this.accDx = 0;
      this.accDy = 0;
      this.emitTelemetry('已暂停', `倾角摇杆 · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    // Smooth gravity vector (alpha=0.25 at 100Hz => ~40ms crisp response, filters hand tremor)
    if (!this.hasFilt) {
      this.filtGx = data.x;
      this.filtGy = data.y;
      this.filtGz = data.z;
      this.hasFilt = true;
    } else {
      this.filtGx = this.filtGx * 0.75 + data.x * 0.25;
      this.filtGy = this.filtGy * 0.75 + data.y * 0.25;
      this.filtGz = this.filtGz * 0.75 + data.z * 0.25;
    }

    const gMag: number = Math.sqrt(
      this.filtGx * this.filtGx + this.filtGy * this.filtGy + this.filtGz * this.filtGz
    );
    if (gMag < 2.0) {
      return;
    }
    const gx: number = this.filtGx / gMag;
    const gy: number = this.filtGy / gMag;
    const gz: number = this.filtGz / gMag;

    // Project live unit gravity onto neutral tangent plane (ex = right, ey = top/forward)
    // Tilting RIGHT side down -> specific force points toward -ex -> -(g·ex) > 0 => cursor RIGHT (+dx)
    // Tilting TOP edge forward/down -> specific force points toward -ey -> (g·ey) < 0 => cursor UP (-dy)
    let tiltX: number = -(gx * this.exX + gy * this.exY + gz * this.exZ);
    let tiltY: number = (gx * this.eyX + gy * this.eyY + gz * this.eyZ);
    if (this.invertAxes) {
      tiltX = -tiltX;
      tiltY = -tiltY;
    }

    const tiltMag: number = Math.sqrt(tiltX * tiltX + tiltY * tiltY);
    const deadzone: number = 0.065; // ~3.7 degrees deadzone -> 100% still when flat/neutral
    let sendX: number = 0;
    let sendY: number = 0;

    if (tiltMag > deadzone) {
      const dirX: number = tiltX / tiltMag;
      const dirY: number = tiltY / tiltMag;
      const norm: number = Math.min(1.0, (tiltMag - deadzone) / 0.42);
      // Quadratic precision-to-fast speed curve (px/sec)
      const speedPxSec: number = (130.0 + 1750.0 * norm * norm) * this.dpiScale;

      this.accDx += dirX * speedPxSec * dt;
      this.accDy += dirY * speedPxSec * dt;

      sendX = Math.round(this.accDx);
      sendY = Math.round(this.accDy);
      this.accDx -= sendX;
      this.accDy -= sendY;

      if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
        this.onDelta(sendX, sendY);
      }
    } else {
      this.accDx = 0;
      this.accDy = 0;
    }

    const degX: number = Math.round(Math.asin(Math.max(-1, Math.min(1, tiltX))) * 57.3);
    const degY: number = Math.round(Math.asin(Math.max(-1, Math.min(1, tiltY))) * 57.3);
    this.emitTelemetry(
      tiltMag > deadzone ? '倾角控速追踪中' : '回平静止锁定',
      `倾角(${degX}°,${degY}°) · ${this.currentHz}Hz`,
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
 * Mode 2: World-Frame Gravity-Projected Gyroscope Air-Mouse (体感飞鼠).
 * Uses ACCELEROMETER (50Hz LPF) to track the true world UP vector u_hat, and projects
 * GYROSCOPE (100Hz) angular velocity onto:
 * - True World Yaw (around u_hat) -> Horizontal cursor dx (zero roll cross-talk, works flat/tilted/vertical!)
 * - True World Pitch (around horizontal right axis r_hat) -> Vertical cursor dy (never mixes with Z yaw!)
 * Plus 15-sample (~150ms) sliding-window variance stationary auto-zero that eliminates directional drift.
 */
export class GyroMouseTracker {
  private readonly CALIB_SAMPLES: number = 25;
  private readonly WIN_LEN: number = 18; // ~180ms sliding window for stationary auto-zero

  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;

  private calibrating: boolean = true;
  private calibCount: number = 0;
  private sumX: number = 0;
  private sumY: number = 0;
  private sumZ: number = 0;
  private calibMinX: number = 999;
  private calibMaxX: number = -999;
  private calibMinY: number = 999;
  private calibMaxY: number = -999;
  private calibMinZ: number = 999;
  private calibMaxZ: number = -999;
  private biasX: number = 0;
  private biasY: number = 0;
  private biasZ: number = 0;
  private stillStreak: number = 0;

  // Low-pass filtered world-up unit vector from accelerometer (defaults to flat screen-up)
  private upX: number = 0;
  private upY: number = 0;
  private upZ: number = 1;
  private hasGravity: boolean = false;

  // Ring buffer for 18-sample variance-based stationary auto-zero
  private winX: Float32Array = new Float32Array(18);
  private winY: Float32Array = new Float32Array(18);
  private winZ: Float32Array = new Float32Array(18);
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
  private boundGyroCb: ((data: sensor.GyroscopeResponse) => void) | null = null;
  private boundAccelCb: ((data: sensor.AccelerometerResponse) => void) | null = null;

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
    this.calibMinX = 999;
    this.calibMaxX = -999;
    this.calibMinY = 999;
    this.calibMaxY = -999;
    this.calibMinZ = 999;
    this.calibMaxZ = -999;
    this.stillStreak = 0;
    this.winIdx = 0;
    this.winCount = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.emitTelemetry('体感飞鼠归零中...', '请保持静止 0.3 秒', false, 0, 0, true);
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
    this.hasGravity = false;
    this.upX = 0;
    this.upY = 0;
    this.upZ = 1;

    // 1) Attach lightweight 50Hz accelerometer to track true world UP vector (eliminates Z/X axis mix)
    this.boundAccelCb = (d: sensor.AccelerometerResponse) => {
      const mag: number = Math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z);
      if (mag > 2.0) {
        const nx: number = d.x / mag;
        const ny: number = d.y / mag;
        const nz: number = d.z / mag;
        if (!this.hasGravity) {
          this.upX = nx;
          this.upY = ny;
          this.upZ = nz;
          this.hasGravity = true;
        } else {
          // Smooth LPF so rapid linear wrist flicks don't distort gravity direction
          const ux: number = this.upX * 0.90 + nx * 0.10;
          const uy: number = this.upY * 0.90 + ny * 0.10;
          const uz: number = this.upZ * 0.90 + nz * 0.10;
          const uLen: number = Math.sqrt(ux * ux + uy * uy + uz * uz);
          if (uLen > 0.1) {
            this.upX = ux / uLen;
            this.upY = uy / uLen;
            this.upZ = uz / uLen;
          }
        }
      }
    };
    try {
      sensor.on(sensor.SensorId.ACCELEROMETER, this.boundAccelCb, { interval: 20000000 });
    } catch (_e) {
      this.boundAccelCb = null;
    }

    // 2) Attach 100Hz gyroscope
    this.boundGyroCb = (data: sensor.GyroscopeResponse) => {
      this.onSample(data);
    };

    try {
      sensor.on(sensor.SensorId.GYROSCOPE, this.boundGyroCb, { interval: 10000000 });
      this.running = true;
      hilog.info(DOMAIN, TAG, 'GyroMouseTracker started (World-Frame Gravity-Projected GYROSCOPE 100Hz)');
      return '';
    } catch (e) {
      this.stopAccelHelper();
      this.boundGyroCb = null;
      hilog.error(DOMAIN, TAG, 'GyroMouseTracker failed: %{public}s', JSON.stringify(e));
      return `陀螺仪启动失败: ${JSON.stringify(e)}`;
    }
  }

  private stopAccelHelper(): void {
    if (this.boundAccelCb) {
      try {
        sensor.off(sensor.SensorId.ACCELEROMETER, this.boundAccelCb);
      } catch (_e) {
      }
      this.boundAccelCb = null;
    }
  }

  public stop(): void {
    if (!this.running) {
      this.stopAccelHelper();
      return;
    }
    this.running = false;
    this.stopAccelHelper();
    try {
      if (this.boundGyroCb) {
        sensor.off(sensor.SensorId.GYROSCOPE, this.boundGyroCb);
      } else {
        sensor.off(sensor.SensorId.GYROSCOPE);
      }
    } catch (_e) {
    }
    this.boundGyroCb = null;
    this.hasGravity = false;
    this.stillStreak = 0;
    this.winIdx = 0;
    this.winCount = 0;
    this.accDx = 0;
    this.accDy = 0;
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
      if (data.x < this.calibMinX) this.calibMinX = data.x;
      if (data.x > this.calibMaxX) this.calibMaxX = data.x;
      if (data.y < this.calibMinY) this.calibMinY = data.y;
      if (data.y > this.calibMaxY) this.calibMaxY = data.y;
      if (data.z < this.calibMinZ) this.calibMinZ = data.z;
      if (data.z > this.calibMaxZ) this.calibMaxZ = data.z;

      const cSpread: number = Math.max(
        this.calibMaxX - this.calibMinX,
        Math.max(this.calibMaxY - this.calibMinY, this.calibMaxZ - this.calibMinZ)
      );
      if (cSpread > 0.15) {
        this.calibCount = 0;
        this.sumX = 0;
        this.sumY = 0;
        this.sumZ = 0;
        this.calibMinX = 999;
        this.calibMaxX = -999;
        this.calibMinY = 999;
        this.calibMaxY = -999;
        this.calibMinZ = 999;
        this.calibMaxZ = -999;
        this.winIdx = 0;
        this.winCount = 0;
        this.emitTelemetry('检测到晃动，请保持静止 0.3 秒...', '等待静止', false, 0, 0, false);
        return;
      }

      if (this.calibCount >= this.CALIB_SAMPLES) {
        this.biasX = this.sumX / this.calibCount;
        this.biasY = this.sumY / this.calibCount;
        this.biasZ = this.sumZ / this.calibCount;
        this.calibrating = false;
        this.stillStreak = 0;
        this.winIdx = 0;
        this.winCount = 0;
        this.emitTelemetry('体感飞鼠就绪 · 世界坐标系防串轴', `${this.currentHz}Hz · 自动零漂锁`, true, 0, 0, true);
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
      const meanX: number = sX / this.WIN_LEN;
      const meanY: number = sY / this.WIN_LEN;
      const meanZ: number = sZ / this.WIN_LEN;
      const maxResidual: number = Math.max(
        Math.abs(meanX - this.biasX),
        Math.max(Math.abs(meanY - this.biasY), Math.abs(meanZ - this.biasZ))
      );
      if (maxSpread < 0.035) {
        this.stillStreak++;
      } else {
        this.stillStreak = 0;
      }
      // Fast lock (180ms) for normal drift (<0.18 rad/s) without swallowing steady slow pans;
      // Extended stillness override (~450ms rock-still) unconditionally recovers even severe bad bias!
      if ((maxSpread < 0.040 && maxResidual < 0.18) || this.stillStreak >= 30) {
        this.biasX = meanX;
        this.biasY = meanY;
        this.biasZ = meanZ;
        this.accDx = 0;
        this.accDy = 0;
        this.emitTelemetry('体感飞鼠 · 静止归零锁', `零漂锁定 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }

    const wx: number = data.x - this.biasX;
    const wy: number = data.y - this.biasY;
    const wz: number = data.z - this.biasZ;

    // Project angular velocity onto TRUE WORLD horizontal Yaw and vertical Pitch axes:
    // 1) World Yaw (horizontal left/right sweep) = dot(omega, up_hat)
    //    Rightward sweep is clockwise around +up_hat => omegaYaw < 0 => rawDx = -omegaYaw > 0
    const omegaYaw: number = wx * this.upX + wy * this.upY + wz * this.upZ;

    // 2) World Horizontal Right axis r_hat = normalize((1,0,0) - upX * up_hat)
    //    Near the exact ±X roll pole (rLen <= 0.05, within ~2.8°), fall back to a sign-aligned
    //    orthogonal vector so dot(r_proj, r_fb) >= 0 in ALL 8 quadrants (uz > 0, uz < 0, uy != 0,
    //    and exact poles (±1, 0, 0)), with zero stateful hysteresis jump on cone exit.
    let rx: number = 1 - this.upX * this.upX;
    let ry: number = -this.upX * this.upY;
    let rz: number = -this.upX * this.upZ;
    let rLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
    if (rLen <= 0.05) {
      if (Math.abs(this.upZ) >= Math.abs(this.upY)) {
        const s: number = this.upZ >= 0 ? 1 : -1;
        rx = s * this.upZ;
        ry = 0;
        rz = -s * this.upX;
      } else {
        const s: number = this.upY >= 0 ? 1 : -1;
        rx = s * this.upY;
        ry = -s * this.upX;
        rz = 0;
      }
      rLen = Math.sqrt(rx * rx + ry * ry + rz * rz);
    }
    if (rLen > 1e-4) {
      rx /= rLen;
      ry /= rLen;
      rz /= rLen;
    } else {
      rx = 0;
      ry = 0;
      rz = this.upX >= 0 ? -1 : 1;
    }
    const omegaPitch: number = wx * rx + wy * ry + wz * rz;

    let rawDx: number = -omegaYaw;
    let rawDy: number = -omegaPitch * 1.45;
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
      const gain: number = 700.0 * this.dpiScale * accel * dt;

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
      '体感飞鼠 · 世界轴追踪中',
      `Yaw ${(-omegaYaw).toFixed(2)} · Pitch ${(-omegaPitch).toFixed(2)} · ${this.currentHz}Hz`,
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
