import { sensor } from '@kit.SensorServiceKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { systemDateTime } from '@kit.BasicServicesKit';

const TAG: string = 'ImuMouseTracker';
const DOMAIN: number = 0x0000;

function monotonicNowMs(): number {
  try {
    return systemDateTime.getUptime(systemDateTime.TimeType.ACTIVE, false);
  } catch (_e) {
    return Date.now();
  }
}

function shouldEmitImuTelemetry(hasListener: boolean, lastTelemetryMs: number, force: boolean): boolean {
  if (!hasListener) {
    return false;
  }
  if (force) {
    return true;
  }
  const now: number = monotonicNowMs();
  return now < lastTelemetryMs || now - lastTelemetryMs >= 120;
}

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
    const rawDt: number = (Number.isFinite(dt) && dt > 0) ? dt : 0.01;
    const safeDt: number = Math.max(0.001, Math.min(0.1, rawDt));
    if (!this.initialized) {
      this.initialized = true;
      this.prevX = x;
      this.prevDx = 0;
      return x;
    }
    const dx: number = (x - this.prevX) / safeDt;
    const ad: number = OneEuroFilter1D.alpha(this.dCutoff, safeDt);
    const edx: number = Math.max(-1e4, Math.min(1e4, ad * dx + (1.0 - ad) * this.prevDx));
    this.prevDx = edx;

    const cutoff: number = Math.min(35.0, this.minCutoff + this.beta * Math.abs(edx));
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
    recoverTimeS: number = 0.35,
    recoverMagCap: number = 0.25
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
    const recoverMagOk: boolean = magErr < Math.min(magTol, recoverMagCap);
    const dotG: number = axu * this.gx + ayu * this.gy + azu * this.gz;

    if (!magOk) {
      this.rejectTimerS = Math.max(0, this.rejectTimerS - dt * 2.0);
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
    this.rejectTimerS = Math.max(0, this.rejectTimerS - dt * 2.0);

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

  /** Smoothly pull g_hat toward resting measured acceleration without 16-deg rejection deadlock. */
  public pullGravity(ax: number, ay: number, az: number, rate: number, dt: number): void {
    const aNorm: number = Math.sqrt(ax * ax + ay * ay + az * az);
    if (aNorm < 2.0) {
      return;
    }
    const axu: number = ax / aNorm;
    const ayu: number = ay / aNorm;
    const azu: number = az / aNorm;
    const dotG: number = axu * this.gx + ayu * this.gy + azu * this.gz;
    if (dotG < 0.70 || rate * dt >= 0.80) {
      this.setGravity(axu, ayu, azu);
      return;
    }
    const ex: number = ayu * this.gz - azu * this.gy;
    const ey: number = azu * this.gx - axu * this.gz;
    const ez: number = axu * this.gy - ayu * this.gx;
    this.integrateQuaternion(rate * ex, rate * ey, rate * ez, dt);
    this.rejectTimerS = 0;
  }

  private integrateQuaternion(wx: number, wy: number, wz: number, dt: number): void {
    const wLen: number = Math.sqrt(wx * wx + wy * wy + wz * wz);
    if (!Number.isFinite(wLen) || !Number.isFinite(dt) || dt <= 0) {
      return;
    }
    const theta: number = Math.min(1.5, wLen * dt);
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
  private readonly CALIB_SAMPLES: number = 45;
  private readonly PX_PER_METER: number = 10800.0;     // ~108 px/cm @1x, 135 px/cm @dpi 1.25
  private readonly MAX_SPEED_MPS: number = 2.2;
  private readonly LPF_TAU_S: number = 0.006;          // crisp 2-pole LPF (~12ms lag, zero mushy rebound tail)
  private readonly WIN_N: number = 12;                 // 120ms variance window
  private readonly HARD_GAP_RECALIB_S: number = 1.5;

  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.2;
  private invertAxes: boolean = false;
  private clutch: boolean = false;

  // Calibration
  private calibrating: boolean = true;
  private calibTimeS: number = 0;
  private aCalibCount: number = 0;
  private sumAx: number = 0; private sumAy: number = 0; private sumAz: number = 0;
  private sumAxx: number = 0; private sumAyy: number = 0; private sumAzz: number = 0;
  private minAx: number = 999; private maxAx: number = -999;
  private minAy: number = 999; private maxAy: number = -999;
  private minAz: number = 999; private maxAz: number = -999;
  private gCalibCount: number = 0;
  private sumWx: number = 0; private sumWy: number = 0; private sumWz: number = 0;
  private minWx: number = 999; private maxWx: number = -999;
  private minWy: number = 999; private maxWy: number = -999;
  private minWz: number = 999; private maxWz: number = -999;
  private noiseStd: number = 0.04;

  // Gravity & bias (body-frame gravity up_hat maintained by acceleration-rejected AHRS)
  private gMag0: number = 9.80665;
  private accBiasX: number = 0; private accBiasY: number = 0; private accBiasZ: number = 0;
  private gyroBiasX: number = 0; private gyroBiasY: number = 0; private gyroBiasZ: number = 0;
  private ahrs: FusionAhrsLite = new FusionAhrsLite(0.65, 16.0);
  private upX: number = 0; private upY: number = 0; private upZ: number = 1;
  private prevDownX: number = 0; private prevDownY: number = -1; private prevDownZ: number = 0;
  private lastGyroMag: number = 0;
  private lastYawRate: number = 0;
  private lastTiltRate: number = 0;
  private yawCooldownS: number = 0;
  private lpWz: number = 0;

  // Filters & independent sensor timestamps
  private euroX: OneEuroFilter1D = new OneEuroFilter1D(2.6, 1.35, 1.6);
  private gyroStillStreak: number = 0;
  private gyroStillTimeS: number = 0;
  private xActive: boolean = false;
  private xWakeS: number = 0;
  private xQuietS: number = 0;
  private lastGyroTsNs: number = 0;
  private lastAccelTsNs: number = 0;
  private lastGyroMs: number = 0;
  private hzWindowStart: number = 0;
  private sampleCount: number = 0;
  private currentHz: number = 0;

  // 2-pole LPF on linear acceleration components in body frame (projected onto d_b after filtering)
  private f1x: number = 0; private f1y: number = 0; private f1z: number = 0;
  private f2x: number = 0; private f2y: number = 0; private f2z: number = 0;
  private hasFilt: boolean = false;

  // Variance windows for stillness
  private winSx: Float32Array = new Float32Array(12);
  private winSy: Float32Array = new Float32Array(12);
  private winSz: Float32Array = new Float32Array(12);
  private winSIdx: number = 0;
  private winSCount: number = 0;

  // Stroke state: impulse integration with strict post-brake parking & impulse-based restart.
  private moving: boolean = false;
  private velY: number = 0;
  private prevAY: number = 0;
  private clockS: number = 0;
  private pendAY: number = 0; private pendT: number = 0; private pendSign: number = 0;
  private pendIntV: number = 0; private pendPosM: number = 0;
  private rotTimerS: number = 0;
  private yawEnvS: number = 0; private tiltEnvS: number = 0;
  private prevYawRate: number = 0;
  private lpYawAccel: number = 0;
  private lowAccelS: number = 0;
  private strokeDurS: number = 0;
  private restHoldS: number = 0;
  private peakVelYMag: number = 0;
  private brakeDvY: number = 0;
  private hasBraked: boolean = false;
  private postBrakeGuardS: number = 0;
  private postBrakeBlockSign: number = 0;
  private postBrakeQuietS: number = 0;
  private tapGuardS: number = 0;
  private clickGuardGyroS: number = 0;
  private clickGuardAccelS: number = 0;
  private ayOffset: number = 0;
  private dcBuf: Float32Array = new Float32Array(55);
  private dcIdx: number = 0;
  private dcCount: number = 0;
  private ayHist: Float32Array = new Float32Array(30);
  private ayHistIdx: number = 0;
  private ayHistCount: number = 0;
  private lastStrokeLogMs: number = 0;

  // Gyro ZUPT ring buffer (180ms) & slow X/Y thermal drift compensator (1.5s)
  private winWx: Float32Array = new Float32Array(18);
  private winWy: Float32Array = new Float32Array(18);
  private winWz: Float32Array = new Float32Array(18);
  private winIdx: number = 0;
  private winCount: number = 0;
  private slowDriftX: number = 0;
  private slowDriftY: number = 0;
  private slowWx: Float32Array = new Float32Array(150);
  private slowWy: Float32Array = new Float32Array(150);
  private slowWIdx: number = 0;
  private slowWCount: number = 0;
  private slowDriftTicks: number = 0;
  private slowDriftDtAcc: number = 0;

  private accDx: number = 0;
  private accDy: number = 0;
  private strokeY: number = 0;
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
    const safe: number = Number.isFinite(scale) ? scale : 1.2;
    this.dpiScale = Math.max(0.4, Math.min(6.0, safe));
  }

  public setInvertAxes(inv: boolean): void {
    if (this.invertAxes !== inv) {
      this.invertAxes = inv;
      this.euroX.reset();
      this.euroX.filter(0, 0.01);
      this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
      this.accDx = 0;
      this.clickGuardGyroS = 0;
      this.clickGuardAccelS = 0;
      this.gyroStillTimeS = 0;
      this.haltMotion();
      this.postBrakeGuardS = 0;
      this.postBrakeBlockSign = 0;
      this.postBrakeQuietS = 0;
    }
  }

  public setClutch(on: boolean): void {
    if (this.clutch !== on) {
      this.clutch = on;
      this.euroX.reset();
      this.euroX.filter(0, 0.01);
      this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
      this.accDx = 0;
      this.haltMotion();
    }
  }

  private displayRotation: number = 0;
  private rmX: number = 0;
  private rmY: number = 0;
  private rmZ: number = 0;

  public setDisplayRotation(rotationDeg: number): void {
    if (!Number.isFinite(rotationDeg)) {
      return;
    }
    const norm: number = ((Math.round(rotationDeg / 90) * 90) % 360 + 360) % 360;
    if (norm !== this.displayRotation) {
      this.displayRotation = norm;
      this.recalibrate();
    }
  }

  private remapAxes(x: number, y: number, z: number): void {
    switch (this.displayRotation) {
      case 90:
        this.rmX = y; this.rmY = -x; this.rmZ = z;
        break;
      case 180:
        this.rmX = -x; this.rmY = -y; this.rmZ = z;
        break;
      case 270:
        this.rmX = -y; this.rmY = x; this.rmZ = z;
        break;
      default:
        this.rmX = x; this.rmY = y; this.rmZ = z;
        break;
    }
  }

  public setPaused(p: boolean): void {
    const wasPaused: boolean = this.paused;
    this.paused = p;
    if (p) {
      this.haltMotion();
      this.accDx = 0;
      this.clickGuardGyroS = 0;
      this.clickGuardAccelS = 0;
      this.gyroStillTimeS = 0;
      this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
      this.postBrakeGuardS = 0;
      this.postBrakeBlockSign = 0;
      this.postBrakeQuietS = 0;
    } else if (wasPaused) {
      this.hasFilt = false;
      this.winSCount = 0;
      this.winSIdx = 0;
      this.winIdx = 0;
      this.winCount = 0;
      this.slowWIdx = 0; this.slowWCount = 0;
      this.slowDriftX = 0; this.slowDriftY = 0;
      this.slowDriftTicks = 0; this.slowDriftDtAcc = 0;
      this.restHoldS = 0;
      this.ayHistIdx = 0;
      this.ayHistCount = 0;
      this.yawCooldownS = 0.25;
      this.lpWz = 0;
      this.gyroStillStreak = 0;
      this.gyroStillTimeS = 0;
      this.clickGuardGyroS = 0;
      this.clickGuardAccelS = 0;
      this.tapGuardS = 0;
      this.rotTimerS = 0;
      this.ayOffset = 0;
      this.accDx = 0;
      this.euroX.reset();
      this.euroX.filter(0, 0.01);
      this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
      this.haltMotion();
    }
  }

  public notifyClickImpulse(): void {
    this.clickGuardGyroS = 0.095;
    this.clickGuardAccelS = 0.095;
    this.accDx = 0;
    this.accDy = 0;
    this.pendT = 0;
    this.pendIntV = 0;
    this.pendPosM = 0;
    this.velY = 0;
  }

  public recalibrate(): void {
    this.calibrating = true;
    this.clickGuardGyroS = 0;
    this.clickGuardAccelS = 0;
    this.gyroStillTimeS = 0;
    this.prevDownX = 0; this.prevDownY = -1; this.prevDownZ = 0;
    this.resetCalibAccumulators();
    this.gyroBiasX = 0; this.gyroBiasY = 0; this.gyroBiasZ = 0;
    this.accBiasX = 0; this.accBiasY = 0; this.accBiasZ = 0;
    this.lastGyroTsNs = 0;
    this.lastAccelTsNs = 0;
    this.lastGyroMs = 0;
    this.lastGyroMag = 0;
    this.lastYawRate = 0;
    this.lastTiltRate = 0;
    this.euroX.reset();
    this.euroX.filter(0, 0.01);
    this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
    this.winIdx = 0; this.winCount = 0;
    this.winSIdx = 0; this.winSCount = 0;
    this.slowWIdx = 0; this.slowWCount = 0;
    this.slowDriftX = 0; this.slowDriftY = 0;
    this.slowDriftTicks = 0; this.slowDriftDtAcc = 0;
    this.clockS = 0;
    this.ayOffset = 0;
    this.ayHistIdx = 0;
    this.ayHistCount = 0;
    this.restHoldS = 0;
    this.yawCooldownS = 0.25;
    this.lpWz = 0;
    this.rotTimerS = 0;
    this.yawEnvS = 0;
    this.tiltEnvS = 0;
    this.prevYawRate = 0;
    this.lpYawAccel = 0;
    this.postBrakeGuardS = 0;
    this.postBrakeBlockSign = 0;
    this.postBrakeQuietS = 0;
    this.tapGuardS = 0;
    this.gyroStillStreak = 0;
    this.ahrs.reset();
    this.upX = 0; this.upY = 0; this.upZ = 1;
    this.hasFilt = false;
    this.haltMotion();
    this.accDx = 0;
    this.strokeY = 0;
    if (this.running) {
      this.emitTelemetry('位移飞鼠归零中...', '请保持静止 0.5 秒（拿起或平放均可）', false, 0, 0, true);
    }
  }

  public start(): string {
    if (this.running) {
      return '';
    }
    this.recalibrate();
    this.sampleCount = 0;
    this.hzWindowStart = monotonicNowMs();
    this.currentHz = 0;

    this.boundGyroCb = (data: sensor.GyroscopeResponse): void => {
      this.onGyro(data);
    };
    try {
      sensor.on(sensor.SensorId.GYROSCOPE, this.boundGyroCb, { interval: 10000000 });
    } catch (e) {
      this.boundGyroCb = null;
      this.running = false;
      hilog.error(DOMAIN, TAG, 'AccelMouseTracker gyro on failed: %{public}s', JSON.stringify(e));
      return `陀螺仪启动失败: ${JSON.stringify(e)}`;
    }

    this.boundAccelCb = (data: sensor.AccelerometerResponse): void => {
      this.onAccel(data);
    };
    try {
      sensor.on(sensor.SensorId.ACCELEROMETER, this.boundAccelCb, { interval: 10000000 });
    } catch (e) {
      this.boundAccelCb = null;
      this.stopGyroHelper();
      this.running = false;
      hilog.error(DOMAIN, TAG, 'AccelMouseTracker accel on failed: %{public}s', JSON.stringify(e));
      return `加速度传感器启动失败: ${JSON.stringify(e)}`;
    }

    this.running = true;
    this.emitTelemetry('位移飞鼠归零中...', '左右螺旋 / 上下位移', false, 0, 0, true);
    hilog.info(DOMAIN, TAG, 'AccelMouseTracker started (Decoupled ZUPT Yaw X + Long-Term Stable Y)');
    return '';
  }

  private stopGyroHelper(): void {
    if (this.boundGyroCb) {
      try { sensor.off(sensor.SensorId.GYROSCOPE, this.boundGyroCb); } catch (_e) {}
      this.boundGyroCb = null;
    }
  }

  private stopAccelHelper(): void {
    if (this.boundAccelCb) {
      try { sensor.off(sensor.SensorId.ACCELEROMETER, this.boundAccelCb); } catch (_e) {}
      this.boundAccelCb = null;
    }
  }

  public stop(): void {
    if (!this.running) {
      this.stopGyroHelper();
      this.stopAccelHelper();
      return;
    }
    this.running = false;
    this.stopGyroHelper();
    this.stopAccelHelper();
    this.euroX.reset();
    this.euroX.filter(0, 0.01);
    this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
    this.winIdx = 0; this.winCount = 0;
    this.winSIdx = 0; this.winSCount = 0;
    this.slowWIdx = 0; this.slowWCount = 0;
    this.slowDriftX = 0; this.slowDriftY = 0;
    this.slowDriftTicks = 0; this.slowDriftDtAcc = 0;
    this.clockS = 0;
    this.lastGyroTsNs = 0; this.lastAccelTsNs = 0; this.lastGyroMs = 0;
    this.lastGyroMag = 0;
    this.ayOffset = 0;
    this.restHoldS = 0;
    this.yawCooldownS = 0;
    this.lpWz = 0;
    this.rotTimerS = 0;
    this.yawEnvS = 0;
    this.tiltEnvS = 0;
    this.prevYawRate = 0;
    this.lpYawAccel = 0;
    this.postBrakeGuardS = 0;
    this.postBrakeBlockSign = 0;
    this.postBrakeQuietS = 0;
    this.clickGuardGyroS = 0;
    this.clickGuardAccelS = 0;
    this.tapGuardS = 0;
    this.gyroStillStreak = 0;
    this.gyroStillTimeS = 0;
    this.prevDownX = 0; this.prevDownY = -1; this.prevDownZ = 0;
    this.hasFilt = false;
    this.haltMotion();
    this.accDx = 0;
    this.strokeY = 0;
    this.emitTelemetry('已停止', '0Hz', false, 0, 0, true);
  }

  private haltMotion(): void {
    this.moving = false;
    this.velY = 0;
    this.prevAY = 0;
    this.accDy = 0;
    this.lowAccelS = 0;
    this.strokeDurS = 0;
    this.peakVelYMag = 0;
    this.brakeDvY = 0;
    this.hasBraked = false;
    this.pendT = 0;
    this.pendIntV = 0;
    this.pendPosM = 0;
    this.dcIdx = 0;
    this.dcCount = 0;
  }

  private resetCalibAccumulators(): void {
    this.calibTimeS = 0;
    this.aCalibCount = 0;
    this.sumAx = 0; this.sumAy = 0; this.sumAz = 0;
    this.sumAxx = 0; this.sumAyy = 0; this.sumAzz = 0;
    this.minAx = 999; this.maxAx = -999;
    this.minAy = 999; this.maxAy = -999;
    this.minAz = 999; this.maxAz = -999;
    this.gCalibCount = 0;
    this.sumWx = 0; this.sumWy = 0; this.sumWz = 0;
    this.minWx = 999; this.maxWx = -999;
    this.minWy = 999; this.maxWy = -999;
    this.minWz = 999; this.maxWz = -999;
  }

  private sumFloat32(arr: Float32Array, n: number): number {
    let s: number = 0;
    for (let i = 0; i < n; i++) s += arr[i];
    return s;
  }

  private stdFloat32(arr: Float32Array, n: number, mean: number): number {
    let sq: number = 0;
    for (let i = 0; i < n; i++) { const d: number = arr[i] - mean; sq += d * d; }
    return Math.sqrt(sq / (n > 1 ? n - 1 : 1));
  }

  private computeDownBody(): number[] {
    const ux: number = this.upX, uy: number = this.upY, uz: number = this.upZ;
    let dx: number = uy * ux, dy: number = uy * uy - 1.0, dz: number = uy * uz;
    const l: number = Math.sqrt(dx * dx + dy * dy + dz * dz);
    if (l > 0.15) {
      dx /= l; dy /= l; dz /= l;
      this.prevDownX = dx; this.prevDownY = dy; this.prevDownZ = dz;
      return [dx, dy, dz];
    }
    const dotP: number = this.prevDownX * ux + this.prevDownY * uy + this.prevDownZ * uz;
    dx = this.prevDownX - dotP * ux;
    dy = this.prevDownY - dotP * uy;
    dz = this.prevDownZ - dotP * uz;
    const pl: number = Math.sqrt(dx * dx + dy * dy + dz * dz);
    if (pl > 1e-6) {
      dx /= pl; dy /= pl; dz /= pl;
      this.prevDownX = dx; this.prevDownY = dy; this.prevDownZ = dz;
      return [dx, dy, dz];
    }
    // Orthogonal fallback from -Z axis (guaranteed non-collinear when |uy| ~ 1)
    const fdx: number = uz * ux, fdy: number = uz * uy, fdz: number = uz * uz - 1.0;
    const fl: number = Math.sqrt(fdx * fdx + fdy * fdy + fdz * fdz);
    if (fl > 1e-6) {
      this.prevDownX = fdx / fl; this.prevDownY = fdy / fl; this.prevDownZ = fdz / fl;
      return [this.prevDownX, this.prevDownY, this.prevDownZ];
    }
    this.prevDownX = 1; this.prevDownY = 0; this.prevDownZ = 0;
    return [1, 0, 0];
  }

  private onGyro(data: sensor.GyroscopeResponse): void {
    if (!this.running || !Number.isFinite(data.x) || !Number.isFinite(data.y) || !Number.isFinite(data.z) ||
      !Number.isFinite(data.timestamp) || data.timestamp < 0) {
      return;
    }
    let dt: number = 0.01;
    if (data.timestamp > 0) {
      if (this.lastGyroTsNs > 0) {
        if (data.timestamp <= this.lastGyroTsNs) {
          if (this.lastGyroTsNs - data.timestamp > 5e7) {
            this.lastGyroTsNs = data.timestamp;
            this.ahrs.clearPrevGyro();
            this.euroX.reset();
            this.euroX.filter(0, 0.01);
            this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
          }
          return;
        }
        const dSec: number = (data.timestamp - this.lastGyroTsNs) / 1e9;
        if (dSec <= 0.0005) {
          return;
        }
        if (dSec > this.HARD_GAP_RECALIB_S) {
          this.recalibrate();
          this.lastGyroTsNs = data.timestamp;
          return;
        }
        if (dSec >= 0.1) {
          this.ahrs.clearPrevGyro();
          this.euroX.reset();
          this.euroX.filter(0, 0.01);
          this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
          this.winIdx = 0; this.winCount = 0;
          this.gyroStillStreak = 0; this.gyroStillTimeS = 0;
          this.accDx = 0;
          this.lastGyroTsNs = data.timestamp;
          return;
        }
        dt = dSec;
      }
      this.lastGyroTsNs = data.timestamp;
    } else if (this.lastGyroTsNs > 0) {
      return;
    }

    const now: number = monotonicNowMs();
    this.lastGyroMs = now;
    this.sampleCount++;
    if (now < this.hzWindowStart) {
      this.hzWindowStart = now;
      this.sampleCount = 1;
    } else if (now - this.hzWindowStart >= 1000) {
      this.currentHz = Math.round((this.sampleCount * 1000) / Math.max(1, now - this.hzWindowStart));
      this.sampleCount = 0;
      this.hzWindowStart = now;
    }

    this.remapAxes(data.x, data.y, data.z);
    const rx: number = this.rmX;
    const ry: number = this.rmY;
    const rz: number = this.rmZ;

    if (this.calibrating) {
      this.gCalibCount++;
      this.sumWx += rx; this.sumWy += ry; this.sumWz += rz;
      if (rx < this.minWx) this.minWx = rx;
      if (rx > this.maxWx) this.maxWx = rx;
      if (ry < this.minWy) this.minWy = ry;
      if (ry > this.maxWy) this.maxWy = ry;
      if (rz < this.minWz) this.minWz = rz;
      if (rz > this.maxWz) this.maxWz = rz;
      if (this.gCalibCount > 200) {
        this.resetCalibAccumulators();
      }
      this.calibTimeS += dt;
      this.tryFinishCalibration();
      if (this.calibrating) {
        this.emitTelemetry('位移飞鼠归零中...', '左右螺旋 / 上下位移', false, 0, 0, false);
      }
      return;
    }

    const wx: number = rx - this.gyroBiasX;
    const wy: number = ry - this.gyroBiasY;
    const wz: number = rz - this.gyroBiasZ;

    if (this.paused) {
      const compWxP: number = wx - this.slowDriftX;
      const compWyP: number = wy - this.slowDriftY;
      this.lastGyroMag = Math.sqrt(compWxP * compWxP + compWyP * compWyP + wz * wz);
      this.ahrs.updateGyro(compWxP, compWyP, wz, dt);
      this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;
      this.emitTelemetry('已暂停', `位移飞鼠 · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    this.winWx[this.winIdx] = rx;
    this.winWy[this.winIdx] = ry;
    this.winWz[this.winIdx] = rz;
    this.winIdx = (this.winIdx + 1) % 18;
    if (this.winCount < 18) this.winCount++;

    this.slowWx[this.slowWIdx] = rx;
    this.slowWy[this.slowWIdx] = ry;
    this.slowWIdx = (this.slowWIdx + 1) % 150;
    if (this.slowWCount < 150) this.slowWCount++;

    // Protect active yaw rotations & slow-pan plateaus from ZUPT absorption
    this.lpWz += (1.0 - Math.exp(-dt / 0.06)) * (wz - this.lpWz);
    if (Math.abs(this.lpWz) > 0.090) {
      this.yawCooldownS = 0.25;
    } else if (this.yawCooldownS > 0) {
      this.yawCooldownS = Math.max(0, this.yawCooldownS - dt);
    }

    // Per-axis slow pitch/roll thermal-drift compensator for AHRS orientation stability
    // Downsampled to ~10Hz (every 10 frames) with accumulated dt to cut 100Hz hot-path scans by 90%
    if (this.slowWCount >= 150) {
      this.slowDriftDtAcc += dt;
      this.slowDriftTicks++;
      if (this.slowDriftTicks >= 10) {
        const effDt: number = this.slowDriftDtAcc;
        this.slowDriftTicks = 0;
        this.slowDriftDtAcc = 0;
        const mX: number = this.sumFloat32(this.slowWx, 150) / 150;
        const mY: number = this.sumFloat32(this.slowWy, 150) / 150;
        const stdX150: number = this.stdFloat32(this.slowWx, 150, mX);
        const stdY150: number = this.stdFloat32(this.slowWy, 150, mY);
        const alphaD: number = 1.0 - Math.exp(-effDt / 2.2);
        if (stdX150 < 0.085) {
          this.slowDriftX += alphaD * ((mX - this.gyroBiasX) - this.slowDriftX);
          this.slowDriftX = Math.max(-0.28, Math.min(0.28, this.slowDriftX));
        }
        if (stdY150 < 0.085) {
          this.slowDriftY += alphaD * ((mY - this.gyroBiasY) - this.slowDriftY);
          this.slowDriftY = Math.max(-0.28, Math.min(0.28, this.slowDriftY));
        }
      }
    }

    const compWx: number = wx - this.slowDriftX;
    const compWy: number = wy - this.slowDriftY;
    this.ahrs.updateGyro(compWx, compWy, wz, dt);
    this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;

    this.lastGyroMag = Math.sqrt(compWx * compWx + compWy * compWy + wz * wz);
    this.lastYawRate = compWx * this.upX + compWy * this.upY + wz * this.upZ;
    const tx: number = compWx - this.lastYawRate * this.upX;
    const ty: number = compWy - this.lastYawRate * this.upY;
    const tz: number = wz - this.lastYawRate * this.upZ;
    this.lastTiltRate = Math.sqrt(tx * tx + ty * ty + tz * tz);

    // ---- X = gyro world-yaw (spiral) with decoupled per-axis ZUPT ----
    if (this.winCount >= 18) {
      let sX: number = 0, sY: number = 0, sZ: number = 0;
      for (let i = 0; i < 18; i++) {
        sX += this.winWx[i];
        sY += this.winWy[i];
        sZ += this.winWz[i];
      }
      const invN: number = 1.0 / 18;
      const invB: number = 1.0 / 17;
      const meanX: number = sX * invN, meanY: number = sY * invN, meanZ: number = sZ * invN;
      let sqX: number = 0, sqY: number = 0, sqZ: number = 0;
      for (let i = 0; i < 18; i++) {
        const dxW: number = this.winWx[i] - meanX;
        const dyW: number = this.winWy[i] - meanY;
        const dzW: number = this.winWz[i] - meanZ;
        sqX += dxW * dxW;
        sqY += dyW * dyW;
        sqZ += dzW * dzW;
      }
      const stdX: number = Math.sqrt(sqX * invB);
      const stdY: number = Math.sqrt(sqY * invB);
      const stdZ: number = Math.sqrt(sqZ * invB);
      const stdXY: number = Math.max(stdX, stdY);
      const resXY: number = Math.max(Math.abs(meanX - this.gyroBiasX), Math.abs(meanY - this.gyroBiasY));
      const resZ: number = Math.abs(meanZ - this.gyroBiasZ);

      const maxStdAll: number = Math.max(stdXY, stdZ);
      const maxMeanAbs: number = Math.max(Math.abs(meanX), Math.max(Math.abs(meanY), Math.abs(meanZ)));
      if (maxStdAll < 0.048 && (Math.max(resXY, resZ) < 0.085 || maxMeanAbs < 0.05)) {
        this.gyroStillStreak++;
        this.gyroStillTimeS += dt;
      } else {
        this.gyroStillStreak = 0;
        this.gyroStillTimeS = 0;
      }
      // Anti-ratcheting absolute zero-velocity recovery after 1.5s truly still
      const absRecovery: boolean = this.gyroStillTimeS >= 1.5 && maxStdAll < 0.025 && maxMeanAbs < 0.05;
      const gentleHoldXY: boolean = stdXY < 0.048 && resXY < 0.085 && this.gyroStillTimeS >= 0.20;
      const gentleHoldZ: boolean = stdZ < 0.048 && resZ < 0.085 && this.gyroStillTimeS >= 0.20;
      const lockXY: boolean = (stdXY < 0.035 && resXY < 0.035) || gentleHoldXY || absRecovery;
      const lockZ: boolean = this.yawCooldownS === 0 && ((stdZ < 0.035 && resZ < 0.035) || gentleHoldZ || absRecovery);

      if (lockXY) {
        const dBX: number = meanX - this.gyroBiasX;
        const dBY: number = meanY - this.gyroBiasY;
        if (!absRecovery && gentleHoldXY && resXY >= 0.020) {
          this.gyroBiasX += 0.15 * dBX;
          this.gyroBiasY += 0.15 * dBY;
          if (this.slowWCount >= 150) {
            this.slowDriftX = Math.max(-0.28, Math.min(0.28, this.slowDriftX - 0.15 * dBX));
            this.slowDriftY = Math.max(-0.28, Math.min(0.28, this.slowDriftY - 0.15 * dBY));
          }
        } else {
          this.gyroBiasX = meanX;
          this.gyroBiasY = meanY;
          this.slowDriftX = 0;
          this.slowDriftY = 0;
        }
        this.gyroBiasX = Math.max(-0.50, Math.min(0.50, this.gyroBiasX));
        this.gyroBiasY = Math.max(-0.50, Math.min(0.50, this.gyroBiasY));
      }
      if (lockZ) {
        if (!absRecovery && gentleHoldZ && resZ >= 0.020) {
          this.gyroBiasZ = this.gyroBiasZ * 0.85 + meanZ * 0.15;
        } else {
          this.gyroBiasZ = meanZ;
        }
        this.gyroBiasZ = Math.max(-0.50, Math.min(0.50, this.gyroBiasZ));
      }

      if (lockXY && lockZ) {
        this.lastGyroMag = 0;
        this.ahrs.resetPrevGyroZero();
        this.euroX.reset();
        this.euroX.filter(0, 0.01);
        this.xActive = false; this.xWakeS = 0; this.xQuietS = 0;
        this.accDx = 0;
        this.emitTelemetry('位移飞鼠 · 静止归零锁', `Yaw 0.00 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }

    const omegaYaw: number = this.lastYawRate;
    let rawDx: number = -omegaYaw;
    if (this.invertAxes) rawDx = -rawDx;
    if (this.clickGuardGyroS > 0) {
      if (Math.abs(rawDx) >= 0.55) {
        this.clickGuardGyroS = 0;
      } else {
        this.clickGuardGyroS = Math.max(0, this.clickGuardGyroS - dt);
        this.accDx = 0;
        this.emitTelemetry('位移飞鼠 · 点击防抖锁定', `点击稳像 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }
    const filtDx: number = this.euroX.filter(rawDx, dt);
    const speed: number = Math.abs(filtDx);
    const wakeDeadzone: number = 0.042;
    const sustainDeadzone: number = 0.022;
    let sendX: number = 0;

    if (!this.xActive) {
      if (speed > wakeDeadzone) {
        this.xWakeS += dt;
        if (this.xWakeS >= 0.015 || speed > 0.12) {
          this.xActive = true;
          this.xWakeS = 0;
          this.xQuietS = 0;
        }
      } else {
        this.xWakeS = 0;
      }
    } else {
      if (speed <= sustainDeadzone) {
        this.xQuietS += dt;
        if (this.xQuietS >= 0.040) {
          this.xActive = false;
          this.xQuietS = 0;
          this.accDx = 0;
        }
      } else {
        this.xQuietS = 0;
      }
    }

    if (this.xActive && speed > sustainDeadzone) {
      const effective: number = (speed - sustainDeadzone) / speed;
      const dpi: number = this.dpiScale;
      const slowGain: number = Math.pow(dpi, 0.75) * 0.90;
      const fastGain: number = dpi * 1.40;
      const tCurve: number = Math.min(1.0, Math.max(0.0, (speed - 0.08) / 1.15));
      const curve: number = tCurve * tCurve * (3.0 - 2.0 * tCurve);
      const dynGain: number = slowGain * (1.0 - curve) + fastGain * curve;
      const speedBoost: number = 0.55 + 0.55 * Math.min(1.3, speed * 1.05);
      const gain: number = 820.0 * dynGain * speedBoost * dt * (this.clutch ? 0.35 : 1.0);
      const stepX: number = filtDx * effective * gain;
      if (this.accDx * stepX < 0) this.accDx = 0;
      this.accDx += stepX;
      if (!Number.isFinite(this.accDx)) this.accDx = 0;
      sendX = Math.round(this.accDx);
      this.accDx -= sendX;
      const maxXStep: number = Math.min(160, Math.round(28 * dpi));
      if (sendX > maxXStep) { this.accDx = 0; sendX = maxXStep; }
      if (sendX < -maxXStep) { this.accDx = 0; sendX = -maxXStep; }
      if (sendX !== 0 && this.onDelta) this.onDelta(sendX, 0);
      if (!this.running || this.calibrating || this.paused) return;
    } else {
      this.accDx = 0;
    }

    if (this.shouldEmitTelemetry(false)) {
      this.emitTelemetry(
        this.clutch ? '位移飞鼠 · 微动精瞄' : '位移飞鼠 · 左右螺旋 / 上下位移',
        `Yaw ${(-omegaYaw).toFixed(2)} · ${this.currentHz}Hz`,
        true,
        sendX,
        0,
        false
      );
    }
  }

  private onAccel(data: sensor.AccelerometerResponse): void {
    if (!this.running || !Number.isFinite(data.x) || !Number.isFinite(data.y) || !Number.isFinite(data.z) ||
      !Number.isFinite(data.timestamp) || data.timestamp < 0) {
      return;
    }
    let dt: number = 0.01;
    if (data.timestamp > 0) {
      if (this.lastAccelTsNs > 0) {
        if (data.timestamp <= this.lastAccelTsNs) {
          if (this.lastAccelTsNs - data.timestamp > 5e7) {
            this.lastAccelTsNs = data.timestamp;
            this.hasFilt = false;
            this.winSCount = 0;
          }
          return;
        }
        const dSec: number = (data.timestamp - this.lastAccelTsNs) / 1e9;
        if (dSec <= 0.0005) {
          return;
        }
        if (dSec > this.HARD_GAP_RECALIB_S) {
          this.recalibrate();
          this.lastAccelTsNs = data.timestamp;
          return;
        }
        if (dSec >= 0.12) {
          this.hasFilt = false;
          this.winSCount = 0;
          this.restHoldS = 0;
          this.rotTimerS = 0;
          this.haltMotion();
          this.lastAccelTsNs = data.timestamp;
          return;
        }
        dt = dSec;
      }
      this.lastAccelTsNs = data.timestamp;
    } else if (this.lastAccelTsNs > 0) {
      return;
    }

    this.remapAxes(data.x, data.y, data.z);
    const arx: number = this.rmX;
    const ary: number = this.rmY;
    const arz: number = this.rmZ;

    if (this.calibrating) {
      this.aCalibCount++;
      this.sumAx += arx; this.sumAy += ary; this.sumAz += arz;
      this.sumAxx += arx * arx; this.sumAyy += ary * ary; this.sumAzz += arz * arz;
      if (arx < this.minAx) this.minAx = arx;
      if (arx > this.maxAx) this.maxAx = arx;
      if (ary < this.minAy) this.minAy = ary;
      if (ary > this.maxAy) this.maxAy = ary;
      if (arz < this.minAz) this.minAz = arz;
      if (arz > this.maxAz) this.maxAz = arz;
      if (this.aCalibCount > 200) {
        this.resetCalibAccumulators();
      }
      this.tryFinishCalibration();
      return;
    }

    if (this.paused) {
      this.haltMotion();
      this.emitTelemetry('已暂停', `位移飞鼠 · ${this.currentHz}Hz`, false, 0, 0, false);
      return;
    }

    this.clockS += dt;
    const now: number = monotonicNowMs();
    const gyroFresh: boolean = this.boundGyroCb !== null &&
      ((this.lastGyroTsNs > 0 && Math.abs(data.timestamp - this.lastGyroTsNs) < 250000000) ||
       (now >= this.lastGyroMs && now - this.lastGyroMs < 250));

    const lx: number = arx - this.accBiasX;
    const ly: number = ary - this.accBiasY;
    const lz: number = arz - this.accBiasZ;
    const aMag: number = Math.sqrt(lx * lx + ly * ly + lz * lz);
    const gyroMag: number = gyroFresh ? this.lastGyroMag : 0.0;

    this.winSx[this.winSIdx] = lx;
    this.winSy[this.winSIdx] = ly;
    this.winSz[this.winSIdx] = lz;
    this.winSIdx = (this.winSIdx + 1) % this.WIN_N;
    if (this.winSCount < this.WIN_N) this.winSCount++;
    let aStd: number = 999;
    let wmx: number = lx, wmy: number = ly, wmz: number = lz, wMeanMag: number = aMag;
    if (this.winSCount >= this.WIN_N) {
      let sx: number = 0, sy: number = 0, sz: number = 0;
      for (let i = 0; i < this.WIN_N; i++) {
        sx += this.winSx[i];
        sy += this.winSy[i];
        sz += this.winSz[i];
      }
      const invN: number = 1.0 / this.WIN_N;
      const invB: number = 1.0 / (this.WIN_N - 1);
      wmx = sx * invN; wmy = sy * invN; wmz = sz * invN;
      let sxx: number = 0, syy: number = 0, szz: number = 0;
      for (let i = 0; i < this.WIN_N; i++) {
        const dxW: number = this.winSx[i] - wmx;
        const dyW: number = this.winSy[i] - wmy;
        const dzW: number = this.winSz[i] - wmz;
        sxx += dxW * dxW;
        syy += dyW * dyW;
        szz += dzW * dzW;
      }
      const vxVar: number = sxx * invB;
      const vyVar: number = syy * invB;
      const vzVar: number = szz * invB;
      aStd = Math.sqrt(Math.max(vxVar, Math.max(vyVar, vzVar)));
      wMeanMag = Math.sqrt(wmx * wmx + wmy * wmy + wmz * wmz);
    }

    const isGenuineRest: boolean = this.winSCount >= this.WIN_N &&
      aStd < Math.min(0.14, Math.max(0.075, this.noiseStd * 1.9)) &&
      (!gyroFresh || gyroMag < 0.12) && wMeanMag > 5.0 && wMeanMag < 15.0;
    if (isGenuineRest) {
      this.restHoldS += dt;
    } else {
      this.restHoldS = 0;
    }
    const allowGravityUpdate: boolean = !this.moving || isGenuineRest || this.lowAccelS >= 0.12;
    let flatSpan20: boolean = false;
    if (this.ayHistCount >= 20) {
      let mn20: number = 999, mx20: number = -999;
      for (let i = 10; i < 30; i++) { const v: number = this.ayHist[(this.ayHistIdx + i) % 30]; if (v < mn20) mn20 = v; if (v > mx20) mx20 = v; }
      flatSpan20 = (mx20 - mn20) < 0.13;
    }
    if (!this.moving && this.pendT === 0 && this.restHoldS >= 0.30 && (Math.abs(this.prevAY) < 0.16 || flatSpan20)) {
      if (aStd < this.noiseStd) {
        this.noiseStd += (1.0 - Math.exp(-dt / 1.5)) * (Math.max(0.03, aStd) - this.noiseStd);
      }
      if (wMeanMag > 8.5 && wMeanMag < 10.9) {
        this.gMag0 += (1.0 - Math.exp(-dt / 0.50)) * (wMeanMag - this.gMag0);
      }
      this.ahrs.pullGravity(wmx, wmy, wmz, 5.0, dt);
      this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;
    } else if (gyroFresh) {
      const near1g: boolean = Math.abs(aMag - this.gMag0) < 0.14;
      const fuseDt: number = (isGenuineRest && !this.moving && near1g) ? dt * 2.2 : dt;
      const reSnapped: boolean = this.ahrs.fuseAccel(
        lx, ly, lz, this.gMag0, gyroMag, fuseDt, allowGravityUpdate,
        isGenuineRest ? 0.55 : 0.24, 0.32, isGenuineRest ? 0.30 : 0.30, isGenuineRest ? 0.55 : 0.25
      );
      this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;
      if (reSnapped) {
        this.ayOffset = 0;
        this.hasFilt = false;
        this.haltMotion();
        this.emitMotionTelemetry(0);
        return;
      }
    } else if (allowGravityUpdate && Math.abs(aMag - this.gMag0) < 0.45) {
      const k: number = 1.0 - Math.exp(-dt / 0.10);
      this.upX += k * (lx / aMag - this.upX);
      this.upY += k * (ly / aMag - this.upY);
      this.upZ += k * (lz / aMag - this.upZ);
      const ul: number = Math.sqrt(this.upX * this.upX + this.upY * this.upY + this.upZ * this.upZ) || 1;
      this.upX /= ul; this.upY /= ul; this.upZ /= ul;
      this.ahrs.setGravity(this.upX, this.upY, this.upZ);
    }

    if (!this.hasFilt) {
      this.f1x = lx; this.f1y = ly; this.f1z = lz;
      this.f2x = lx; this.f2y = ly; this.f2z = lz;
      this.hasFilt = true;
    } else {
      const alpha: number = 1.0 - Math.exp(-dt / this.LPF_TAU_S);
      this.f1x += alpha * (lx - this.f1x);
      this.f1y += alpha * (ly - this.f1y);
      this.f1z += alpha * (lz - this.f1z);
      this.f2x += alpha * (this.f1x - this.f2x);
      this.f2y += alpha * (this.f1y - this.f2y);
      this.f2z += alpha * (this.f1z - this.f2z);
    }

    const d: number[] = this.computeDownBody();
    const rawAY: number = (this.f2x - this.gMag0 * this.upX) * d[0] +
      (this.f2y - this.gMag0 * this.upY) * d[1] +
      (this.f2z - this.gMag0 * this.upZ) * d[2];

    const preAY: number = this.invertAxes ? -(rawAY - this.ayOffset) : (rawAY - this.ayOffset);
    // Rest bias tracking only when quiet (<0.14) OR sustained flat DC over 300ms (never eats gentle push onset!)
    if (!this.moving && this.pendT === 0 && this.restHoldS >= 0.15 && (Math.abs(preAY) < 0.14 || flatSpan20)) {
      const targetOff: number = Math.max(-0.75, Math.min(0.75, rawAY));
      this.ayOffset += (1.0 - Math.exp(-dt / 0.08)) * (targetOff - this.ayOffset);
    }

    const linAY: number = rawAY - this.ayOffset;
    const ay: number = this.invertAxes ? -linAY : linAY;
    const ay120MsAgo: number = this.ayHistCount >= 12 ? this.ayHist[(this.ayHistIdx + 18) % 30] : 0;
    this.ayHist[this.ayHistIdx] = ay;
    this.ayHistIdx = (this.ayHistIdx + 1) % 30;
    if (this.ayHistCount < 30) this.ayHistCount++;

    const startThresh: number = Math.max(0.15, this.noiseStd * 2.0);
    const quietThresh: number = startThresh * 0.65;
    const aMagY: number = Math.abs(ay);
    const signA: number = ay >= 0 ? 1 : -1;

    // Click stabilization guard on Y displacement axis
    if (this.clickGuardAccelS > 0) {
      if (aMagY >= 0.90) {
        this.clickGuardAccelS = 0;
      } else {
        this.clickGuardAccelS = Math.max(0, this.clickGuardAccelS - dt);
        this.haltMotion();
        this.prevAY = ay;
        this.emitMotionTelemetry(0);
        return;
      }
    }

    // Moving DC-leak rescue: snap immediately on >=0.55 m/s^2 steady bias, or after 450ms constant-band DC tilt (0.13..0.55 m/s^2)
    if (this.moving) {
      this.dcBuf[this.dcIdx] = ay;
      this.dcIdx = (this.dcIdx + 1) % 55;
      if (this.dcCount < 55) this.dcCount++;
      let dcBandLeak: boolean = false;
      if (this.dcCount >= 55 && this.restHoldS >= 0.30 && (!gyroFresh || gyroMag < 0.12)) {
        let minDc: number = 999, maxDc: number = -999, sumDc: number = 0;
        for (let i = 0; i < 55; i++) {
          const v: number = this.dcBuf[i];
          if (v < minDc) minDc = v;
          if (v > maxDc) maxDc = v;
          sumDc += v;
        }
        const meanDc: number = sumDc / 55;
        if ((maxDc - minDc) < 0.16 && Math.abs(meanDc) >= 0.13) {
          dcBandLeak = true;
        }
      }
      if ((this.restHoldS >= 0.14 && aMagY >= 0.55) || dcBandLeak) {
        this.ahrs.setGravity(wmx, wmy, wmz);
        this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;
        const prevOff: number = this.ayOffset;
        this.ayOffset = 0;
        this.hasFilt = false;
        if (now - this.lastStrokeLogMs >= 400) {
          this.lastStrokeLogMs = now;
          hilog.info(DOMAIN, TAG, 'Y rescue: dc=%{public}s ay=%{public}s ayOff=%{public}s', String(dcBandLeak), ay.toFixed(2), prevOff.toFixed(2));
        }
        this.haltMotion();
        this.emitMotionTelemetry(0);
        return;
      }
    }

    if (this.postBrakeGuardS > 0) {
      this.postBrakeGuardS = Math.max(0, this.postBrakeGuardS - dt);
      if (aMagY < quietThresh) {
        this.postBrakeQuietS += dt;
        if (this.postBrakeQuietS >= 0.040) {
          this.postBrakeGuardS = 0;
          this.postBrakeQuietS = 0;
        }
      } else {
        this.postBrakeQuietS = 0;
      }
    } else {
      this.postBrakeQuietS = 0;
    }

    if (gyroFresh) {
      const instYawAccel: number = (this.lastYawRate - this.prevYawRate) / dt;
      this.prevYawRate = this.lastYawRate;
      this.lpYawAccel += (1.0 - Math.exp(-dt / 0.025)) * (instYawAccel - this.lpYawAccel);
      const ayR: number = Math.abs(this.lastYawRate);
      this.yawEnvS += (ayR > this.yawEnvS ? (1.0 - Math.exp(-dt / 0.015)) : (1.0 - Math.exp(-dt / 0.105))) * (ayR - this.yawEnvS);
      this.tiltEnvS += (this.lastTiltRate > this.tiltEnvS ? (1.0 - Math.exp(-dt / 0.015)) : (1.0 - Math.exp(-dt / 0.090))) * (this.lastTiltRate - this.tiltEnvS);
    } else {
      this.prevYawRate = 0;
      this.lpYawAccel = 0;
    }
    const strongSpin: boolean = gyroFresh &&
      (Math.abs(this.lastYawRate) > 1.35 || (this.yawEnvS > 0.85 && Math.abs(this.lastYawRate) > 0.90) ||
       this.lastTiltRate > 1.40 || Math.abs(aMag - this.gMag0) > 25.0);
    const tiltBlocked: boolean = this.lastTiltRate > (aMagY >= 5.0 ? 0.95 : 0.44) || this.tiltEnvS > (aMagY >= 5.0 ? 0.90 : 0.40);
    const rotLaunchBlock: boolean = gyroFresh &&
      (Math.abs(this.lastYawRate) > 0.72 || this.yawEnvS > 0.55 || tiltBlocked || Math.abs(aMag - this.gMag0) > 25.0);
    if (strongSpin) {
      this.rotTimerS = 0.08;
    } else if (!this.moving && rotLaunchBlock) {
      this.rotTimerS = 0.045;
    } else if (this.rotTimerS > 0) {
      this.rotTimerS = Math.max(0, this.rotTimerS - dt);
    }

    if (this.rotTimerS > 0 && (strongSpin || !this.moving)) {
      this.pendT = 0; this.pendIntV = 0; this.pendPosM = 0;
      this.velY *= Math.exp(-dt / 0.035);
      if (Math.abs(this.velY) < 0.01) {
        this.haltMotion();
      } else {
        this.moving = true;
      }
      this.prevAY = ay;
      this.emitMotionTelemetry(0);
      return;
    }

    if (!this.moving) {
      this.velY = 0;
      const yawGateActive: boolean = gyroFresh && (Math.abs(this.lastYawRate) > 0.35 || this.yawEnvS > 0.35);
      const effStartThresh: number = startThresh + (yawGateActive ? (0.22 * this.yawEnvS * this.yawEnvS + 0.08 * Math.min(25.0, Math.abs(this.lpYawAccel))) : 0);
      const inReboundGuard: boolean = this.postBrakeGuardS > 0 && signA === this.postBrakeBlockSign;
      const isVerticalTap: boolean = Math.abs(aMag - this.gMag0) > 0.60 && aMagY < 1.20;
      if (isVerticalTap) {
        this.tapGuardS = 0.16;
      } else if (this.tapGuardS > 0) {
        this.tapGuardS = Math.max(0, this.tapGuardS - dt);
      }
      const notRisingFromRest: boolean = Math.abs(ay120MsAgo) >= 0.14 && aMagY <= Math.abs(ay120MsAgo) + 0.06;
      const isFlatBias: boolean = (this.restHoldS >= 0.30 && flatSpan20 && Math.abs(rawAY) > 0.75) ||
        (this.tapGuardS > 0 && aMagY < 0.70) ||
        (this.winSCount >= this.WIN_N && aStd < Math.max(0.055, this.noiseStd * 1.4) &&
        (!gyroFresh || gyroMag < 0.12) && aMagY < 0.60 && notRisingFromRest);
      if (aMagY >= effStartThresh && !isFlatBias) {
        if (this.pendT > 0 && signA !== this.pendSign) {
          this.pendT = 0; this.pendIntV = 0; this.pendPosM = 0;
        }
        const p0: number = (this.pendT === 0 && this.prevAY * ay < 0) ? 0 : this.prevAY;
        const oldPV: number = this.pendIntV;
        const newPV: number = oldPV + 0.5 * (p0 + ay) * dt;
        this.pendSign = signA;
        this.pendAY = ay;
        this.pendT += dt;
        this.pendIntV = newPV;
        this.pendPosM += 0.5 * (oldPV + newPV) * dt;
      } else {
        this.pendT = 0; this.pendIntV = 0; this.pendPosM = 0;
        this.prevAY = ay;
        this.emitMotionTelemetry(0);
        return;
      }
      const confirmOk: boolean = inReboundGuard
        ? (this.pendT >= 0.055 && Math.abs(this.pendIntV) >= 0.095 && aMagY >= 1.10)
        : (this.pendT >= 0.032 && Math.abs(this.pendIntV) >= 0.014);
      if (confirmOk) {
        this.moving = true;
        this.lowAccelS = 0;
        this.strokeDurS = this.pendT;
        this.strokeY = 0;
        this.peakVelYMag = Math.abs(this.pendIntV);
        this.brakeDvY = 0;
        this.hasBraked = false;
        this.postBrakeGuardS = 0;
        this.postBrakeQuietS = 0;
        this.velY = this.pendIntV;
        this.prevAY = ay;
        const outM: number = this.pendPosM;
        this.pendT = 0; this.pendIntV = 0; this.pendPosM = 0;
        this.dispatchY(outM);
      } else {
        this.prevAY = ay;
        this.emitMotionTelemetry(0);
      }
      return;
    }

    this.strokeDurS += dt;
    const oldV: number = this.velY;
    let nV: number = oldV + 0.5 * (this.prevAY + ay) * dt;
    this.prevAY = ay;

    // Exact braking zero-crossing: emit remaining travel up to stop (triangle integral 0.5*oldV*tGood)
    if (oldV !== 0 && ay * oldV < 0 && nV * oldV <= 0) {
      const frac: number = Math.abs(oldV) / (Math.abs(oldV) + Math.abs(nV) || 1.0);
      const tGood: number = dt * frac;
      this.dispatchY(0.5 * oldV * tGood);
      this.postBrakeBlockSign = oldV > 0 ? -1 : 1;
      this.postBrakeGuardS = 0.17;
      this.postBrakeQuietS = 0;
      this.haltMotion();
      this.prevAY = ay;
      this.emitMotionTelemetry(0);
      return;
    }

    if (Math.abs(nV) > this.MAX_SPEED_MPS) {
      nV = nV > 0 ? this.MAX_SPEED_MPS : -this.MAX_SPEED_MPS;
    }
    const absV: number = Math.abs(nV);
    if (absV > this.peakVelYMag) {
      this.peakVelYMag = absV;
    }
    if (oldV !== 0 && ay * oldV < 0) {
      this.brakeDvY += Math.abs(ay) * dt;
    }
    if (this.brakeDvY >= 0.024 || (this.peakVelYMag > 0.06 && absV < this.peakVelYMag * 0.85)) {
      this.hasBraked = true;
    }

    if (aMagY < quietThresh) {
      this.lowAccelS += dt;
    } else if (aMagY >= startThresh) {
      this.lowAccelS = 0;
    } else {
      this.lowAccelS = Math.max(0, this.lowAccelS - dt * 0.5);
    }
    const quietStopLimit: number = this.hasBraked ? 0.055 : (absV < 0.080 ? 0.24 : 0.85);
    if (this.lowAccelS >= quietStopLimit || this.strokeDurS >= 2.20) {
      nV *= Math.exp(-dt / 0.012);
      if (Math.abs(nV) < 0.008 || this.lowAccelS >= quietStopLimit + 0.040) {
        if (Math.abs(nV) >= 0.025) {
          this.postBrakeBlockSign = nV > 0 ? -1 : 1;
          this.postBrakeGuardS = 0.12;
          this.postBrakeQuietS = 0;
        }
        if (Math.abs(this.strokeY) >= 0.003 && now - this.lastStrokeLogMs >= 400) {
          this.lastStrokeLogMs = now;
          hilog.info(DOMAIN, TAG, 'Y quiet-stop: cm=%{public}s dur=%{public}s braked=%{public}s', (this.strokeY * 100).toFixed(1), this.strokeDurS.toFixed(2), String(this.hasBraked));
        }
        this.haltMotion();
        this.emitMotionTelemetry(0);
        return;
      }
    }
    this.velY = nV;
    this.moving = (nV !== 0);
    if (nV === 0) {
      this.emitMotionTelemetry(0);
      return;
    }
    this.dispatchY(0.5 * (oldV + nV) * dt);
  }

  private tryFinishCalibration(): void {
    const aSpread: number = Math.max(
      this.maxAx - this.minAx,
      Math.max(this.maxAy - this.minAy, this.maxAz - this.minAz)
    );
    const wSpread: number = this.gCalibCount > 0 ? Math.max(
      this.maxWx - this.minWx,
      Math.max(this.maxWy - this.minWy, this.maxWz - this.minWz)
    ) : 999;
    const wMeanX: number = this.gCalibCount > 0 ? this.sumWx / this.gCalibCount : 0;
    const wMeanY: number = this.gCalibCount > 0 ? this.sumWy / this.gCalibCount : 0;
    const wMeanZ: number = this.gCalibCount > 0 ? this.sumWz / this.gCalibCount : 0;
    const wMeanMag: number = Math.sqrt(wMeanX * wMeanX + wMeanY * wMeanY + wMeanZ * wMeanZ);

    if (aSpread > 0.70 || (this.gCalibCount >= 10 && (wSpread > 0.18 || wMeanMag > 0.16))) {
      this.resetCalibAccumulators();
      this.emitTelemetry('检测到晃动，请保持手机静止...', '等待静止', false, 0, 0, false);
      return;
    }

    const timeOk: boolean = this.calibTimeS >= 0.42 || this.aCalibCount >= this.CALIB_SAMPLES;
    const samplesOk: boolean = this.aCalibCount >= 12 && this.gCalibCount >= 18;
    if (!timeOk || !samplesOk) {
      return;
    }

    const n: number = this.aCalibCount;
    const mx: number = this.sumAx / n, my: number = this.sumAy / n, mz: number = this.sumAz / n;
    const gm: number = Math.sqrt(mx * mx + my * my + mz * mz);
    if (gm < 5.0 || gm > 15.0) {
      this.resetCalibAccumulators();
      this.emitTelemetry('未检测到重力 · 请拿稳手机', '等待重力读数', false, 0, 0, false);
      return;
    }

    const varX: number = Math.max(0, this.sumAxx / n - mx * mx);
    const varY: number = Math.max(0, this.sumAyy / n - my * my);
    const varZ: number = Math.max(0, this.sumAzz / n - mz * mz);
    this.noiseStd = Math.max(0.03, Math.min(0.12, Math.sqrt(Math.max(varX, Math.max(varY, varZ)))));

    this.gyroBiasX = Math.max(-0.50, Math.min(0.50, this.sumWx / this.gCalibCount));
    this.gyroBiasY = Math.max(-0.50, Math.min(0.50, this.sumWy / this.gCalibCount));
    this.gyroBiasZ = Math.max(-0.50, Math.min(0.50, this.sumWz / this.gCalibCount));

    this.gMag0 = gm;
    this.ahrs.setGravity(mx / gm, my / gm, mz / gm);
    this.upX = this.ahrs.gx; this.upY = this.ahrs.gy; this.upZ = this.ahrs.gz;
    this.accBiasX = 0; this.accBiasY = 0; this.accBiasZ = 0;

    this.ahrs.resetPrevGyroZero();
    this.calibrating = false;
    this.hasFilt = false;
    this.haltMotion();
    this.winIdx = 0; this.winCount = 0;
    this.winSIdx = 0; this.winSCount = 0;
    this.slowWIdx = 0; this.slowWCount = 0;
    this.slowDriftX = 0; this.slowDriftY = 0;
    this.yawCooldownS = 0.25;
    this.lpWz = 0;
    hilog.info(DOMAIN, TAG, 'Accel calibrated: g=%{public}s noise=%{public}s wBias=(%{public}s,%{public}s,%{public}s)',
      gm.toFixed(3), this.noiseStd.toFixed(3),
      this.gyroBiasX.toFixed(3), this.gyroBiasY.toFixed(3), this.gyroBiasZ.toFixed(3));
    this.emitTelemetry('位移飞鼠就绪 · 左右螺旋 / 上下位移', `${this.currentHz}Hz · 静止归零`, true, 0, 0, true);
  }

  private dispatchY(dyM: number): void {
    if (!Number.isFinite(dyM)) return;
    this.strokeY += dyM;
    const gain: number = this.PX_PER_METER * this.dpiScale * (this.clutch ? 0.35 : 1.0);
    const stepY: number = dyM * gain;
    if (this.accDy * stepY < 0) this.accDy = 0;
    this.accDy += stepY;
    if (!Number.isFinite(this.accDy)) this.accDy = 0;
    let sy: number = Math.round(this.accDy);
    this.accDy -= sy;
    const maxStep: number = Math.min(160, Math.round(180 * this.dpiScale));
    if (sy > maxStep) { this.accDy = 0; sy = maxStep; }
    if (sy < -maxStep) { this.accDy = 0; sy = -maxStep; }
    if (sy !== 0 && this.onDelta) {
      this.onDelta(0, sy);
    }
    if (!this.running || this.calibrating || this.paused) return;
    this.emitMotionTelemetry(sy);
  }

  private emitMotionTelemetry(dy: number): void {
    if (!this.shouldEmitTelemetry(false)) {
      return;
    }
    const syCm: string = (this.strokeY * 100).toFixed(1);
    const status: string = this.moving ? '上下位移追踪中 · 左右螺旋' : '位移飞鼠 · 左右螺旋 / 上下位移';
    this.emitTelemetry(
      status,
      `Y ${dy >= 0 ? '+' : ''}${dy} · 本笔 ${syCm}cm · ${this.currentHz}Hz`,
      true,
      0,
      dy,
      false
    );
  }

  private shouldEmitTelemetry(force: boolean): boolean {
    return shouldEmitImuTelemetry(this.onTelemetry !== null, this.lastTelemetryMs, force);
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
    const now: number = monotonicNowMs();
    if (!force && now >= this.lastTelemetryMs && now - this.lastTelemetryMs < 120) {
      return;
    }
    this.lastTelemetryMs = now;
    const isCalib: boolean = this.running && this.calibrating;
    this.onTelemetry({
      running: this.running,
      calibrating: isCalib,
      calibProgress: isCalib ? Math.min(100, Math.round((this.calibTimeS * 100) / 0.45)) : (this.running ? 100 : 0),
      hz: this.currentHz,
      statusText: statusText,
      metricText: metricText,
      trackingOk: trackingOk,
      lastDx: dx,
      lastDy: dy
    });
  }
}
export class GyroMouseTracker {
  private readonly CALIB_SAMPLES: number = 25;
  private readonly WIN_LEN: number = 18; // ~180ms sliding window for stationary auto-zero
  private readonly HARD_GAP_RECALIB_S: number = 1.5;

  private running: boolean = false;
  private paused: boolean = false;
  private dpiScale: number = 1.2;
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
  private stillTimeS: number = 0;

  // Fusion-AHRS world-up unit vector (acceleration-rejected so flicks don't distort gravity)
  private ahrs: FusionAhrsLite = new FusionAhrsLite(1.0, 18.0);
  private upX: number = 0;
  private upY: number = 0;
  private upZ: number = 1;
  private prevRx: number = 1;
  private prevRy: number = 0;
  private prevRz: number = 0;
  private gRefMag: number = 9.80665;
  private hasGravity: boolean = false;
  private lastAccelStill: boolean = true;
  private lastAccelTsNs: number = 0;
  private lastGyroMag: number = 0;
  private gMoving: boolean = false;
  private gQuietTimerS: number = 0;
  private clickGuardS: number = 0;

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
  private lastGyroMs: number = 0;
  private sampleCount: number = 0;
  private hzWindowStart: number = 0;
  private currentHz: number = 0;
  private lastTelemetryMs: number = 0;

  private onDelta: ((dx: number, dy: number) => void) | null = null;
  private onTelemetry: ((t: ImuMouseTelemetry) => void) | null = null;
  private boundGyroCb: ((data: sensor.GyroscopeResponse) => void) | null = null;
  private boundAccelCb: ((data: sensor.AccelerometerResponse) => void) | null = null;
  private displayRotation: number = 0;
  private rmX: number = 0;
  private rmY: number = 0;
  private rmZ: number = 0;
  private gyroSampleBuf: sensor.GyroscopeResponse = { x: 0, y: 0, z: 0, timestamp: 0 } as sensor.GyroscopeResponse;

  public setDisplayRotation(rotationDeg: number): void {
    if (!Number.isFinite(rotationDeg)) {
      return;
    }
    const norm: number = ((Math.round(rotationDeg / 90) * 90) % 360 + 360) % 360;
    if (norm !== this.displayRotation) {
      this.displayRotation = norm;
      this.recalibrate();
    }
  }

  private remapAxes(x: number, y: number, z: number): void {
    switch (this.displayRotation) {
      case 90:
        this.rmX = y; this.rmY = -x; this.rmZ = z;
        break;
      case 180:
        this.rmX = -x; this.rmY = -y; this.rmZ = z;
        break;
      case 270:
        this.rmX = -y; this.rmY = x; this.rmZ = z;
        break;
      default:
        this.rmX = x; this.rmY = y; this.rmZ = z;
        break;
    }
  }

  public setCallbacks(
    onDelta: (dx: number, dy: number) => void,
    onTelemetry: (t: ImuMouseTelemetry) => void
  ): void {
    this.onDelta = onDelta;
    this.onTelemetry = onTelemetry;
  }

  public setDpiScale(scale: number): void {
    const safe: number = Number.isFinite(scale) ? scale : 1.2;
    this.dpiScale = Math.max(0.4, Math.min(6.0, safe));
  }

  public setInvertAxes(inv: boolean): void {
    if (this.invertAxes !== inv) {
      this.invertAxes = inv;
      this.euroX.reset();
      this.euroY.reset();
      this.euroX.filter(0, 0.01);
      this.euroY.filter(0, 0.01);
      this.gMoving = false;
      this.gQuietTimerS = 0;
      this.clickGuardS = 0;
      this.stillTimeS = 0;
      this.accDx = 0;
      this.accDy = 0;
    }
  }

  public setPaused(p: boolean): void {
    const wasPaused: boolean = this.paused;
    this.paused = p;
    if (p) {
      this.gMoving = false;
      this.gQuietTimerS = 0;
      this.clickGuardS = 0;
      this.stillTimeS = 0;
      this.accDx = 0;
      this.accDy = 0;
      this.euroX.reset();
      this.euroY.reset();
      this.euroX.filter(0, 0.01);
      this.euroY.filter(0, 0.01);
    } else if (wasPaused) {
      this.winIdx = 0;
      this.winCount = 0;
      this.stillStreak = 0;
      this.stillTimeS = 0;
      this.clickGuardS = 0;
      this.gMoving = false;
      this.gQuietTimerS = 0;
      this.accDx = 0;
      this.accDy = 0;
      this.euroX.reset();
      this.euroY.reset();
      this.euroX.filter(0, 0.01);
      this.euroY.filter(0, 0.01);
    }
  }

  public notifyClickImpulse(): void {
    this.clickGuardS = 0.095;
    this.accDx = 0;
    this.accDy = 0;
  }

  public recalibrate(): void {
    this.calibrating = true;
    this.calibCount = 0;
    this.clickGuardS = 0;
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
    this.stillTimeS = 0;
    this.lastAccelStill = true;
    this.lastGyroMag = 0;
    this.gRefMag = 9.80665;
    this.prevRx = 1;
    this.prevRy = 0;
    this.prevRz = 0;
    this.gMoving = false;
    this.gQuietTimerS = 0;
    this.upX = 0;
    this.upY = 0;
    this.upZ = 1;
    this.hasGravity = false;
    this.ahrs.reset();
    this.euroX.reset();
    this.euroY.reset();
    this.euroX.filter(0, 0.01);
    this.euroY.filter(0, 0.01);
    this.winIdx = 0;
    this.winCount = 0;
    this.lastTsNs = 0;
    this.lastGyroMs = 0;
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
    this.hzWindowStart = monotonicNowMs();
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
          if (dSec > this.HARD_GAP_RECALIB_S) {
            this.recalibrate();
            this.ahrs.reset();
            this.hasGravity = false;
            this.lastAccelTsNs = d.timestamp;
            return;
          }
          if (dSec >= 0.1) {
            this.lastAccelTsNs = d.timestamp;
            return;
          }
          aDt = dSec;
        }
        this.lastAccelTsNs = d.timestamp;
      } else if (this.lastAccelTsNs > 0) {
        return;
      }

      this.remapAxes(d.x, d.y, d.z);
      const ax: number = this.rmX;
      const ay: number = this.rmY;
      const az: number = this.rmZ;
      const mag: number = Math.sqrt(ax * ax + ay * ay + az * az);
      if (mag <= 2.0) {
        return;
      }
      if (!this.hasGravity) {
        if (mag > 8.2 && mag < 11.4) {
          this.gRefMag = mag;
          this.ahrs.setGravity(ax / mag, ay / mag, az / mag);
          this.upX = this.ahrs.gx;
          this.upY = this.ahrs.gy;
          this.upZ = this.ahrs.gz;
          this.hasGravity = true;
          this.lastAccelStill = true;
        }
      } else {
        const nowMs: number = monotonicNowMs();
        const gyroFresh: boolean = (this.lastTsNs > 0 && Math.abs(d.timestamp - this.lastTsNs) < 250000000) ||
          (this.lastGyroMs > 0 && nowMs >= this.lastGyroMs && (nowMs - this.lastGyroMs) < 250);
        const gMagCheck: number = gyroFresh ? this.lastGyroMag : 9.9;
        this.lastAccelStill = Math.abs(mag - this.gRefMag) < 0.35;
        if (gyroFresh && gMagCheck < 0.08 && Math.abs(mag - this.gRefMag) < 0.45 && mag > 8.2 && mag < 11.4) {
          this.gRefMag += (1.0 - Math.exp(-aDt / 2.0)) * (mag - this.gRefMag);
        }
        // Acceleration rejection: ignore gravity pull whenever |a| deviates from 1g during wrist flicks
        this.ahrs.fuseAccel(
          ax, ay, az, this.gRefMag, gMagCheck, aDt,
          true, 0.85, 0.45, 0.45, 0.25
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
      hilog.warn(DOMAIN, TAG, 'GyroMouseTracker accel unavailable, falling back to gyro-only: %{public}s', JSON.stringify(_e));
    }

    // 2) Attach 100Hz gyroscope (with split-screen/display rotation axis remapping)
    this.boundGyroCb = (data: sensor.GyroscopeResponse) => {
      this.remapAxes(data.x, data.y, data.z);
      this.gyroSampleBuf.x = this.rmX;
      this.gyroSampleBuf.y = this.rmY;
      this.gyroSampleBuf.z = this.rmZ;
      this.gyroSampleBuf.timestamp = data.timestamp;
      this.onSample(this.gyroSampleBuf);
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
      this.stopAccelHelper();
      this.stopGyroHelper();
      return;
    }
    this.running = false;
    this.stopAccelHelper();
    this.stopGyroHelper();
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
    this.stillTimeS = 0;
    this.lastAccelStill = true;
    this.clickGuardS = 0;
    this.gMoving = false;
    this.gQuietTimerS = 0;
    this.winIdx = 0;
    this.winCount = 0;
    this.accDx = 0;
    this.accDy = 0;
    this.lastTsNs = 0;
    this.lastGyroMs = 0;
    this.sampleCount = 0;
    this.hzWindowStart = 0;
    this.currentHz = 0;
    this.lastTelemetryMs = 0;
    this.emitTelemetry('已停止', '0Hz', false, 0, 0, true);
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
            this.euroX.filter(0, 0.01);
            this.euroY.filter(0, 0.01);
            this.gMoving = false;
            this.gQuietTimerS = 0;
          }
          return;
        }
        const dSec: number = (data.timestamp - this.lastTsNs) / 1e9;
        if (dSec <= 0.0005) {
          return;
        }
        if (dSec > this.HARD_GAP_RECALIB_S) {
          this.recalibrate();
          this.ahrs.reset();
          this.hasGravity = false;
          this.lastTsNs = data.timestamp;
          return;
        }
        if (dSec >= 0.1) {
          this.ahrs.clearPrevGyro();
          this.euroX.reset();
          this.euroY.reset();
          this.euroX.filter(0, 0.01);
          this.euroY.filter(0, 0.01);
          this.winIdx = 0;
          this.winCount = 0;
          this.stillStreak = 0;
          this.stillTimeS = 0;
          this.gMoving = false;
          this.gQuietTimerS = 0;
          this.accDx = 0;
          this.accDy = 0;
          this.lastTsNs = data.timestamp;
          return;
        }
        dt = dSec;
      }
      this.lastTsNs = data.timestamp;
    } else if (this.lastTsNs > 0) {
      return;
    }

    const now: number = monotonicNowMs();
    this.lastGyroMs = now;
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
        this.gMoving = false;
        this.gQuietTimerS = 0;
        this.ahrs.resetPrevGyroZero();
        this.euroX.reset();
        this.euroY.reset();
        this.euroX.filter(0, 0.01);
        this.euroY.filter(0, 0.01);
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
      for (let i = 0; i < this.WIN_LEN; i++) {
        sX += this.winX[i];
        sY += this.winY[i];
        sZ += this.winZ[i];
      }
      const invN: number = 1.0 / this.WIN_LEN;
      const invB: number = 1.0 / (this.WIN_LEN - 1);
      const meanX: number = sX * invN;
      const meanY: number = sY * invN;
      const meanZ: number = sZ * invN;
      let sqX: number = 0, sqY: number = 0, sqZ: number = 0;
      for (let i = 0; i < this.WIN_LEN; i++) {
        const dxW: number = this.winX[i] - meanX;
        const dyW: number = this.winY[i] - meanY;
        const dzW: number = this.winZ[i] - meanZ;
        sqX += dxW * dxW;
        sqY += dyW * dyW;
        sqZ += dzW * dzW;
      }
      const stdX: number = Math.sqrt(sqX * invB);
      const stdY: number = Math.sqrt(sqY * invB);
      const stdZ: number = Math.sqrt(sqZ * invB);
      const maxStd: number = Math.max(stdX, Math.max(stdY, stdZ));
      const maxResidual: number = Math.max(
        Math.abs(meanX - this.biasX),
        Math.max(Math.abs(meanY - this.biasY), Math.abs(meanZ - this.biasZ))
      );
      const maxMeanAbs: number = Math.max(Math.abs(meanX), Math.max(Math.abs(meanY), Math.abs(meanZ)));
      const accelStillOk: boolean = !this.hasGravity || this.lastAccelStill;
      if (maxStd < 0.045 && (maxResidual < 0.12 || maxMeanAbs < 0.05)) {
        this.stillStreak++;
        this.stillTimeS += dt;
      } else {
        this.stillStreak = 0;
        this.stillTimeS = 0;
      }
      // Anti-ratcheting: tight immediate snap (<0.030) + time-based sustained lock + absolute zero-velocity recovery
      const absRecovery: boolean = this.stillTimeS >= 1.5 && maxStd < 0.025 && maxMeanAbs < 0.05 && accelStillOk;
      const tightSnap: boolean = maxStd < 0.030 && maxResidual < 0.030 && accelStillOk;
      const slowEmaLock: boolean = this.stillTimeS >= 0.30 && maxStd < 0.035 && maxResidual < 0.08 && accelStillOk;
      const gentleHold: boolean = maxStd < 0.045 && maxResidual < 0.035 && this.stillTimeS >= 0.25 && accelStillOk;
      if (absRecovery || tightSnap || slowEmaLock || gentleHold) {
        if (!absRecovery && !tightSnap && (slowEmaLock || (gentleHold && maxResidual >= 0.02))) {
          this.biasX = this.biasX * 0.80 + meanX * 0.20;
          this.biasY = this.biasY * 0.80 + meanY * 0.20;
          this.biasZ = this.biasZ * 0.80 + meanZ * 0.20;
        } else {
          this.biasX = meanX;
          this.biasY = meanY;
          this.biasZ = meanZ;
        }
        this.biasX = Math.max(-0.50, Math.min(0.50, this.biasX));
        this.biasY = Math.max(-0.50, Math.min(0.50, this.biasY));
        this.biasZ = Math.max(-0.50, Math.min(0.50, this.biasZ));
        this.lastGyroMag = 0;
        this.gMoving = false;
        this.gQuietTimerS = 0;
        this.ahrs.resetPrevGyroZero();
        this.euroX.reset();
        this.euroY.reset();
        this.euroX.filter(0, 0.01);
        this.euroY.filter(0, 0.01);
        this.accDx = 0;
        this.accDy = 0;
        this.emitTelemetry('空中飞鼠 · 静止归零锁', `零漂锁定 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }

    // Project angular velocity onto TRUE WORLD horizontal Yaw and vertical Pitch axes:
    // 1) World Yaw (horizontal left/right sweep) = dot(omega, up_hat)
    const omegaYaw: number = wx * this.upX + wy * this.upY + wz * this.upZ;

    // 2) World Horizontal Right axis r_hat with continuous Gram-Schmidt pole tracking near |upX|->1
    let rx: number = this.upY * this.upY + this.upZ * this.upZ;
    let ry: number = -this.upX * this.upY;
    let rz: number = -this.upX * this.upZ;
    const rLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
    if (rLen > 0.15) {
      rx /= rLen;
      ry /= rLen;
      rz /= rLen;
      this.prevRx = rx;
      this.prevRy = ry;
      this.prevRz = rz;
    } else {
      const dotP: number = this.prevRx * this.upX + this.prevRy * this.upY + this.prevRz * this.upZ;
      rx = this.prevRx - dotP * this.upX;
      ry = this.prevRy - dotP * this.upY;
      rz = this.prevRz - dotP * this.upZ;
      const pLen: number = Math.sqrt(rx * rx + ry * ry + rz * rz);
      if (pLen > 1e-6) {
        rx /= pLen;
        ry /= pLen;
        rz /= pLen;
        this.prevRx = rx;
        this.prevRy = ry;
        this.prevRz = rz;
      } else {
        rx = 0;
        ry = 0;
        rz = this.upX >= 0 ? -1 : 1;
        this.prevRx = rx;
        this.prevRy = ry;
        this.prevRz = rz;
      }
    }
    const omegaPitch: number = wx * rx + wy * ry + wz * rz;

    let rawDx: number = -omegaYaw;
    let rawDy: number = -omegaPitch * 1.45;
    if (this.invertAxes) {
      rawDx = -rawDx;
      rawDy = -rawDy;
    }

    // Adaptive 1€ filter eliminates hand micro-tremor at low speeds with zero flick lag
    if (this.clickGuardS > 0) {
      const rawSpeed: number = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
      if (rawSpeed >= 0.55) {
        this.clickGuardS = 0;
      } else {
        this.clickGuardS = Math.max(0, this.clickGuardS - dt);
        this.accDx = 0;
        this.accDy = 0;
        this.emitTelemetry('空中飞鼠 · 点击防抖锁定', `点击稳像 · ${this.currentHz}Hz`, true, 0, 0, false);
        return;
      }
    }
    const filtDx: number = this.euroX.filter(rawDx, dt);
    const filtDy: number = this.euroY.filter(rawDy, dt);

    const speed: number = Math.sqrt(filtDx * filtDx + filtDy * filtDy);
    const wakeDeadzone: number = 0.032;
    const sustainDeadzone: number = 0.018;
    if (!this.gMoving) {
      if (speed > wakeDeadzone) {
        this.gMoving = true;
        this.gQuietTimerS = 0;
      }
    } else {
      if (speed <= sustainDeadzone) {
        this.gQuietTimerS += dt;
        if (this.gQuietTimerS >= 0.045) {
          this.gMoving = false;
          this.gQuietTimerS = 0;
          this.accDx = 0;
          this.accDy = 0;
        }
      } else {
        this.gQuietTimerS = 0;
      }
    }
    let sendX: number = 0;
    let sendY: number = 0;

    if (this.gMoving && speed > sustainDeadzone) {
      const effective: number = (speed - sustainDeadzone) / speed;
      // Wide-dynamic smooth curve:
      // - Low-speed precision zone (speed 0.03..0.35 rad/s): effective gain ~0.30..0.45x * sqrt(DPI)
      //   so high DPI no longer amplifies hand micro-tremor when aiming at a fixed point.
      // - High-speed flick zone (0.35..2.0 rad/s): gain ramps smoothly to 1.25x * DPI
      //   so even at DPI 0.5x-1.0x a firm wrist sweep crosses the whole screen easily.
      const dpi = this.dpiScale;
      const slowGain: number = Math.sqrt(dpi);          // 0.63x at 0.4, 2.45x at 6.0 (gentle)
      const fastGain: number = Math.max(slowGain * 1.25, dpi * 1.15); // monotonic flick scaling even at low DPI
      const tCurve: number = Math.min(1.0, Math.max(0.0, (speed - 0.10) / 1.50));
      const curve: number = tCurve * tCurve * (3.0 - 2.0 * tCurve); // smoothstep 0..1
      const dynGain: number = slowGain * (1.0 - curve) + fastGain * curve;
      // Nonlinear speed boost: quadratic term makes micro-movements even steadier while fast sweeps accelerate strongly
      const speedBoost: number = 0.35 + 0.65 * Math.min(1.6, speed * 1.15);
      const gain: number = 700.0 * dynGain * speedBoost * dt;

      const stepX: number = filtDx * effective * gain;
      const stepY: number = filtDy * effective * gain;
      if (this.accDx * stepX < 0) this.accDx = 0;
      if (this.accDy * stepY < 0) this.accDy = 0;
      this.accDx += stepX;
      this.accDy += stepY;
      if (!Number.isFinite(this.accDx)) this.accDx = 0;
      if (!Number.isFinite(this.accDy)) this.accDy = 0;

      const rawRoundX: number = Math.round(this.accDx);
      const rawRoundY: number = Math.round(this.accDy);
      sendX = Math.max(-160, Math.min(160, Math.round(this.accDx)));
      sendY = Math.max(-160, Math.min(160, Math.round(this.accDy)));
      if (Math.abs(rawRoundX) > 160) { this.accDx = 0; } else { this.accDx -= sendX; }
      if (Math.abs(rawRoundY) > 160) { this.accDy = 0; } else { this.accDy -= sendY; }

      if ((sendX !== 0 || sendY !== 0) && this.onDelta) {
        this.onDelta(sendX, sendY);
        if (!this.running || this.calibrating || this.paused) {
          return;
        }
      }
    } else if (!this.gMoving) {
      this.accDx = 0;
      this.accDy = 0;
    }

    if (this.shouldEmitTelemetry(false)) {
      this.emitTelemetry(
        '空中飞鼠 · 世界轴追踪中',
        `Yaw ${(-omegaYaw).toFixed(2)} · Pitch ${(-omegaPitch).toFixed(2)} · ${this.currentHz}Hz`,
        true,
        sendX,
        sendY,
        false
      );
    }
  }

  private shouldEmitTelemetry(force: boolean): boolean {
    return shouldEmitImuTelemetry(this.onTelemetry !== null, this.lastTelemetryMs, force);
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
    const now: number = monotonicNowMs();
    if (!force && now >= this.lastTelemetryMs && now - this.lastTelemetryMs < 120) {
      return;
    }
    this.lastTelemetryMs = now;
    const isCalib: boolean = this.running && this.calibrating;
    this.onTelemetry({
      running: this.running,
      calibrating: isCalib,
      calibProgress: isCalib ? Math.min(100, Math.round((this.calibCount * 100) / this.CALIB_SAMPLES)) : (this.running ? 100 : 0),
      hz: this.currentHz,
      statusText: statusText,
      metricText: metricText,
      trackingOk: trackingOk,
      lastDx: dx,
      lastDy: dy
    });
  }
}
