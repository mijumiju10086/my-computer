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
 * 1€ Filter (Casiez et al., CHI 2012; adapted as in tahamajs/AirMouse):
 * Adaptive low-pass filter that suppresses tremor/jitter at low speed while keeping
 * near-zero lag during rapid flicks.
 */
class OneEuroFilter1D {
  private readonly minCutoff: number;
  private readonly beta: number;
  private readonly dCutoff: number;
  private initialized: boolean = false;
  private prevX: number = 0;
  private prevDx: number = 0;

  constructor(minCutoff: number, beta: number, dCutoff: number = 1.0) {
    this.minCutoff = minCutoff;
    this.beta = beta;
    this.dCutoff = dCutoff;
  }

  public reset(): void {
    this.initialized = false;
    this.prevX = 0;
    this.prevDx = 0;
  }

  public filter(x: number, dt: number): number {
    if (!Number.isFinite(x)) {
      return this.prevX;
    }
    const safeDt: number = Math.max(0.001, Math.min(0.1, dt));
    if (!this.initialized) {
      this.initialized = true;
      this.prevX = x;
      this.prevDx = 0;
      return x;
    }
    const dx: number = (x - this.prevX) / safeDt;
    const ad: number = OneEuroFilter1D.alpha(this.dCutoff, safeDt);
    const edx: number = ad * dx + (1.0 - ad) * this.prevDx;
    this.prevDx = edx;

    const cutoff: number = this.minCutoff + this.beta * Math.abs(edx);
    const a: number = OneEuroFilter1D.alpha(cutoff, safeDt);
    const xf: number = a * x + (1.0 - a) * this.prevX;
    this.prevX = xf;
    return xf;
  }

  private static alpha(cutoffHz: number, dt: number): number {
    const r: number = 2.0 * Math.PI * Math.max(0.05, cutoffHz) * dt;
    return r / (r + 1.0);
  }
}

/**
 * Lightweight 6-axis Quaternion AHRS inspired by xioTechnologies/Fusion:
 * - Tracks unit orientation quaternion q with midpoint gyroscope integration (zero linear-accel lag).
 * - Projects true body-frame gravity unit vector g_hat directly from R(q) with exact unit norm.
 * - Uses Fusion-style acceleration rejection: only fuses gravity feedback when |a| ≈ gMag0
 *   and angular error is reasonable, preventing wrist flicks or linear pushes from tilting g_hat.
 * - Includes automatic divergence recovery timer when stationary at 1g with diverged g_hat.
 */
class FusionAhrsLite {
  public qw: number = 1;
  public qx: number = 0;
  public qy: number = 0;
  public qz: number = 0;

  // Derived body-frame unit gravity (up specific-force direction)
  public gx: number = 0;
  public gy: number = 0;
  public gz: number = 1;

  private prevWx: number = 0;
  private prevWy: number = 0;
  private prevWz: number = 0;
  private hasPrevGyro: boolean = false;
  private kp: number;
  private maxRejectCos: number;
  private rejectTimerS: number = 0;
  public lastErrX: number = 0;
  public lastErrY: number = 0;
  public lastErrZ: number = 0;
  public lastDotG: number = 1;
  public lastFuseApplied: boolean = false;

  constructor(gain: number = 0.6, maxRejectDeg: number = 12.0) {
    this.kp = gain;
    this.maxRejectCos = Math.cos((maxRejectDeg * Math.PI) / 180.0);
  }

  public reset(): void {
    this.qw = 1;
    this.qx = 0;
    this.qy = 0;
    this.qz = 0;
    this.gx = 0;
    this.gy = 0;
    this.gz = 1;
    this.prevWx = 0;
    this.prevWy = 0;
    this.prevWz = 0;
    this.hasPrevGyro = false;
    this.rejectTimerS = 0;
    this.lastErrX = 0;
    this.lastErrY = 0;
    this.lastErrZ = 0;
    this.lastDotG = 1;
    this.lastFuseApplied = false;
  }

  public resetRejectTimer(): void {
    this.rejectTimerS = 0;
  }

  public resetPrevGyroZero(): void {
    this.prevWx = 0;
    this.prevWy = 0;
    this.prevWz = 0;
    this.hasPrevGyro = true;
  }

  public clearPrevGyro(): void {
    this.prevWx = 0;
    this.prevWy = 0;
    this.prevWz = 0;
    this.hasPrevGyro = false;
  }

  /** Align quaternion to shortest arc mapping world +Z (0,0,1) to body-frame unit gravity (ux,uy,uz). */
  public setGravity(ux: number, uy: number, uz: number): void {
    const len: number = Math.sqrt(ux * ux + uy * uy + uz * uz);
    if (len < 1e-6) {
      return;
    }
    const nx: number = ux / len;
    const ny: number = uy / len;
    const nz: number = uz / len;

    // Find q such that R(q)^T * (0,0,1) = (nx, ny, nz).
    // Row 3 of R(q) is (2(xz-wy), 2(yz+wx), w^2-x^2-y^2+z^2) = (nx, ny, nz).
    // Shortest arc from g=(nx,ny,nz) to +Z=(0,0,1): cross = (nx,ny,nz) x (0,0,1) = (ny, -nx, 0), dot = nz.
    const dot: number = nz;
    if (dot > -0.999999) {
      const s: number = Math.sqrt((1.0 + dot) * 2.0);
      this.qw = 0.5 * s;
      this.qx = ny / s;
      this.qy = -nx / s;
      this.qz = 0;
    } else {
      // Exact 180° inverted pose (screen face-down)
      this.qw = 0;
      this.qx = 1;
      this.qy = 0;
      this.qz = 0;
    }
    this.normalizeAndProject();
    this.rejectTimerS = 0;
  }

  /**
   * Integrate body-frame angular velocity (rad/s) over dt using midpoint rule.
   * Optional accel-rejection correction fuses gravity when |a| ≈ gMag0.
   */
  public updateGyro(wx: number, wy: number, wz: number, dt: number): void {
    const mx: number = this.hasPrevGyro ? 0.5 * (this.prevWx + wx) : wx;
    const my: number = this.hasPrevGyro ? 0.5 * (this.prevWy + wy) : wy;
    const mz: number = this.hasPrevGyro ? 0.5 * (this.prevWz + wz) : wz;
    this.prevWx = wx;
    this.prevWy = wy;
    this.prevWz = wz;
    this.hasPrevGyro = true;

    this.integrateQuaternion(mx, my, mz, dt);
  }

  /**
   * Apply Fusion-style accelerometer gravity correction (acceleration rejection).
   * Returns true if gravity was forcibly re-snapped after prolonged divergence at 1g.
   */
  public fuseAccel(
    ax: number,
    ay: number,
    az: number,
    gMag0: number,
    gyroMag: number,
    dt: number,
    allowCorrection: boolean,
    magTol: number = 0.25,
    recoverGyroLimit: number = 0.25,
    recoverTimeS: number = 0.35
  ): boolean {
    this.lastFuseApplied = false;
    this.lastErrX = 0;
    this.lastErrY = 0;
    this.lastErrZ = 0;
    this.lastDotG = 1;
    const aNorm: number = Math.sqrt(ax * ax + ay * ay + az * az);
    if (aNorm < 2.0) {
      this.rejectTimerS = 0;
      return false;
    }
    const axu: number = ax / aNorm;
    const ayu: number = ay / aNorm;
    const azu: number = az / aNorm;
    const magErr: number = Math.abs(aNorm - gMag0);
    const magOk: boolean = magErr < magTol;
    const recoverMagOk: boolean = magErr < Math.min(magTol, 0.25);
    const dotG: number = axu * this.gx + ayu * this.gy + azu * this.gz;

    if (!magOk) {
      this.rejectTimerS = 0;
      return false;
    }

    // Track prolonged divergence at 1g & steady gyro so a stall/drop gap can never deadlock permanently
    if (recoverMagOk && dotG < this.maxRejectCos && gyroMag < recoverGyroLimit) {
      this.rejectTimerS += dt;
      if (this.rejectTimerS >= recoverTimeS) {
        this.setGravity(axu, ayu, azu);
        return true;
      }
      return false;
    }
    this.rejectTimerS = 0;

    if (!allowCorrection || dotG < this.maxRejectCos) {
      return false;
    }
    // Mahony/Fusion feedback error: e = a_hat x g_hat pulls g_hat smoothly toward a_hat
    const ex: number = ayu * this.gz - azu * this.gy;
    const ey: number = azu * this.gx - axu * this.gz;
    const ez: number = axu * this.gy - ayu * this.gx;
    this.lastErrX = ex;
    this.lastErrY = ey;
    this.lastErrZ = ez;
    this.lastDotG = dotG;
    this.lastFuseApplied = true;
    this.integrateQuaternion(this.kp * ex, this.kp * ey, this.kp * ez, dt);
    return false;
  }

  private integrateQuaternion(wx: number, wy: number, wz: number, dt: number): void {
    const wLen: number = Math.sqrt(wx * wx + wy * wy + wz * wz);
    const theta: number = wLen * dt;
    if (theta < 1e-8) {
      return;
    }
    const half: number = 0.5 * theta;
    const s: number = Math.sin(half) / wLen;
    const dw: number = Math.cos(half);
    const dx: number = wx * s;
    const dy: number = wy * s;
    const dz: number = wz * s;

    // Right-multiply q' = q ⊗ dq (omega is in body frame)
    const w: number = this.qw;
    const x: number = this.qx;
    const y: number = this.qy;
    const z: number = this.qz;
    this.qw = w * dw - x * dx - y * dy - z * dz;
    this.qx = w * dx + x * dw + y * dz - z * dy;
    this.qy = w * dy - x * dz + y * dw + z * dx;
    this.qz = w * dz + x * dy - y * dx + z * dw;
    this.normalizeAndProject();
  }

  private normalizeAndProject(): void {
    const n: number = Math.sqrt(this.qw * this.qw + this.qx * this.qx + this.qy * this.qy + this.qz * this.qz);
    if (n > 1e-6) {
      const inv: number = 1.0 / n;
      this.qw *= inv;
      this.qx *= inv;
      this.qy *= inv;
      this.qz *= inv;
    } else {
      this.qw = 1;
      this.qx = 0;
      this.qy = 0;
      this.qz = 0;
    }
    // World +Z (up) expressed in body coordinates = 3rd row of R(q)
    this.gx = 2.0 * (this.qx * this.qz - this.qw * this.qy);
    this.gy = 2.0 * (this.qy * this.qz + this.qw * this.qx);
    this.gz = this.qw * this.qw - this.qx * this.qx - this.qy * this.qy + this.qz * this.qz;
    const gl: number = Math.sqrt(this.gx * this.gx + this.gy * this.gy + this.gz * this.gz);
    if (gl > 1e-6) {
      this.gx /= gl;
      this.gy /= gl;
      this.gz /= gl;
    }
  }
}

/**
 * Mode 1: Fixed-Frame Impulse + Rest-Anchored + Lift-to-Reset Displacement Mouse (位移飞鼠).
 * Design goals (v2 — addresses >20s drift, post-stop creeping, lift-to-reposition):
 * 1) FIXED initial reference frame: calibration stores gMag0, unit gravity u0 and tangent basis (ex, ey).
 *    A body->initial-frame quaternion q integrates gyro midpoint updates; gravity vector at any time
 *    is R(q) * f_body - gMag0 * u0, so camera-bump rocking is compensated without ANY linear-accel
 *    contamination of the reference frame (no Mahony PI in motion -> zero rectification drift).
 * 2) REST ANCHORING: whenever the 120ms variance window is genuinely still AND filtered horizontal
 *    accel is below the start gate (speed also small), motion is halted and q is re-anchored so the
 *    measured resting gravity maps back to u0 (pitch/roll error -> 0, yaw preserved). Gyro bias is
 *    nudged toward the quiet window mean. This makes long sessions self-correcting instead of drifting.
 * 3) NO INFINITE NEWTONIAN GLIDE: while actively pushed, pure trapezoidal velocity integration
 *    (no damping -> preserves push+brake impulse area); once horizontal accel stays below the quiet
 *    threshold for >30ms, velocity decays fast (tau=25ms) and hard-zeroes at 65ms. Braking that
 *    crosses zero is clamped exactly (never rebounds), with a short directional lock against tail.
 * 4) LIFT-TO-RESET: strong normal impulse |az|>1.3 m/s^2 or raw |a| far from 1g for >=80ms
 *    (hand-held lift / air reposition) freezes cursor output completely (0px during air movement);
 *    after landing still for >=110ms, gravity + gyro bias + filter are re-anchored at the new spot.
 */
export class AccelMouseTracker {
  private readonly CALIB_SAMPLES: number = 50;
  private readonly WIN_LEN: number = 12; // 120ms sliding window @100Hz
  private readonly BASE_PX_PER_METER: number = 10000.0; // 100 px/cm at 1.0x (125 px/cm at default 1.25x)
  private readonly MAX_SPEED_MPS: number = 2.5;
  private readonly LPF_TAU_S: number = 0.013; // 2-pole unity-DC-gain LPF

  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.25;
  private invertAxes: boolean = false;

  // Calibration accumulators (raw accelerometer + gyroscope)
  private calibrating: boolean = true;
  private calibCount: number = 0;
  private sumAx: number = 0;
  private sumAy: number = 0;
  private sumAz: number = 0;
  private sumSqX: number = 0;
  private sumSqY: number = 0;
  private minAx: number = 999;
  private maxAx: number = -999;
  private minAy: number = 999;
  private maxAy: number = -999;
  private minAz: number = 999;
  private maxAz: number = -999;

  private wCalibCount: number = 0;
  private sumWx: number = 0;
  private sumWy: number = 0;
  private sumWz: number = 0;
  private minWx: number = 999;
  private maxWx: number = -999;
  private minWy: number = 999;
  private maxWy: number = -999;
  private minWz: number = 999;
  private maxWz: number = -999;

  // Measured resting gravity magnitude, unit gravity in initial body frame & tangent basis (ex, ey)
  private gMag0: number = 9.80665;
  private noiseStd: number = 0.035;
  private u0x: number = 0;
  private u0y: number = 0;
  private u0z: number = 1;
  private exX: number = 1;
  private exY: number = 0;
  private exZ: number = 0;
  private eyX: number = 0;
  private eyY: number = 1;
  private eyZ: number = 0;

  // Body -> initial-frame quaternion (4 components, kept in local vars for ArkTS friendliness)
  private qw: number = 1;
  private qx: number = 0;
  private qy: number = 0;
  private qz: number = 0;

  // Gyro bias & freshness tracking
  private gyroBiasX: number = 0;
  private gyroBiasY: number = 0;
  private gyroBiasZ: number = 0;
  private prevWx: number = 0;
  private prevWy: number = 0;
  private prevWz: number = 0;
  private hasPrevW: boolean = false;
  private lastGyroTsNs: number = 0;
  private lastGyroMs: number = 0;
  private gyroFresh: boolean = false;
  private gyroNeedsInitBias: boolean = false;

  // 2-pole LPF linear accel in initial frame
  private f1x: number = 0;
  private f1y: number = 0;
  private f1z: number = 0;
  private f2x: number = 0;
  private f2y: number = 0;
  private f2z: number = 0;
  private hasFilt: boolean = false;

  // Sliding windows for variance-based stillness detection
  private winAx: Float32Array = new Float32Array(12);
  private winAy: Float32Array = new Float32Array(12);
  private winAz: Float32Array = new Float32Array(12);
  private winIdx: number = 0;
  private winCount: number = 0;
  private winWx: Float32Array = new Float32Array(12);
  private winWy: Float32Array = new Float32Array(12);
  private winWz: Float32Array = new Float32Array(12);
  private wWinIdx: number = 0;
  private wWinCount: number = 0;

  // Motion integration state
  private moving: boolean = false;
  private vx: number = 0;
  private vy: number = 0;
  private prevAx: number = 0;
  private prevAy: number = 0;
  private peakSpeed: number = 0;
  private lowAccelTime: number = 0;
  private parkTime: number = 0;
  private parkProgM: number = 0;
  private stopConfirmS: number = 0;
  private stillTime: number = 0;
  private stillHoldS: number = 0;
  private steadyBiasTime: number = 0;
  private liftCandTime: number = 0;
  private lifted: boolean = false;
  private touchdownHold: number = 0;
  private clockS: number = 0;
  private lockUntilX: number = 0;
  private lockSignX: number = 0;
  private lockUntilY: number = 0;
  private lockSignY: number = 0;

  // Telemetry accumulators
  private strokeX: number = 0;
  private strokeY: number = 0;
  private totalDistM: number = 0;
  private accDx: number = 0;
  private accDy: number = 0;
  private lastTsNs: number = 0;

  private sampleCount: number = 0;
  private hzWindowStart: number = 0;
  private currentHz: number = 0;
  private lastTelemetryMs: number = 0;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: ImuMouseTelemetry) => void) | null = null;
  private boundAccelCb: ((data: sensor.AccelerometerResponse) => void) | null = null;
  private boundGyroCb: ((data: sensor.GyroscopeResponse) => void) | null = null;

  public setCallbacks(
    onDelta: (dx: number, dy: number) => void,
    onTelemetry: (t: ImuMouseTelemetry) => void
  ): void {
    this.onDelta = onDelta;
    this.onTelemetry = onTelemetry;
  }

  public setDpiScale(scale: number): void {
    this.dpiScale = Math.max(0.4, Math.min(6.0, scale));
  }

  public setInvertAxes(inv: boolean): void {
    if (this.invertAxes !== inv) {
      this.invertAxes = inv;
      this.hasFilt = false;
      this.haltMotion();
    }
  }

  public setPaused(p: boolean): void {
    const wasPaused: boolean = this.paused;
    this.paused = p;
    if (p) {
      this.haltMotion();
    } else if (wasPaused) {
      this.hasFilt = false;
      this.hasPrevW = false;
      this.winIdx = 0;
      this.winCount = 0;
      this.wWinIdx = 0;
      this.wWinCount = 0;
      this.stillTime = 0;
      this.stillHoldS = 0;
      this.steadyBiasTime = 0;
      this.liftCandTime = 0;
      this.lifted = false;
      this.touchdownHold = 0;
      this.haltMotion();
    }
  }

  public recalibrate(): void {
    this.calibrating = true;
    this.calibCount = 0;
    this.sumAx = 0;
    this.sumAy = 0;
    this.sumAz = 0;
    this.sumSqX = 0;
    this.sumSqY = 0;
    this.minAx = 999;
    this.maxAx = -999;
    this.minAy = 999;
    this.maxAy = -999;
    this.minAz = 999;
    this.maxAz = -999;
    this.wCalibCount = 0;
    this.sumWx = 0;
    this.sumWy = 0;
    this.sumWz = 0;
    this.minWx = 999;
    this.maxWx = -999;
    this.minWy = 999;
    this.maxWy = -999;
    this.minWz = 999;
    this.maxWz = -999;
    this.gyroBiasX = 0;
    this.gyroBiasY = 0;
    this.gyroBiasZ = 0;
    this.hasPrevW = false;
    this.lastGyroTsNs = 0;
    this.lastGyroMs = 0;
    this.gyroFresh = false;
    this.gyroNeedsInitBias = false;
    this.lastTsNs = 0;
    this.hasFilt = false;
    this.f1x = 0;
    this.f1y = 0;
    this.f1z = 0;
    this.f2x = 0;
    this.f2y = 0;
    this.f2z = 0;
    this.winIdx = 0;
    this.winCount = 0;
    this.wWinIdx = 0;
    this.wWinCount = 0;
    this.haltMotion();
    this.lifted = false;
    this.liftCandTime = 0;
    this.stillTime = 0;
    this.stillHoldS = 0;
    this.steadyBiasTime = 0;
    this.touchdownHold = 0;
    this.clockS = 0;
    this.strokeX = 0;
    this.strokeY = 0;
    this.totalDistM = 0;
    this.accDx = 0;
    this.accDy = 0;
    if (this.running) {
      this.emitTelemetry('静放手机 0.5 秒校准 6 轴零偏...', '校准 0%', false, 0, 0, true);
    }
  }

  public start(): string {
    if (this.running) {
      return '';
    }
    this.recalibrate();
    this.gMag0 = 9.80665;
    this.u0x = 0;
    this.u0y = 0;
    this.u0z = 1;
    this.buildNeutralBasis(this.u0x, this.u0y, this.u0z);
    this.qw = 1;
    this.qx = 0;
    this.qy = 0;
    this.qz = 0;
    this.sampleCount = 0;
    this.hzWindowStart = Date.now();
    this.currentHz = 0;

    // 1) 100Hz gyroscope: midpoint quaternion integration (body -> initial frame)
    this.boundGyroCb = (d: sensor.GyroscopeResponse) => {
      if (!this.running) {
        return;
      }
      if (!Number.isFinite(d.x) || !Number.isFinite(d.y) || !Number.isFinite(d.z) ||
        !Number.isFinite(d.timestamp) || d.timestamp < 0) {
        return;
      }
      let gDt: number = 0.01;
      if (d.timestamp > 0) {
        if (this.lastGyroTsNs > 0) {
          if (d.timestamp <= this.lastGyroTsNs) {
            // Timestamp went backwards (sleep/wake, NTP/sensor-hub resync, or handover):
            // re-baseline on any rollback > 50ms instead of stalling or dropping samples.
            if (this.lastGyroTsNs - d.timestamp > 5e7) {
              this.lastGyroTsNs = d.timestamp;
              this.hasPrevW = false;
            }
            return;
          }
          const dSec: number = (d.timestamp - this.lastGyroTsNs) / 1e9;
          if (dSec <= 0.0002) {
            return;
          }
          if (dSec <= 0.08) {
            gDt = dSec;
          } else {
            // Genuine long gap (GC / scheduling / wake): clamp to a sane interval and restart the
            // midpoint integrator so the segment is neither under-integrated nor smeared.
            gDt = 0.05;
            this.hasPrevW = false;
            this.hasFilt = false;
          }
        }
        this.lastGyroTsNs = d.timestamp;
      } else if (this.lastGyroTsNs > 0) {
        return;
      }
      this.lastGyroMs = Date.now();
      this.gyroFresh = true;

      if (this.calibrating) {
        this.sumWx += d.x;
        this.sumWy += d.y;
        this.sumWz += d.z;
        if (d.x < this.minWx) this.minWx = d.x;
        if (d.x > this.maxWx) this.maxWx = d.x;
        if (d.y < this.minWy) this.minWy = d.y;
        if (d.y > this.maxWy) this.maxWy = d.y;
        if (d.z < this.minWz) this.minWz = d.z;
        if (d.z > this.maxWz) this.maxWz = d.z;
        this.wCalibCount++;
        return;
      }

      this.winWx[this.wWinIdx] = d.x;
      this.winWy[this.wWinIdx] = d.y;
      this.winWz[this.wWinIdx] = d.z;
      this.wWinIdx = (this.wWinIdx + 1) % this.WIN_LEN;
      if (this.wWinCount < this.WIN_LEN) {
        this.wWinCount++;
      }

      const wx: number = d.x - this.gyroBiasX;
      const wy: number = d.y - this.gyroBiasY;
      const wz: number = d.z - this.gyroBiasZ;

      const mx: number = this.hasPrevW ? 0.5 * (this.prevWx + wx) : wx;
      const my: number = this.hasPrevW ? 0.5 * (this.prevWy + wy) : wy;
      const mz: number = this.hasPrevW ? 0.5 * (this.prevWz + wz) : wz;
      this.prevWx = wx;
      this.prevWy = wy;
      this.prevWz = wz;
      this.hasPrevW = true;

      this.integrateQuaternion(mx, my, mz, gDt);
    };
    try {
      sensor.on(sensor.SensorId.GYROSCOPE, this.boundGyroCb, { interval: 10000000 });
    } catch (_e) {
      this.boundGyroCb = null;
    }

    // 2) Primary 100Hz accelerometer
    this.boundAccelCb = (data: sensor.AccelerometerResponse) => {
      this.onSample(data);
    };
    try {
      sensor.on(sensor.SensorId.ACCELEROMETER, this.boundAccelCb, { interval: 10000000 });
      this.running = true;
    } catch (e) {
      this.stopGyroHelper();
      this.boundAccelCb = null;
      hilog.error(DOMAIN, TAG, 'AccelMouseTracker failed: %{public}s', JSON.stringify(e));
      return `加速度传感器启动失败: ${JSON.stringify(e)}`;
    }
    this.emitTelemetry('静放手机 0.5 秒校准 6 轴零偏...', '校准 0%', false, 0, 0, true);
    hilog.info(DOMAIN, TAG, 'AccelMouseTracker started (Fixed-Frame Impulse + Rest Anchor + Lift Reset)');
    return '';
  }

  private stopGyroHelper(): void {
    if (this.boundGyroCb) {
      try {
        sensor.off(sensor.SensorId.GYROSCOPE, this.boundGyroCb);
      } catch (_e) {
      }
      this.boundGyroCb = null;
    }
  }

  public stop(): void {
    if (!this.running) {
      this.stopGyroHelper();
      if (this.boundAccelCb) {
        try {
          sensor.off(sensor.SensorId.ACCELEROMETER, this.boundAccelCb);
        } catch (_e) {
        }
        this.boundAccelCb = null;
      }
      return;
    }
    this.running = false;
    this.stopGyroHelper();
    if (this.boundAccelCb) {
      try {
        sensor.off(sensor.SensorId.ACCELEROMETER, this.boundAccelCb);
      } catch (_e) {
      }
      this.boundAccelCb = null;
    }
    this.calibrating = true;
    this.calibCount = 0;
    this.sumAx = 0;
    this.sumAy = 0;
    this.sumAz = 0;
    this.sumSqX = 0;
    this.sumSqY = 0;
    this.minAx = 999;
    this.maxAx = -999;
    this.minAy = 999;
    this.maxAy = -999;
    this.minAz = 999;
    this.maxAz = -999;
    this.wCalibCount = 0;
    this.sumWx = 0;
    this.sumWy = 0;
    this.sumWz = 0;
    this.minWx = 999;
    this.maxWx = -999;
    this.minWy = 999;
    this.maxWy = -999;
    this.minWz = 999;
    this.maxWz = -999;
    this.gyroBiasX = 0;
    this.gyroBiasY = 0;
    this.gyroBiasZ = 0;
    this.prevWx = 0;
    this.prevWy = 0;
    this.prevWz = 0;
    this.hasPrevW = false;
    this.lastGyroTsNs = 0;
    this.lastGyroMs = 0;
    this.gyroFresh = false;
    this.gyroNeedsInitBias = false;
    this.gMag0 = 9.80665;
    this.noiseStd = 0.035;
    this.u0x = 0;
    this.u0y = 0;
    this.u0z = 1;
    this.buildNeutralBasis(this.u0x, this.u0y, this.u0z);
    this.qw = 1;
    this.qx = 0;
    this.qy = 0;
    this.qz = 0;
    this.f1x = 0;
    this.f1y = 0;
    this.f1z = 0;
    this.f2x = 0;
    this.f2y = 0;
    this.f2z = 0;
    this.hasFilt = false;
    this.winIdx = 0;
    this.winCount = 0;
    this.wWinIdx = 0;
    this.wWinCount = 0;
    this.haltMotion();
    this.lifted = false;
    this.liftCandTime = 0;
    this.stillTime = 0;
    this.stillHoldS = 0;
    this.steadyBiasTime = 0;
    this.touchdownHold = 0;
    this.clockS = 0;
    this.lockUntilX = 0;
    this.lockSignX = 0;
    this.lockUntilY = 0;
    this.lockSignY = 0;
    this.strokeX = 0;
    this.strokeY = 0;
    this.totalDistM = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.lastTsNs = 0;
    this.sampleCount = 0;
    this.hzWindowStart = 0;
    this.currentHz = 0;
    this.lastTelemetryMs = 0;
    this.calibrating = false;
    try {
      this.emitTelemetry('已停止', '0Hz', false, 0, 0, true);
    } finally {
      this.calibrating = true;
    }
  }

  private haltMotion(keepBrakeLock: boolean = false): void {
    this.vx = 0;
    this.vy = 0;
    this.prevAx = 0;
    this.prevAy = 0;
    this.moving = false;
    this.lowAccelTime = 0;
    this.parkTime = 0;
    this.parkProgM = 0;
    this.peakSpeed = 0;
    this.accDx = 0;
    this.accDy = 0;
    if (!keepBrakeLock) {
      this.lockUntilX = 0;
      this.lockSignX = 0;
      this.lockUntilY = 0;
      this.lockSignY = 0;
    }
  }

  /** Build orthonormal tangent basis (ex, ey) perpendicular to unit gravity (ux,uy,uz). */
  private buildNeutralBasis(ux: number, uy: number, uz: number): void {
    // Exact double cross product g0 x (+X x g0) = (uy^2 + uz^2, -ux*uy, -ux*uz)
    const rx: number = uy * uy + uz * uz;
    const ry: number = -ux * uy;
    const rz: number = -ux * uz;
    const rLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
    if (rLen > 1e-6) {
      this.exX = rx / rLen;
      this.exY = ry / rLen;
      this.exZ = rz / rLen;
    } else {
      this.exX = 0;
      this.exY = 0;
      this.exZ = ux >= 0 ? -1 : 1;
    }
    this.eyX = uy * this.exZ - uz * this.exY;
    this.eyY = uz * this.exX - ux * this.exZ;
    this.eyZ = ux * this.exY - uy * this.exX;
    const yLen: number = Math.sqrt(this.eyX * this.eyX + this.eyY * this.eyY + this.eyZ * this.eyZ);
    if (yLen > 1e-4) {
      this.eyX /= yLen;
      this.eyY /= yLen;
      this.eyZ /= yLen;
    }
  }

  private normalizeQuaternion(): void {
    const n: number = Math.sqrt(this.qw * this.qw + this.qx * this.qx + this.qy * this.qy + this.qz * this.qz);
    if (n > 1e-6) {
      const inv: number = 1.0 / n;
      this.qw *= inv;
      this.qx *= inv;
      this.qy *= inv;
      this.qz *= inv;
    } else {
      this.qw = 1;
      this.qx = 0;
      this.qy = 0;
      this.qz = 0;
    }
  }

  /** Right-multiply q by small rotation dq (body-frame angular velocity). */
  private integrateQuaternion(wx: number, wy: number, wz: number, dt: number): void {
    const wLen: number = Math.sqrt(wx * wx + wy * wy + wz * wz);
    const theta: number = wLen * dt;
    if (theta < 1e-8) {
      return;
    }
    const half: number = 0.5 * theta;
    const s: number = Math.sin(half) / wLen;
    const dw: number = Math.cos(half);
    const dx: number = wx * s;
    const dy: number = wy * s;
    const dz: number = wz * s;

    const w: number = this.qw;
    const x: number = this.qx;
    const y: number = this.qy;
    const z: number = this.qz;
    this.qw = w * dw - x * dx - y * dy - z * dz;
    this.qx = w * dx + x * dw + y * dz - z * dy;
    this.qy = w * dy - x * dz + y * dw + z * dx;
    this.qz = w * dz + x * dy - y * dx + z * dw;
    this.normalizeQuaternion();
  }

  /** Rotate vector v by quaternion q (v_out = R(q) * v). */
  private rotateVec(vx: number, vy: number, vz: number): number[] {
    const w: number = this.qw;
    const x: number = this.qx;
    const y: number = this.qy;
    const z: number = this.qz;
    const tx: number = 2.0 * (y * vz - z * vy);
    const ty: number = 2.0 * (z * vx - x * vz);
    const tz: number = 2.0 * (x * vy - y * vx);
    return [
      vx + w * tx + (y * tz - z * ty),
      vy + w * ty + (z * tx - x * tz),
      vz + w * tz + (x * ty - y * tx)
    ];
  }

  /**
   * Shortest-arc quaternion qe mapping unit vector a -> unit vector b.
   * Returns [w, x, y, z].
   */
  private alignQuat(ax: number, ay: number, az: number, bx: number, by: number, bz: number): number[] {
    const aL: number = Math.sqrt(ax * ax + ay * ay + az * az);
    const bL: number = Math.sqrt(bx * bx + by * by + bz * bz);
    if (aL < 1e-6 || bL < 1e-6) {
      return [1, 0, 0, 0];
    }
    const ux: number = ax / aL;
    const uy: number = ay / aL;
    const uz: number = az / aL;
    const vx: number = bx / bL;
    const vy: number = by / bL;
    const vz: number = bz / bL;
    const dot: number = ux * vx + uy * vy + uz * vz;
    if (dot > 0.999999) {
      return [1, 0, 0, 0];
    }
    if (dot < -0.999999) {
      let cx: number = -uy;
      let cy: number = ux;
      let cz: number = 0;
      let cl: number = Math.sqrt(cx * cx + cy * cy + cz * cz);
      if (cl < 1e-4) {
        cx = 1;
        cy = 0;
        cz = 0;
        cl = 1;
      }
      return [0, cx / cl, cy / cl, cz / cl];
    }
    const cw: number = 1.0 + dot;
    const cx: number = uy * vz - uz * vy;
    const cy: number = uz * vx - ux * vz;
    const cz: number = ux * vy - uy * vx;
    const n: number = Math.sqrt(cw * cw + cx * cx + cy * cy + cz * cz) || 1.0;
    return [cw / n, cx / n, cy / n, cz / n];
  }

  /**
   * Re-anchor tilt of q so measured resting gravity maps to u0. Yaw is preserved:
   * a real wrist twist is real orientation, and clearing it would rotate the fixed
   * horizontal axes and mis-project the next push.
   */
  private reanchorGravity(amx: number, amy: number, amz: number): void {
    const mL: number = Math.sqrt(amx * amx + amy * amy + amz * amz);
    if (mL < 5.0) {
      return;
    }
    const aI: number[] = this.rotateVec(amx / mL, amy / mL, amz / mL);
    const qe: number[] = this.alignQuat(aI[0], aI[1], aI[2], this.u0x, this.u0y, this.u0z);
    const ew: number = qe[0], ex: number = qe[1], ey: number = qe[2], ez: number = qe[3];
    const qw0: number = this.qw, qx0: number = this.qx, qy0: number = this.qy, qz0: number = this.qz;
    this.qw = ew * qw0 - ex * qx0 - ey * qy0 - ez * qz0;
    this.qx = ew * qx0 + ex * qw0 + ey * qz0 - ez * qy0;
    this.qy = ew * qy0 - ex * qz0 + ey * qw0 + ez * qx0;
    this.qz = ew * qz0 + ex * qy0 - ey * qx0 + ez * qw0;
    this.normalizeQuaternion();
    this.gMag0 = this.gMag0 * 0.9 + mL * 0.1;
  }

  private emitDispMeters(dxM: number, dyM: number): number[] {
    this.strokeX += dxM;
    this.strokeY += dyM;
    this.totalDistM += Math.sqrt(dxM * dxM + dyM * dyM);
    const scale: number = this.BASE_PX_PER_METER * this.dpiScale;
    this.accDx += dxM * scale;
    this.accDy += dyM * scale;
    const sx: number = Math.round(this.accDx);
    const sy: number = Math.round(this.accDy);
    this.accDx -= sx;
    this.accDy -= sy;
    return [sx, sy];
  }

  private onSample(data: sensor.AccelerometerResponse): void {
    if (!this.running) {
      return;
    }
    if (!Number.isFinite(data.x) || !Number.isFinite(data.y) || !Number.isFinite(data.z) ||
      !Number.isFinite(data.timestamp) || data.timestamp < 0) {
      return;
    }

    let dt: number = 0.01;
    if (data.timestamp > 0) {
      if (this.lastTsNs > 0) {
        if (data.timestamp <= this.lastTsNs) {
          // Sensor clock restarted or rolled back > 50ms: re-baseline instead of stalling.
          if (this.lastTsNs - data.timestamp > 5e7) {
            this.lastTsNs = data.timestamp;
            this.hasFilt = false;
            this.hasPrevW = false;
          }
          return;
        }
        const dSec: number = (data.timestamp - this.lastTsNs) / 1e9;
        if (dSec <= 0.0005) {
          return;
        }
        if (dSec <= 0.1) {
          dt = dSec;
        } else {
          dt = 0.05;
          this.hasFilt = false;
          this.hasPrevW = false;
        }
      }
      this.lastTsNs = data.timestamp;
    } else if (this.lastTsNs > 0) {
      return;
    }

    const now: number = Date.now();
    this.sampleCount++;
    if (now < this.hzWindowStart) {
      this.hzWindowStart = now;
      this.sampleCount = 1;
    } else if (now - this.hzWindowStart >= 1000) {
      this.currentHz = Math.round((this.sampleCount * 1000) / Math.max(1, now - this.hzWindowStart));
      this.sampleCount = 0;
      this.hzWindowStart = now;
    }

    if (this.calibrating) {
      this.calibCount++;
      this.sumAx += data.x;
      this.sumAy += data.y;
      this.sumAz += data.z;
      this.sumSqX += data.x * data.x;
      this.sumSqY += data.y * data.y;
      if (data.x < this.minAx) this.minAx = data.x;
      if (data.x > this.maxAx) this.maxAx = data.x;
      if (data.y < this.minAy) this.minAy = data.y;
      if (data.y > this.maxAy) this.maxAy = data.y;
      if (data.z < this.minAz) this.minAz = data.z;
      if (data.z > this.maxAz) this.maxAz = data.z;

      const aSpread: number = Math.max(
        this.maxAx - this.minAx,
        Math.max(this.maxAy - this.minAy, this.maxAz - this.minAz)
      );
      const wSpread: number = this.wCalibCount > 0 ? Math.max(
        this.maxWx - this.minWx,
        Math.max(this.maxWy - this.minWy, this.maxWz - this.minWz)
      ) : 0;
      const wMaxAbs: number = this.wCalibCount > 0 ? Math.max(
        Math.max(Math.abs(this.minWx), Math.abs(this.maxWx)),
        Math.max(
          Math.max(Math.abs(this.minWy), Math.abs(this.maxWy)),
          Math.max(Math.abs(this.minWz), Math.abs(this.maxWz))
        )
      ) : 0;
      if (aSpread > 0.65 || wSpread > 0.18 || wMaxAbs > 0.25) {
        this.calibCount = 0;
        this.sumAx = 0;
        this.sumAy = 0;
        this.sumAz = 0;
        this.sumSqX = 0;
        this.sumSqY = 0;
        this.minAx = 999;
        this.maxAx = -999;
        this.minAy = 999;
        this.maxAy = -999;
        this.minAz = 999;
        this.maxAz = -999;
        this.wCalibCount = 0;
        this.sumWx = 0;
        this.sumWy = 0;
        this.sumWz = 0;
        this.minWx = 999;
        this.maxWx = -999;
        this.minWy = 999;
        this.maxWy = -999;
        this.minWz = 999;
        this.maxWz = -999;
        this.emitTelemetry('检测到晃动，请保持手机静止...', '等待静止', false, 0, 0, false);
        return;
      }

      const pct: number = Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES));
      if (this.calibCount >= this.CALIB_SAMPLES) {
        const n: number = this.calibCount;
        const mx: number = this.sumAx / n;
        const my: number = this.sumAy / n;
        const mz: number = this.sumAz / n;
        const gm: number = Math.sqrt(mx * mx + my * my + mz * mz);
        // A usable gravity reading is mandatory: without it u0 stays at the flat-phone default and
        // every subsequent projection is wrong (phone on its side would fly off immediately).
        // Keep waiting instead of declaring ready.
        if (gm <= 2.0) {
          this.calibCount = 0;
          this.sumAx = 0;
          this.sumAy = 0;
          this.sumAz = 0;
          this.sumSqX = 0;
          this.sumSqY = 0;
          this.minAx = 999;
          this.maxAx = -999;
          this.minAy = 999;
          this.maxAy = -999;
          this.minAz = 999;
          this.maxAz = -999;
          this.emitTelemetry('未检测到重力 · 请平放手机', '等待重力读数', false, 0, 0, false);
          return;
        }
        this.gMag0 = gm;
        this.u0x = mx / gm;
        this.u0y = my / gm;
        this.u0z = mz / gm;
        this.buildNeutralBasis(this.u0x, this.u0y, this.u0z);
        const varX: number = Math.max(0, this.sumSqX / n - mx * mx);
        const varY: number = Math.max(0, this.sumSqY / n - my * my);
        this.noiseStd = Math.max(0.025, Math.min(0.12, Math.sqrt(Math.max(varX, varY))));
        if (this.wCalibCount > 0) {
          this.gyroBiasX = this.sumWx / this.wCalibCount;
          this.gyroBiasY = this.sumWy / this.wCalibCount;
          this.gyroBiasZ = this.sumWz / this.wCalibCount;
          this.gyroNeedsInitBias = false;
        } else if (this.boundGyroCb !== null) {
          this.gyroNeedsInitBias = true;
        }
        this.qw = 1;
        this.qx = 0;
        this.qy = 0;
        this.qz = 0;
        this.hasPrevW = false;
        this.hasFilt = false;
        this.f1x = 0;
        this.f1y = 0;
        this.f1z = 0;
        this.f2x = 0;
        this.f2y = 0;
        this.f2z = 0;
        this.winIdx = 0;
        this.winCount = 0;
        this.wWinIdx = 0;
        this.wWinCount = 0;
        this.stillTime = 0;
        this.liftCandTime = 0;
        this.lifted = false;
        this.touchdownHold = 0;
        this.calibrating = false;
        hilog.info(DOMAIN, TAG,
          'Accel calibrated: |g|=%{public}s u0=(%{public}s,%{public}s,%{public}s) std=%{public}s',
          this.gMag0.toFixed(3), this.u0x.toFixed(3), this.u0y.toFixed(3), this.u0z.toFixed(3),
          this.noiseStd.toFixed(4));
        this.emitTelemetry('位移飞鼠就绪 · 推拉即动 / 抬起重置', `噪底 ${this.noiseStd.toFixed(3)} · ${this.currentHz}Hz`, true, 0, 0, true);
      } else {
        this.emitTelemetry(`静放校准中 ${pct}%...`, '请勿移动手机', false, 0, 0, false);
      }
      return;
    }

    if (this.paused) {
      this.haltMotion();
      this.emitTelemetry('已暂停', `位移飞鼠 · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    this.clockS += dt;
    this.gyroFresh = this.boundGyroCb !== null && (now >= this.lastGyroMs && now - this.lastGyroMs < 250);

    // ---- 1. Transform body accel into FIXED initial frame, subtract fixed gravity ----
    const aI: number[] = this.rotateVec(data.x, data.y, data.z);
    const linX: number = aI[0] - this.gMag0 * this.u0x;
    const linY: number = aI[1] - this.gMag0 * this.u0y;
    const linZ: number = aI[2] - this.gMag0 * this.u0z;

    // 2-pole critically damped unity-DC-gain LPF (~13ms/stage)
    if (!this.hasFilt) {
      this.f1x = linX;
      this.f1y = linY;
      this.f1z = linZ;
      this.f2x = linX;
      this.f2y = linY;
      this.f2z = linZ;
      this.hasFilt = true;
    } else {
      const alpha: number = 1.0 - Math.exp(-dt / this.LPF_TAU_S);
      this.f1x += alpha * (linX - this.f1x);
      this.f1y += alpha * (linY - this.f1y);
      this.f1z += alpha * (linZ - this.f1z);
      this.f2x += alpha * (this.f1x - this.f2x);
      this.f2y += alpha * (this.f1y - this.f2y);
      this.f2z += alpha * (this.f1z - this.f2z);
    }

    // Project onto fixed initial tangent basis (+X right, +Y cursor-down)
    let ax: number = this.f2x * this.exX + this.f2y * this.exY + this.f2z * this.exZ;
    let ay: number = -(this.f2x * this.eyX + this.f2y * this.eyY + this.f2z * this.eyZ);
    const az: number = this.f2x * this.u0x + this.f2y * this.u0y + this.f2z * this.u0z;
    if (this.invertAxes) {
      ax = -ax;
      ay = -ay;
    }

    // ---- 2. Sliding windows (raw body accel & gyro) for variance-based stillness ----
    this.winAx[this.winIdx] = data.x;
    this.winAy[this.winIdx] = data.y;
    this.winAz[this.winIdx] = data.z;
    this.winIdx = (this.winIdx + 1) % this.WIN_LEN;
    if (this.winCount < this.WIN_LEN) {
      this.winCount++;
    }

    let aStd: number = 999;
    let amx: number = data.x;
    let amy: number = data.y;
    let amz: number = data.z;
    let aMagMean: number = Math.sqrt(data.x * data.x + data.y * data.y + data.z * data.z);
    if (this.winCount >= this.WIN_LEN) {
      let sx: number = 0, sy: number = 0, sz: number = 0;
      let sxx: number = 0, syy: number = 0, szz: number = 0;
      for (let i = 0; i < this.WIN_LEN; i++) {
        const vxI: number = this.winAx[i];
        const vyI: number = this.winAy[i];
        const vzI: number = this.winAz[i];
        sx += vxI;
        sy += vyI;
        sz += vzI;
        sxx += vxI * vxI;
        syy += vyI * vyI;
        szz += vzI * vzI;
      }
      const invN: number = 1.0 / this.WIN_LEN;
      const invB: number = 1.0 / (this.WIN_LEN - 1);
      const varX: number = Math.max(0, (sxx - sx * sx * invN) * invB);
      const varY: number = Math.max(0, (syy - sy * sy * invN) * invB);
      const varZ: number = Math.max(0, (szz - sz * sz * invN) * invB);
      aStd = Math.sqrt(Math.max(varX, Math.max(varY, varZ)));
      amx = sx * invN;
      amy = sy * invN;
      amz = sz * invN;
      aMagMean = Math.sqrt(amx * amx + amy * amy + amz * amz);
    }

    let wStd: number = 999;
    let wMeanMag: number = 999;
    let wmx: number = 0, wmy: number = 0, wmz: number = 0;
    if (this.wWinCount >= this.WIN_LEN) {
      let sx: number = 0, sy: number = 0, sz: number = 0;
      let sxx: number = 0, syy: number = 0, szz: number = 0;
      for (let i = 0; i < this.WIN_LEN; i++) {
        const gxI: number = this.winWx[i];
        const gyI: number = this.winWy[i];
        const gzI: number = this.winWz[i];
        sx += gxI;
        sy += gyI;
        sz += gzI;
        sxx += gxI * gxI;
        syy += gyI * gyI;
        szz += gzI * gzI;
      }
      const invN: number = 1.0 / this.WIN_LEN;
      const invB: number = 1.0 / (this.WIN_LEN - 1);
      const varX: number = Math.max(0, (sxx - sx * sx * invN) * invB);
      const varY: number = Math.max(0, (syy - sy * sy * invN) * invB);
      const varZ: number = Math.max(0, (szz - sz * sz * invN) * invB);
      wStd = Math.sqrt(Math.max(varX, Math.max(varY, varZ)));
      wmx = sx * invN;
      wmy = sy * invN;
      wmz = sz * invN;
      wMeanMag = Math.sqrt(
        (wmx - this.gyroBiasX) * (wmx - this.gyroBiasX) +
        (wmy - this.gyroBiasY) * (wmy - this.gyroBiasY) +
        (wmz - this.gyroBiasZ) * (wmz - this.gyroBiasZ)
      );
    }

    // Late gyro bias initialization
    if (this.gyroNeedsInitBias && this.gyroFresh && this.wWinCount >= this.WIN_LEN &&
      wStd < 0.06 && wMeanMag < 0.36 && aMagMean > 2.0 && Math.abs(aMagMean - this.gMag0) < 0.5) {
      this.gyroBiasX = wmx;
      this.gyroBiasY = wmy;
      this.gyroBiasZ = wmz;
      this.hasPrevW = false;
      this.gyroNeedsInitBias = false;
      this.hasFilt = false;
      this.haltMotion();
    }

    // ---- Stillness classification ----
    // A CONSTANT-VELOCITY glide also has near-zero acceleration variance, so variance can NEVER
    // by itself mean "stopped" (that zeroed velocity mid-stroke -> cursor snapped back).
    // A real stop additionally requires the phone to stop making PROGRESS: if the integrated step
    // magnitude is still meaningful, the phone is moving and must keep its velocity.
    // Sustained for 300ms so a brief quiet instant inside a stroke can never re-anchor.
    const accelQuiet: boolean = this.winCount >= this.WIN_LEN && aStd < 0.09 &&
      Math.abs(aMagMean - this.gMag0) < 0.35;
    const gyroQuiet: boolean = !this.gyroFresh || (this.wWinCount >= this.WIN_LEN && wStd < 0.12 && wMeanMag < 0.30);
    const accelStill: boolean = accelQuiet;
    const motionLow: boolean = Math.sqrt(this.vx * this.vx + this.vy * this.vy) < 0.035;
    const quietNow: boolean = accelQuiet && gyroQuiet && motionLow;
    if (quietNow) {
      this.stillHoldS += dt;
    } else {
      this.stillHoldS = 0;
    }
    const isStill: boolean = quietNow && this.stillHoldS >= 0.30;

    // ---- 2b. Accel-only gravity fallback when gyro is absent or stalled ----
    // Without gyro the quaternion cannot track tilt; re-anchor directly from the resting accel
    // mean whenever the phone is quiet so an unpause after a stall never leaves stale gravity.
    if (!this.gyroFresh && accelStill) {
      this.reanchorGravity(amx, amy, amz);
    }

    // ---- 2c. Steady-gyro bias absorption (thermal drift / post-calibration bias shift) ----
    // accelStill already proves the gravity direction in the body frame is NOT changing, i.e. the
    // phone is not physically tilting. Therefore any steady non-zero body-frame rate measured
    // under accelStill must be gyro bias, not real tilt rotation. Yaw is the exception: a flat
    // phone spinning around vertical keeps gravity body-fixed, so yaw bias is absorbed only via a
    // CLAMPED step (|Δz| <= 0.03 per event) that always makes progress and cannot stall.
    // Requiring wStd < 0.015 keeps decaying camera-bump settling transients out.
    //
    // IMPORTANT: this block must NOT return. Returning here would skip lift detection /
    // touchdown unlock below, and since the condition stays true every frame while resting with a
    // constant yaw bias, `lifted` could never be released -> cursor permanently dead with no error.
    // Absorption is a rate-limited event: reset steadyBiasTime after each absorption so at most
    // one absorption happens per 0.15s and the motion pipeline below always runs.
    if (this.gyroFresh && this.wWinCount >= this.WIN_LEN && accelStill &&
      wStd < 0.015 && wMeanMag >= 0.02 && wMeanMag < 0.40) {
      this.steadyBiasTime += dt;
      if (this.steadyBiasTime >= 0.15) {
        const bA2: number = 1.0 - Math.exp(-dt / 0.10);
        this.gyroBiasX += (wmx - this.gyroBiasX) * bA2;
        this.gyroBiasY += (wmy - this.gyroBiasY) * bA2;
        // Clamped Z absorption: always moves toward the measured mean, never gated out entirely.
        let dzStep: number = wmz - this.gyroBiasZ;
        if (dzStep > 0.03) {
          dzStep = 0.03;
        } else if (dzStep < -0.03) {
          dzStep = -0.03;
        }
        this.gyroBiasZ += dzStep * bA2;
        this.hasPrevW = false;
        this.reanchorGravity(amx, amy, amz);
        if (this.moving) {
          this.haltMotion();
        }
        this.hasFilt = false;
        this.steadyBiasTime = 0;
        this.emitMotionTelemetry(0, 0);
      }
    } else {
      this.steadyBiasTime = 0;
    }

    // ---- 3. Lift detection & touchdown re-anchor ----
    const rawMag: number = Math.sqrt(data.x * data.x + data.y * data.y + data.z * data.z);
    const rawDev: number = Math.abs(rawMag - this.gMag0);
    if (!this.lifted) {
      if (Math.abs(az) > 1.3 || rawDev > 1.2) {
        this.liftCandTime += dt;
        if (Math.abs(az) > 2.2 || this.liftCandTime >= 0.08) {
          this.lifted = true;
          this.liftCandTime = 0;
          this.stillTime = 0;
          this.stillHoldS = 0;
          this.steadyBiasTime = 0;
          this.haltMotion();
          this.emitTelemetry('抬起重置 · 放回桌面自动对齐', `累计 ${(this.totalDistM * 100).toFixed(1)}cm · ${this.currentHz}Hz`, true, 0, 0, false);
          return;
        }
      } else {
        this.liftCandTime = 0;
      }
    } else {
      this.haltMotion();
      // Touchdown detection while lifted must NOT reuse `isStill` (which now demands 300ms of
      // quiet + low speed). Landing simply needs the phone to be quiet and back at ~1g.
      if (accelQuiet) {
        this.stillTime += dt;
        if (this.stillTime >= 0.10) {
          this.reanchorGravity(amx, amy, amz);
          if (this.gyroFresh && this.wWinCount >= this.WIN_LEN && wStd < 0.06 && wMeanMag < 0.30) {
            this.gyroBiasX = wmx;
            this.gyroBiasY = wmy;
            this.gyroBiasZ = wmz;
            this.hasPrevW = false;
          }
          this.lifted = false;
          this.stillTime = 0;
          this.stillHoldS = 0;
          this.steadyBiasTime = 0;
          this.touchdownHold = 0.08;
          this.hasFilt = false;
          return;
        }
      } else {
        this.stillTime = 0;
      }
      this.emitTelemetry('抬起重置 · 放回桌面自动对齐', `累计 ${(this.totalDistM * 100).toFixed(1)}cm · ${this.currentHz}Hz`, true, 0, 0, false);
      return;
    }

    const aMag: number = Math.sqrt(ax * ax + ay * ay);
    const startThresh: number = Math.max(0.12, this.noiseStd * 3.5);
    // activeThresh must exceed residual accel from camera-bump rocking (0.012 rad * g ~ 0.12 m/s^2)
    // so a short pause with slight rocking still accumulates lowAccelTime and bleeds velocity to 0.
    const activeThresh: number = Math.max(0.14, this.noiseStd * 3.0);

    if (this.touchdownHold > 0) {
      if (aMag < startThresh) {
        this.touchdownHold = Math.max(0, this.touchdownHold - dt);
        this.haltMotion();
        this.emitMotionTelemetry(0, 0);
        return;
      }
      this.touchdownHold = 0;
    }

    // ---- 4. Confirmed-stop anchoring ----
    // Reached only on a genuine stop (quiet + low speed + 300ms sustained). Velocity is already
    // essentially zero here, so halting cannot "snap back"; we re-level gravity to kill the
    // accumulated tilt error before the next stroke begins.
    if (isStill) {
      if (this.moving) {
        this.haltMotion();
      }
      this.stillTime += dt;
      if (this.stillTime >= 0.05) {
        // Re-level gravity only. Do NOT touch gyro bias here: a real slow yaw during a pause
        // leaks a small body-X/Y component (camera-bump tilt), and absorbing it would corrupt
        // the bias every cycle into a slow tilt-drift feedback loop.
        this.reanchorGravity(amx, amy, amz);
        this.stillTime = 0.02;
      }
      this.hasFilt = false;
      this.emitMotionTelemetry(0, 0);
      return;
    } else {
      this.stillTime = 0;
    }

    // ---- 5. Directional anti-rebound lock after zero-crossing ----
    // Per-axis locks so an X-axis brake can never mask a simultaneous Y-axis brake.
    if (this.clockS < this.lockUntilX && this.lockSignX !== 0) {
      if (ax * this.lockSignX < 0 && Math.abs(ax) < 0.8) {
        ax = 0;
      } else {
        this.lockUntilX = 0;
        this.lockSignX = 0;
      }
    }
    if (this.clockS < this.lockUntilY && this.lockSignY !== 0) {
      if (ay * this.lockSignY < 0 && Math.abs(ay) < 0.8) {
        ay = 0;
      } else {
        this.lockUntilY = 0;
        this.lockSignY = 0;
      }
    }

    // ---- 6. Velocity integration ----
    if (!this.moving) {
      if (aMag < startThresh) {
        this.vx = 0;
        this.vy = 0;
        this.emitMotionTelemetry(0, 0);
        return;
      }
      this.moving = true;
      this.lowAccelTime = 0;
      this.peakSpeed = 0;
      // A new stroke begins: reset the per-stroke displacement readout (totalDistM keeps growing)
      this.strokeX = 0;
      this.strokeY = 0;
      this.vx = 0.5 * ax * dt;
      this.vy = 0.5 * ay * dt;
      this.prevAx = ax;
      this.prevAy = ay;
      // First-frame displacement is 1/2 * a * dt^2 = 1/2 * vx * dt (vx already holds 1/2*a*dt).
      const out0: number[] = this.emitDispMeters(0.5 * ax * dt * dt, 0.5 * ay * dt * dt);
      this.dispatchDelta(out0[0], out0[1]);
      return;
    }

    const oldVx: number = this.vx;
    const oldVy: number = this.vy;
    let nvx: number = oldVx + 0.5 * (this.prevAx + ax) * dt;
    let nvy: number = oldVy + 0.5 * (this.prevAy + ay) * dt;
    this.prevAx = ax;
    this.prevAy = ay;

    // Exact zero-crossing clamp on braking (never overshoot into reverse)
    // Independent per-axis locks: a simultaneous X+Y brake arms both, neither masks the other.
    if (oldVx !== 0 && ax * oldVx < 0 && nvx * oldVx <= 0) {
      nvx = 0;
      this.lockSignX = oldVx > 0 ? 1 : -1;
      this.lockUntilX = this.clockS + 0.10;
    }
    if (oldVy !== 0 && ay * oldVy < 0 && nvy * oldVy <= 0) {
      nvy = 0;
      this.lockSignY = oldVy > 0 ? 1 : -1;
      this.lockUntilY = this.clockS + 0.10;
    }

    // ---- Velocity decay + stop ----
    // KEY FIX for "cursor jumps back to origin while still moving":
    // a constant-velocity hand glide produces acceleration ~0, so decaying/halting purely on
    // "low accel" kills a live stroke. Velocity is therefore only bled out when the cursor has
    // ALSO stopped making progress (`parkTime`, accumulated on a collapsed frame step).
    const frameStepM: number = Math.sqrt(nvx * nvx + nvy * nvy) * dt;
    const parked: boolean = frameStepM < 0.000012;
    if (parked) {
      this.parkTime += dt;
    } else {
      this.parkTime = 0;
    }
    if (aMag < activeThresh) {
      this.lowAccelTime += dt;
    } else {
      this.lowAccelTime = 0;
    }
    // Bleed residual velocity only once genuinely parked (not during a live glide).
    if (this.parkTime > 0.025) {
      const decay: number = Math.exp(-dt / 0.012);
      nvx *= decay;
      nvy *= decay;
    }
    // Cut the decay tail: once velocity is small while parking, snap it to zero. This removes the
    // residual 2-3mm of creep after release without touching real braking distance.
    if (this.parkTime > 0.008 && Math.sqrt(nvx * nvx + nvy * nvy) < 0.035) {
      nvx = 0;
      nvy = 0;
    }

    let ns: number = Math.sqrt(nvx * nvx + nvy * nvy);
    if (ns > this.MAX_SPEED_MPS) {
      const sc: number = this.MAX_SPEED_MPS / ns;
      nvx *= sc;
      nvy *= sc;
      ns = this.MAX_SPEED_MPS;
    }
    this.vx = nvx;
    this.vy = nvy;
    if (ns > this.peakSpeed) {
      this.peakSpeed = ns;
    }

    // Hard stop on a genuine park, OR on a low-speed stall: a residual tilt error can keep
    // feeding ~0.1 m/s^2 and hold a small velocity alive forever (parkTime never accumulates
    // because the frame step stays above the park threshold). A real hand glide runs at
    // 0.15-0.5 m/s, so capping "low accel + low speed" at 0.3s kills the stall without
    // touching real strokes.
    const stalled: boolean = this.lowAccelTime >= 0.30 && ns < 0.08;
    if (this.parkTime >= 0.05 || ns < 0.002 || stalled) {
      const hadBrakeLock: boolean = this.clockS < this.lockUntilX || this.clockS < this.lockUntilY;
      this.haltMotion(hadBrakeLock);
      this.parkTime = 0;
      this.emitMotionTelemetry(0, 0);
      return;
    }

    const outPx: number[] = this.emitDispMeters(0.5 * (oldVx + nvx) * dt, 0.5 * (oldVy + nvy) * dt);
    this.dispatchDelta(outPx[0], outPx[1]);
  }

  private dispatchDelta(dx: number, dy: number): void {
    if ((dx !== 0 || dy !== 0) && this.onDelta) {
      this.onDelta(dx, dy);
      if (!this.running || this.calibrating || this.paused) {
        return;
      }
    }
    this.emitMotionTelemetry(dx, dy);
  }

  private emitMotionTelemetry(dx: number, dy: number): void {
    // Show the CURRENT stroke displacement (reset when a new stroke starts) instead of the
    // session-cumulative sum, which grows to tens of metres and tells the user nothing.
    const sxCm: string = (this.strokeX * 100).toFixed(1);
    const syCm: string = (-this.strokeY * 100).toFixed(1);
    const totCm: string = (this.totalDistM * 100).toFixed(1);
    const status: string = this.moving ? '位移追踪中 · 推拉即动' : '静止锚定 · 抬起可重置';
    this.emitTelemetry(
      status,
      `本笔(${sxCm},${syCm})cm · 累计${totCm}cm · ${this.currentHz}Hz`,
      true,
      dx,
      dy,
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
    if (!force && now >= this.lastTelemetryMs && now - this.lastTelemetryMs < 120) {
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
 * Mode 2: World-Frame Fusion-AHRS + 1€ Filter Air-Mouse (空中飞鼠).
 * Borrows proven patterns from xioTechnologies/Fusion & tahamajs/AirMouse:
 * 1) FusionAhrsLite (100Hz gyro + 50Hz accel with acceleration rejection) tracks true world UP
 *    without linear-flick gravity distortion -> eliminates Yaw/Pitch cross-talk during rapid flicks.
 * 2) Audited double-cross-product basis projects angular velocity onto true world Yaw & Pitch.
 * 3) OneEuroFilter1D (casiez/OneEuroFilter) cuts low-speed hand tremor while preserving zero-lag flicks.
 * 4) Smooth continuous acceleration curve + 18-sample variance ZUPT auto-zero eliminates drift & speed kinks.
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

  // Fusion-AHRS world-up unit vector (acceleration-rejected so flicks don't distort gravity)
  private ahrs: FusionAhrsLite = new FusionAhrsLite(1.0, 18.0);
  private upX: number = 0;
  private upY: number = 0;
  private upZ: number = 1;
  private hasGravity: boolean = false;
  private lastAccelTsNs: number = 0;
  private lastGyroMag: number = 0;

  // 1€ adaptive smoothing filters (low tremor when aiming, instant response when flicking)
  // minCutoff=1.15 keeps low-speed aiming rock-steady; beta=0.95 keeps fast flicks responsive.
  private euroX: OneEuroFilter1D = new OneEuroFilter1D(1.15, 0.95, 1.5);
  private euroY: OneEuroFilter1D = new OneEuroFilter1D(1.15, 0.95, 1.5);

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
    this.dpiScale = Math.max(0.4, Math.min(6.0, scale));
  }

  public setInvertAxes(inv: boolean): void {
    if (this.invertAxes !== inv) {
      this.invertAxes = inv;
      this.euroX.reset();
      this.euroY.reset();
      this.accDx = 0;
      this.accDy = 0;
    }
  }

  public setPaused(p: boolean): void {
    const wasPaused: boolean = this.paused;
    this.paused = p;
    if (p) {
      this.accDx = 0;
      this.accDy = 0;
      this.euroX.reset();
      this.euroY.reset();
    } else if (wasPaused) {
      this.winIdx = 0;
      this.winCount = 0;
      this.stillStreak = 0;
      this.accDx = 0;
      this.accDy = 0;
      this.euroX.reset();
      this.euroY.reset();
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
    this.lastGyroMag = 0;
    this.ahrs.clearPrevGyro();
    this.euroX.reset();
    this.euroY.reset();
    this.winIdx = 0;
    this.winCount = 0;
    this.lastTsNs = 0;
    this.lastAccelTsNs = 0;
    this.accDx = 0;
    this.accDy = 0;
    if (this.running) {
      this.emitTelemetry('空中飞鼠归零中...', '请保持静止 0.3 秒', false, 0, 0, true);
    }
  }

  public start(): string {
    if (this.running) {
      return '';
    }
    this.ahrs.reset();
    this.hasGravity = false;
    this.upX = 0;
    this.upY = 0;
    this.upZ = 1;
    this.recalibrate();
    this.sampleCount = 0;
    this.hzWindowStart = Date.now();
    this.currentHz = 0;

    // 1) Attach lightweight 50Hz accelerometer -> FusionAhrsLite acceleration-rejected gravity update
    this.boundAccelCb = (d: sensor.AccelerometerResponse) => {
      if (!this.running) {
        return;
      }
      if (!Number.isFinite(d.x) || !Number.isFinite(d.y) || !Number.isFinite(d.z) || !Number.isFinite(d.timestamp) || d.timestamp < 0) {
        return;
      }
      let aDt: number = 0.02;
      if (d.timestamp > 0) {
        if (this.lastAccelTsNs > 0) {
          if (d.timestamp <= this.lastAccelTsNs) {
            if (this.lastAccelTsNs - d.timestamp > 5e7) {
              this.lastAccelTsNs = d.timestamp;
            }
            return;
          }
          const dSec: number = (d.timestamp - this.lastAccelTsNs) / 1e9;
          if (dSec <= 0.001) {
            return;
          }
          aDt = dSec < 0.1 ? dSec : 0.02;
        }
        this.lastAccelTsNs = d.timestamp;
      } else if (this.lastAccelTsNs > 0) {
        return;
      }

      const mag: number = Math.sqrt(d.x * d.x + d.y * d.y + d.z * d.z);
      if (mag <= 2.0) {
        return;
      }
      if (!this.hasGravity) {
        this.ahrs.setGravity(d.x / mag, d.y / mag, d.z / mag);
        this.upX = this.ahrs.gx;
        this.upY = this.ahrs.gy;
        this.upZ = this.ahrs.gz;
        this.hasGravity = true;
      } else {
        // Acceleration rejection: ignore gravity pull whenever |a| deviates from 1g during wrist flicks
        this.ahrs.fuseAccel(
          d.x, d.y, d.z, 9.80665, this.lastGyroMag, aDt,
          true, 0.85, 0.45, 0.45
        );
        this.upX = this.ahrs.gx;
        this.upY = this.ahrs.gy;
        this.upZ = this.ahrs.gz;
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
    } catch (e) {
      this.stopAccelHelper();
      this.boundGyroCb = null;
      hilog.error(DOMAIN, TAG, 'GyroMouseTracker failed: %{public}s', JSON.stringify(e));
      return `陀螺仪启动失败: ${JSON.stringify(e)}`;
    }
    this.emitTelemetry('空中飞鼠归零中...', '请保持静止 0.3 秒', false, 0, 0, true);
    hilog.info(DOMAIN, TAG, 'GyroMouseTracker started (Fusion-AHRS + 1€ Filter Air-Mouse 100Hz)');
    return '';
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
    if (this.boundGyroCb) {
      try {
        sensor.off(sensor.SensorId.GYROSCOPE, this.boundGyroCb);
      } catch (_e) {
      }
      this.boundGyroCb = null;
    }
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
    this.biasX = 0;
    this.biasY = 0;
    this.biasZ = 0;
    this.ahrs.reset();
    this.euroX.reset();
    this.euroY.reset();
    this.hasGravity = false;
    this.upX = 0;
    this.upY = 0;
    this.upZ = 1;
    this.lastGyroMag = 0;
    this.lastAccelTsNs = 0;
    this.stillStreak = 0;
    this.winIdx = 0;
    this.winCount = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.lastTsNs = 0;
    this.sampleCount = 0;
    this.hzWindowStart = 0;
    this.currentHz = 0;
    this.lastTelemetryMs = 0;
    this.calibrating = false;
    try {
      this.emitTelemetry('已停止', '0Hz', false, 0, 0, true);
    } finally {
      this.calibrating = true;
    }
  }

  private onSample(data: sensor.GyroscopeResponse): void {
    if (!this.running) {
      return;
    }
    if (!Number.isFinite(data.x) || !Number.isFinite(data.y) || !Number.isFinite(data.z) || !Number.isFinite(data.timestamp) || data.timestamp < 0) {
      return;
    }

    let dt: number = 0.01;
    if (data.timestamp > 0) {
      if (this.lastTsNs > 0) {
        if (data.timestamp <= this.lastTsNs) {
          if (this.lastTsNs - data.timestamp > 5e7) {
            this.lastTsNs = data.timestamp;
            this.ahrs.clearPrevGyro();
            this.euroX.reset();
            this.euroY.reset();
          }
          return;
        }
        const dSec: number = (data.timestamp - this.lastTsNs) / 1e9;
        if (dSec <= 0.0005) {
          return;
        }
        dt = dSec < 0.1 ? dSec : 0.01;
      }
      this.lastTsNs = data.timestamp;
    } else if (this.lastTsNs > 0) {
      return;
    }

    const now: number = Date.now();
    this.sampleCount++;
    if (now < this.hzWindowStart) {
      this.hzWindowStart = now;
      this.sampleCount = 1;
    } else if (now - this.hzWindowStart >= 1000) {
      this.currentHz = Math.round((this.sampleCount * 1000) / Math.max(1, now - this.hzWindowStart));
      this.sampleCount = 0;
      this.hzWindowStart = now;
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
      const cMaxAbs: number = Math.max(
        Math.max(Math.abs(this.calibMinX), Math.abs(this.calibMaxX)),
        Math.max(
          Math.max(Math.abs(this.calibMinY), Math.abs(this.calibMaxY)),
          Math.max(Math.abs(this.calibMinZ), Math.abs(this.calibMaxZ))
        )
      );
      if (cSpread > 0.15 || cMaxAbs > 0.30) {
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
        this.ahrs.resetPrevGyroZero();
        this.euroX.reset();
        this.euroY.reset();
        this.emitTelemetry('空中飞鼠就绪 · 1€防抖防串轴', `${this.currentHz}Hz · 自动零漂锁`, true, 0, 0, true);
      }
      return;
    }

    if (this.paused) {
      // Keep orientation quaternion fresh during pause without pushing stale bias window samples
      const pwx: number = data.x - this.biasX;
      const pwy: number = data.y - this.biasY;
      const pwz: number = data.z - this.biasZ;
      this.lastGyroMag = Math.sqrt(pwx * pwx + pwy * pwy + pwz * pwz);
      if (this.hasGravity) {
        this.ahrs.updateGyro(pwx, pwy, pwz, dt);
        this.upX = this.ahrs.gx;
        this.upY = this.ahrs.gy;
        this.upZ = this.ahrs.gz;
      }
      this.emitTelemetry('已暂停', `空中飞鼠 · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    // Push into sliding window for variance-based stationary auto-zero
    this.winX[this.winIdx] = data.x;
    this.winY[this.winIdx] = data.y;
    this.winZ[this.winIdx] = data.z;
    this.winIdx = (this.winIdx + 1) % this.WIN_LEN;
    if (this.winCount < this.WIN_LEN) {
      this.winCount++;
    }

    const wx: number = data.x - this.biasX;
    const wy: number = data.y - this.biasY;
    const wz: number = data.z - this.biasZ;
    this.lastGyroMag = Math.sqrt(wx * wx + wy * wy + wz * wz);

    // Midpoint quaternion tracking keeps world-up locked across fast 3D wrist flicks
    if (this.hasGravity) {
      this.ahrs.updateGyro(wx, wy, wz, dt);
      this.upX = this.ahrs.gx;
      this.upY = this.ahrs.gy;
      this.upZ = this.ahrs.gz;
    }

    // Variance-based stationary auto-zero (ZUPT): snap bias to window mean when hand is steady.
    // Use std-based thresholds so natural handheld micro-tremor (~0.02-0.05 rad/s) still locks
    // cleanly and stops the cursor from creeping when the user holds the phone still in mid-air.
    if (this.winCount >= this.WIN_LEN) {
      let sX: number = 0, sY: number = 0, sZ: number = 0;
      let sqX: number = 0, sqY: number = 0, sqZ: number = 0;
      for (let i = 0; i < this.WIN_LEN; i++) {
        const vx: number = this.winX[i];
        const vy: number = this.winY[i];
        const vz: number = this.winZ[i];
        sX += vx;
        sY += vy;
        sZ += vz;
        sqX += vx * vx;
        sqY += vy * vy;
        sqZ += vz * vz;
      }
      const invN: number = 1.0 / this.WIN_LEN;
      const invB: number = 1.0 / (this.WIN_LEN - 1);
      const meanX: number = sX * invN;
      const meanY: number = sY * invN;
      const meanZ: number = sZ * invN;
      const stdX: number = Math.sqrt(Math.max(0, (sqX - sX * sX * invN) * invB));
      const stdY: number = Math.sqrt(Math.max(0, (sqY - sY * sY * invN) * invB));
      const stdZ: number = Math.sqrt(Math.max(0, (sqZ - sZ * sZ * invN) * invB));
      const maxStd: number = Math.max(stdX, Math.max(stdY, stdZ));
      const maxResidual: number = Math.max(
        Math.abs(meanX - this.biasX),
        Math.max(Math.abs(meanY - this.biasY), Math.abs(meanZ - this.biasZ))
      );
      if (maxStd < 0.035 && maxResidual < 0.12) {
        this.stillStreak++;
      } else {
        this.stillStreak = 0;
      }
      // Lock only when angular rate is BOTH steady (low std) AND close to current bias,
      // so a smooth constant-speed wrist pan can never be absorbed as gyro bias.
      const gentleHold: boolean = maxStd < 0.045 && maxResidual < 0.035;
      if ((maxStd < 0.030 && maxResidual < 0.08) || (this.stillStreak >= 28 && maxResidual < 0.12) || gentleHold) {
        // Snap bias; on gentleHold use a softer blend so real micro-aiming isn't swallowed
        if (gentleHold && maxResidual >= 0.02) {
          this.biasX = this.biasX * 0.80 + meanX * 0.20;
          this.biasY = this.biasY * 0.80 + meanY * 0.20;
          this.biasZ = this.biasZ * 0.80 + meanZ * 0.20;
        } else {
          this.biasX = meanX;
          this.biasY = meanY;
          this.biasZ = meanZ;
        }
        this.lastGyroMag = 0;
        this.ahrs.resetPrevGyroZero();
        this.euroX.reset();
        this.euroY.reset();
        this.accDx = 0;
        this.accDy = 0;
        this.emitTelemetry('空中飞鼠 · 静止归零锁', `零漂锁定 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }

    // Project angular velocity onto TRUE WORLD horizontal Yaw and vertical Pitch axes:
    // 1) World Yaw (horizontal left/right sweep) = dot(omega, up_hat)
    const omegaYaw: number = wx * this.upX + wy * this.upY + wz * this.upZ;

    // 2) World Horizontal Right axis r_hat = normalize(up x (+X x up)) = normalize(upY^2+upZ^2, -upX*upY, -upX*upZ)
    //    Single smooth analytic branch everywhere outside the exact 1e-6 pole (±1, 0, 0) with
    //    exact orthogonality and zero cancellation, eliminating diagonal |uz|==|uy| and threshold jumps.
    let rx: number = this.upY * this.upY + this.upZ * this.upZ;
    let ry: number = -this.upX * this.upY;
    let rz: number = -this.upX * this.upZ;
    const rLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
    if (rLen > 1e-6) {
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

    // Adaptive 1€ filter eliminates hand micro-tremor at low speeds with zero flick lag
    const filtDx: number = this.euroX.filter(rawDx, dt);
    const filtDy: number = this.euroY.filter(rawDy, dt);

    const speed: number = Math.sqrt(filtDx * filtDx + filtDy * filtDy);
    const deadzone: number = 0.022;
    let sendX: number = 0;
    let sendY: number = 0;

    if (speed > deadzone) {
      const effective: number = (speed - deadzone) / speed;
      // Wide-dynamic smooth curve:
      // - Low-speed precision zone (speed 0.03..0.35 rad/s): effective gain ~0.30..0.45x * sqrt(DPI)
      //   so high DPI no longer amplifies hand micro-tremor when aiming at a fixed point.
      // - High-speed flick zone (0.35..2.0 rad/s): gain ramps smoothly to 1.25x * DPI
      //   so even at DPI 0.5x-1.0x a firm wrist sweep crosses the whole screen easily.
      const dpi = this.dpiScale;
      const slowGain: number = Math.sqrt(dpi);          // 0.63x at 0.4, 2.45x at 6.0 (gentle)
      const fastGain: number = dpi * 1.15;              // strong flick scaling
      const tCurve: number = Math.min(1.0, Math.max(0.0, (speed - 0.10) / 1.50));
      const curve: number = tCurve * tCurve * (3.0 - 2.0 * tCurve); // smoothstep 0..1
      const dynGain: number = slowGain * (1.0 - curve) + fastGain * curve;
      // Nonlinear speed boost: quadratic term makes micro-movements even steadier while fast sweeps accelerate strongly
      const speedBoost: number = 0.35 + 0.65 * Math.min(1.6, speed * 1.15);
      const gain: number = 700.0 * dynGain * speedBoost * dt;

      this.accDx += filtDx * effective * gain;
      this.accDy += filtDy * effective * gain;

      sendX = Math.round(this.accDx);
      sendY = Math.round(this.accDy);
      this.accDx -= sendX;
      this.accDy -= sendY;

      if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
        this.onDelta(sendX, sendY);
        if (!this.running || this.calibrating || this.paused) {
          return;
        }
      }
    } else {
      this.accDx = 0;
      this.accDy = 0;
    }

    this.emitTelemetry(
      '空中飞鼠 · 世界轴追踪中',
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
    if (!force && now >= this.lastTelemetryMs && now - this.lastTelemetryMs < 120) {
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
