package com.pivotlink.tablet;

import android.content.Context;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Surface;

import org.json.JSONObject;

/**
 * Android native IMU Fly-Mouse tracker:
 * - GyroMouseTracker (空中飞鼠): Ported from HarmonyOS ImuMouseTracker.ets — FusionAhrsLite 6-axis
 *   acceleration-rejected world-up projection + 1€ adaptive smoothing filter + 18-sample
 *   variance-based stationary ZUPT auto-zero + wide-dynamic smoothstep DPI curve (0.4x ~ 6.0x).
 * - AccelMouseTracker (位移飞鼠): Android-specific fixed-frame continuous tangent-basis +
 *   midpoint gyro orientation tracking + rest anchoring + trapezoidal push/brake velocity
 *   integration with fast rest decay + lift-to-reset freeze (diverges from HarmonyOS's
 *   Gyro-X + Accel-Y hybrid mode).
 *
 * Output deltas reuse the existing WebSocket/HTTP mouse move protocol ({type: 'move', dx, dy}).
 */
public class ImuMouseTracker implements SensorEventListener {

    public interface Listener {
        void onDelta(int dx, int dy);
        void onTelemetry(String json);
    }

    /** 1€ Filter (Casiez et al., CHI 2012) */
    private static final class OneEuroFilter1D {
        private final double minCutoff;
        private final double beta;
        private final double dCutoff;
        private boolean initialized = false;
        private double prevX = 0.0;
        private double prevDx = 0.0;

        OneEuroFilter1D(double minCutoff, double beta, double dCutoff) {
            this.minCutoff = minCutoff;
            this.beta = beta;
            this.dCutoff = dCutoff;
        }

        void reset() {
            initialized = false;
            prevX = 0.0;
            prevDx = 0.0;
        }

        double filter(double x, double dt) {
            if (!Double.isFinite(x)) {
                return prevX;
            }
            double safeDt = (!Double.isFinite(dt) || dt <= 0.0) ? 0.01 : Math.max(0.001, Math.min(0.1, dt));
            if (!initialized) {
                initialized = true;
                prevX = x;
                prevDx = 0.0;
                return x;
            }
            double dx = (x - prevX) / safeDt;
            double ad = alpha(dCutoff, safeDt);
            double edx = Math.max(-1e4, Math.min(1e4, ad * dx + (1.0 - ad) * prevDx));
            prevDx = edx;

            double cutoff = Math.min(35.0, minCutoff + beta * Math.abs(edx));
            double a = alpha(cutoff, safeDt);
            double xf = a * x + (1.0 - a) * prevX;
            prevX = xf;
            return xf;
        }

        private static double alpha(double cutoffHz, double dt) {
            double r = 2.0 * Math.PI * Math.max(0.05, cutoffHz) * dt;
            return r / (r + 1.0);
        }
    }

    /** Lightweight 6-axis Quaternion AHRS inspired by xioTechnologies/Fusion */
    private static final class FusionAhrsLite {
        double qw = 1.0, qx = 0.0, qy = 0.0, qz = 0.0;
        double gx = 0.0, gy = 0.0, gz = 1.0;

        private double prevWx = 0.0, prevWy = 0.0, prevWz = 0.0;
        private boolean hasPrevGyro = false;
        private final double kp;
        private final double maxRejectCos;
        private double rejectTimerS = 0.0;

        FusionAhrsLite(double gain, double maxRejectDeg) {
            this.kp = gain;
            this.maxRejectCos = Math.cos(Math.toRadians(maxRejectDeg));
        }

        void reset() {
            qw = 1.0; qx = 0.0; qy = 0.0; qz = 0.0;
            gx = 0.0; gy = 0.0; gz = 1.0;
            prevWx = 0.0; prevWy = 0.0; prevWz = 0.0;
            hasPrevGyro = false;
            rejectTimerS = 0.0;
        }

        void resetPrevGyroZero() {
            prevWx = 0.0; prevWy = 0.0; prevWz = 0.0;
            hasPrevGyro = true;
        }

        void clearPrevGyro() {
            prevWx = 0.0; prevWy = 0.0; prevWz = 0.0;
            hasPrevGyro = false;
        }

        void setGravity(double ux, double uy, double uz) {
            double len = Math.sqrt(ux * ux + uy * uy + uz * uz);
            if (len < 1e-6) return;
            double nx = ux / len;
            double ny = uy / len;
            double nz = uz / len;
            double dot = nz;
            if (dot > -0.999999) {
                double s = Math.sqrt((1.0 + dot) * 2.0);
                qw = 0.5 * s;
                qx = ny / s;
                qy = -nx / s;
                qz = 0.0;
            } else {
                qw = 0.0; qx = 1.0; qy = 0.0; qz = 0.0;
            }
            normalizeAndProject();
            rejectTimerS = 0.0;
        }

        void updateGyro(double wx, double wy, double wz, double dt) {
            double mx = hasPrevGyro ? 0.5 * (prevWx + wx) : wx;
            double my = hasPrevGyro ? 0.5 * (prevWy + wy) : wy;
            double mz = hasPrevGyro ? 0.5 * (prevWz + wz) : wz;
            prevWx = wx; prevWy = wy; prevWz = wz;
            hasPrevGyro = true;
            integrateQuaternion(mx, my, mz, dt);
        }

        boolean fuseAccel(
                double ax, double ay, double az,
                double gMag0, double gyroMag, double dt,
                boolean allowCorrection,
                double magTol, double recoverGyroLimit, double recoverTimeS, double recoverMagCap) {
            double aNorm = Math.sqrt(ax * ax + ay * ay + az * az);
            if (aNorm < 2.0) {
                rejectTimerS = 0.0;
                return false;
            }
            double axu = ax / aNorm;
            double ayu = ay / aNorm;
            double azu = az / aNorm;
            double magErr = Math.abs(aNorm - gMag0);
            boolean magOk = magErr < magTol;
            boolean recoverMagOk = magErr < Math.min(magTol, recoverMagCap);
            double dotG = axu * gx + ayu * gy + azu * gz;

            if (!magOk) {
                rejectTimerS = Math.max(0.0, rejectTimerS - dt * 2.0);
                return false;
            }
            if (recoverMagOk && dotG < maxRejectCos && gyroMag < recoverGyroLimit) {
                rejectTimerS += dt;
                if (rejectTimerS >= recoverTimeS) {
                    setGravity(axu, ayu, azu);
                    return true;
                }
                return false;
            }
            rejectTimerS = Math.max(0.0, rejectTimerS - dt * 2.0);

            if (!allowCorrection || dotG < maxRejectCos) {
                return false;
            }
            double ex = ayu * gz - azu * gy;
            double ey = azu * gx - axu * gz;
            double ez = axu * gy - ayu * gx;
            integrateQuaternion(kp * ex, kp * ey, kp * ez, dt);
            return false;
        }

        void integrateQuaternion(double wx, double wy, double wz, double dt) {
            double wLen = Math.sqrt(wx * wx + wy * wy + wz * wz);
            if (!Double.isFinite(wLen) || !Double.isFinite(dt) || dt <= 0.0) return;
            double theta = Math.min(1.5, wLen * dt);
            if (theta < 1e-8) return;
            double half = 0.5 * theta;
            double s = Math.sin(half) / wLen;
            double dw = Math.cos(half);
            double dx = wx * s;
            double dy = wy * s;
            double dz = wz * s;

            double w = qw, x = qx, y = qy, z = qz;
            qw = w * dw - x * dx - y * dy - z * dz;
            qx = w * dx + x * dw + y * dz - z * dy;
            qy = w * dy - x * dz + y * dw + z * dx;
            qz = w * dz + x * dy - y * dx + z * dw;
            normalizeAndProject();
        }

        private void normalizeAndProject() {
            double n = Math.sqrt(qw * qw + qx * qx + qy * qy + qz * qz);
            if (n > 1e-6) {
                double inv = 1.0 / n;
                qw *= inv; qx *= inv; qy *= inv; qz *= inv;
            } else {
                qw = 1.0; qx = 0.0; qy = 0.0; qz = 0.0;
            }
            gx = 2.0 * (qx * qz - qw * qy);
            gy = 2.0 * (qy * qz + qw * qx);
            gz = qw * qw - qx * qx - qy * qy + qz * qz;
            double gl = Math.sqrt(gx * gx + gy * gy + gz * gz);
            if (gl > 1e-6) {
                gx /= gl; gy /= gl; gz /= gl;
            }
        }
    }

    private final SensorManager sensorManager;
    private final Sensor accelSensor;
    private final Sensor gyroSensor;
    private final Listener listener;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final HandlerThread sensorThread;
    private final Handler sensorHandler;

    private volatile boolean running = false;
    private volatile boolean shutDown = false;
    private volatile boolean paused = false;
    private volatile String engine = "gyro"; // "accel" | "gyro"
    private volatile double dpiScale = 1.2;
    private volatile boolean invertAxes = false;
    private volatile int displayRotation = Surface.ROTATION_0;
    private volatile boolean sensorUnreliable = false;
    private int unreliableSensorMask = 0;

    // Shared telemetry / Hz tracking
    private int sampleCount = 0;
    private long hzWindowStartMs = 0L;
    private int currentHz = 0;
    private long lastTelemetryMs = 0L;

    // ==== GyroMouseTracker state (空中飞鼠) ====
    private static final int GYRO_CALIB_SAMPLES = 25;
    private static final int GYRO_WIN_LEN = 18;
    private boolean gCalibrating = true;
    private int gCalibCount = 0;
    private double gSumX = 0, gSumY = 0, gSumZ = 0;
    private double gMinX = 999, gMaxX = -999, gMinY = 999, gMaxY = -999, gMinZ = 999, gMaxZ = -999;
    private double gBiasX = 0, gBiasY = 0, gBiasZ = 0;
    private int gStillStreak = 0;
    private double gStillTimeS = 0.0;
    private boolean gLastAccelStill = true;
    private final FusionAhrsLite gAhrs = new FusionAhrsLite(1.0, 18.0);
    private double gUpX = 0, gUpY = 0, gUpZ = 1;
    private double gPrevRx = 1, gPrevRy = 0, gPrevRz = 0;
    private double gRefMag = 9.80665;
    private boolean gHasGravity = false;
    private long gLastAccelTsNs = 0L;
    private long gLastGyroTsNs = 0L;
    private long gLastGyroMs = 0L;
    private double gLastGyroMag = 0.0;
    private boolean gMoving = false;
    private double gQuietTimerS = 0.0;
    private double gClickGuardS = 0.0;
    private final OneEuroFilter1D gEuroX = new OneEuroFilter1D(1.15, 0.95, 1.5);
    private final OneEuroFilter1D gEuroY = new OneEuroFilter1D(1.15, 0.95, 1.5);
    private final float[] gWinX = new float[GYRO_WIN_LEN];
    private final float[] gWinY = new float[GYRO_WIN_LEN];
    private final float[] gWinZ = new float[GYRO_WIN_LEN];
    private int gWinIdx = 0;
    private int gWinCount = 0;
    private double gAccDx = 0, gAccDy = 0;

    // ==== AccelMouseTracker state (位移飞鼠) ====
    private static final int ACCEL_CALIB_SAMPLES = 45;
    private static final int ACCEL_GYRO_MIN_CALIB_SAMPLES = 18;
    private static final int ACCEL_WIN_LEN = 14;
    private boolean aCalibrating = true;
    private int aCalibCount = 0;
    private double aSumX = 0, aSumY = 0, aSumZ = 0;
    private double aMinX = 999, aMaxX = -999, aMinY = 999, aMaxY = -999, aMinZ = 999, aMaxZ = -999;
    private double gMag0 = 9.80665;
    private double u0x = 0, u0y = 0, u0z = 1;
    private double exX = 1, exY = 0, exZ = 0;
    private double eyX = 0, eyY = 1, eyZ = 0;
    private double aPrevExX = 1, aPrevExY = 0, aPrevExZ = 0;
    private final FusionAhrsLite aAhrs = new FusionAhrsLite(0.6, 14.0);
    private double aGyroBiasX = 0, aGyroBiasY = 0, aGyroBiasZ = 0;
    private double aGyroSumX = 0, aGyroSumY = 0, aGyroSumZ = 0;
    private double aGyroMinX = 999, aGyroMaxX = -999, aGyroMinY = 999, aGyroMaxY = -999, aGyroMinZ = 999, aGyroMaxZ = -999;
    private double aLastGyroRawX = 0, aLastGyroRawY = 0, aLastGyroRawZ = 0;
    private int aGyroCalibCount = 0;
    private long aLastAccelTsNs = 0L;
    private long aLastGyroTsNs = 0L;
    private long aLastGyroMs = 0L;
    private double aLastGyroMag = 0.0;
    private boolean aMoving = false;
    private final OneEuroFilter1D aEuroX = new OneEuroFilter1D(1.5, 0.85, 1.5);
    private final OneEuroFilter1D aEuroY = new OneEuroFilter1D(1.5, 0.85, 1.5);
    private final float[] aWinX = new float[ACCEL_WIN_LEN];
    private final float[] aWinY = new float[ACCEL_WIN_LEN];
    private final float[] aWinZ = new float[ACCEL_WIN_LEN];
    private int aWinIdx = 0;
    private int aWinCount = 0;
    private double aVelX = 0, aVelY = 0;
    private double aPrevAx = 0, aPrevAy = 0;
    private double aQuietTimerS = 0.0;
    private double aLiftTimerS = 0.0;
    private double aLandTimerS = 0.0;
    private boolean aLifted = false;
    private double aClickGuardS = 0.0;
    private double aAccDx = 0, aAccDy = 0;

    private final float[] mappedBuf = new float[3];
    private static final double ACCEL_MAX_SPEED_MPS = 2.2;
    private static final int MAX_STEP_PX = 160;
    private static final double HARD_GAP_RECALIB_S = 1.5;
    private static final double GYRO_WAKE_DEADZONE = 0.032;
    private static final double GYRO_SUSTAIN_DEADZONE = 0.018;
    private static final double GYRO_QUIET_PARK_S = 0.045;
    private static final double CLICK_STABILIZE_WINDOW_S = 0.095;
    private static final double CLICK_BREAKOUT_RAD_S = 0.55;
    private static final double MAX_GYRO_BIAS_RAD = 0.50;

    private static final long SENSOR_UNRELIABLE_RECOVER_MS = 2500L;
    private static final int MAX_SENSOR_UNRELIABLE_RETRIES = 3;
    private long sensorUnreliableSinceMs = 0L;
    private int sensorUnreliableRetryCount = 0;
    private int pendingEmitDx = 0;
    private int pendingEmitDy = 0;

    @Override
    public void onSensorChanged(SensorEvent event) {
        int emitDx = 0;
        int emitDy = 0;
        Listener cb;
        synchronized (this) {
            if (!running || event == null || event.sensor == null
                    || event.values == null || event.values.length < 3) {
                return;
            }
            if (sensorUnreliable) {
                long nowMs = SystemClock.elapsedRealtime();
                long backoffMs = SENSOR_UNRELIABLE_RECOVER_MS << Math.min(sensorUnreliableRetryCount, 2);
                if (sensorUnreliableRetryCount < MAX_SENSOR_UNRELIABLE_RETRIES
                        && sensorUnreliableSinceMs > 0L && nowMs >= sensorUnreliableSinceMs
                        && (nowMs - sensorUnreliableSinceMs) >= backoffMs) {
                    sensorUnreliableRetryCount++;
                    unreliableSensorMask = 0;
                    sensorUnreliable = false;
                    sensorUnreliableSinceMs = 0L;
                    resetMotionForAccuracyChange();
                    emitTelemetry("传感器已尝试恢复，正在重新校准", "请保持静止", false, 0, 0, true);
                } else {
                    return;
                }
            }
            pendingEmitDx = 0;
            pendingEmitDy = 0;
            int type = event.sensor.getType();
            remapSensorAxes(event.values[0], event.values[1], event.values[2], displayRotation, mappedBuf);
            if ("gyro".equals(engine)) {
                if (type == Sensor.TYPE_ACCELEROMETER) {
                    onGyroModeAccel(mappedBuf[0], mappedBuf[1], mappedBuf[2], event.timestamp);
                } else if (type == Sensor.TYPE_GYROSCOPE) {
                    onGyroModeSample(mappedBuf[0], mappedBuf[1], mappedBuf[2], event.timestamp);
                }
            } else {
                if (type == Sensor.TYPE_GYROSCOPE) {
                    onAccelModeGyro(mappedBuf[0], mappedBuf[1], mappedBuf[2], event.timestamp);
                } else if (type == Sensor.TYPE_ACCELEROMETER) {
                    onAccelModeSample(mappedBuf[0], mappedBuf[1], mappedBuf[2], event.timestamp);
                }
            }
            emitDx = pendingEmitDx;
            emitDy = pendingEmitDy;
            pendingEmitDx = 0;
            pendingEmitDy = 0;
            cb = listener;
        }
        if ((emitDx != 0 || emitDy != 0) && cb != null) {
            cb.onDelta(emitDx, emitDy);
        }
    }

    @Override
    public synchronized void onAccuracyChanged(Sensor sensor, int accuracy) {
        if (!running || sensor == null) return;
        int bit = sensor.getType() == Sensor.TYPE_ACCELEROMETER ? 1
                : (sensor.getType() == Sensor.TYPE_GYROSCOPE ? 2 : 0);
        if (bit == 0) return;
        boolean wasUnreliable = sensorUnreliable;
        if (accuracy <= SensorManager.SENSOR_STATUS_UNRELIABLE) {
            unreliableSensorMask |= bit;
        } else if (accuracy >= SensorManager.SENSOR_STATUS_ACCURACY_LOW) {
            unreliableSensorMask &= ~bit;
            sensorUnreliableRetryCount = 0;
        }
        sensorUnreliable = unreliableSensorMask != 0;
        if (!wasUnreliable && sensorUnreliable) {
            sensorUnreliableSinceMs = SystemClock.elapsedRealtime();
            resetMotionForAccuracyChange();
            emitTelemetry("传感器精度不可靠，请保持设备静止并重新校准", "传感器暂不可用", false, 0, 0, true);
        } else if (wasUnreliable && !sensorUnreliable) {
            sensorUnreliableSinceMs = 0L;
            sensorUnreliableRetryCount = 0;
            resetMotionForAccuracyChange();
            emitTelemetry("传感器已恢复，正在重新校准", "请保持静止", false, 0, 0, true);
        }
    }

    private void resetMotionForAccuracyChange() {
        if ("gyro".equals(engine)) {
            resetGyroCalib();
            gAhrs.reset();
            gHasGravity = false;
        } else {
            resetAccelCalib();
            aAhrs.reset();
        }
    }

    public ImuMouseTracker(Context context, Listener listener) {
        this.sensorManager = (SensorManager) context.getSystemService(Context.SENSOR_SERVICE);
        this.accelSensor = sensorManager != null ? sensorManager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) : null;
        this.gyroSensor = sensorManager != null ? sensorManager.getDefaultSensor(Sensor.TYPE_GYROSCOPE) : null;
        this.listener = listener;
        this.sensorThread = new HandlerThread("PivotLink-IMU");
        this.sensorThread.start();
        this.sensorHandler = new Handler(sensorThread.getLooper());
    }

    public synchronized void setDisplayRotation(int rotation) {
        if (rotation < Surface.ROTATION_0 || rotation > Surface.ROTATION_270) return;
        if (displayRotation != rotation) {
            displayRotation = rotation;
            resetMotionForRotation();
        }
    }

    private void resetMotionForRotation() {
        if ("gyro".equals(engine)) {
            resetGyroCalib();
            gAhrs.reset();
            gHasGravity = false;
        } else {
            resetAccelCalib();
            aAhrs.reset();
        }
        if (running) {
            emitTelemetry("屏幕旋转，正在重新校准...", "请保持静止", false, 0, 0, true);
        }
    }

    private static void remapSensorAxes(float x, float y, float z, int rotation, float[] out) {
        switch (rotation) {
            case Surface.ROTATION_90:
                out[0] = y; out[1] = -x; out[2] = z;
                break;
            case Surface.ROTATION_180:
                out[0] = -x; out[1] = -y; out[2] = z;
                break;
            case Surface.ROTATION_270:
                out[0] = -y; out[1] = x; out[2] = z;
                break;
            case Surface.ROTATION_0:
            default:
                out[0] = x; out[1] = y; out[2] = z;
                break;
        }
    }

    public synchronized void setDpiScale(double scale) {
        if (!Double.isFinite(scale)) {
            this.dpiScale = 1.2;
            return;
        }
        this.dpiScale = Math.max(0.4, Math.min(6.0, scale));
    }

    public synchronized void setInvertAxes(boolean inv) {
        if (this.invertAxes != inv) {
            this.invertAxes = inv;
            gEuroX.reset(); gEuroY.reset();
            gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
            aEuroX.reset(); aEuroY.reset();
            aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
            gMoving = false; gQuietTimerS = 0.0; gClickGuardS = 0.0;
            aMoving = false; aClickGuardS = 0.0;
            gAccDx = 0; gAccDy = 0;
            aAccDx = 0; aAccDy = 0;
            aVelX = 0; aVelY = 0;
        }
    }

    public synchronized void setPaused(boolean p) {
        boolean wasPaused = this.paused;
        this.paused = p;
        if (p) {
            gMoving = false; gQuietTimerS = 0.0; gClickGuardS = 0.0; gStillTimeS = 0.0;
            aMoving = false; aClickGuardS = 0.0;
            gAccDx = 0; gAccDy = 0;
            aAccDx = 0; aAccDy = 0;
            aVelX = 0; aVelY = 0;
            aPrevAx = 0; aPrevAy = 0;
            gEuroX.reset(); gEuroY.reset();
            gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
            aEuroX.reset(); aEuroY.reset();
            aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
        } else if (wasPaused) {
            gWinIdx = 0; gWinCount = 0; gStillStreak = 0; gStillTimeS = 0.0;
            gMoving = false; gQuietTimerS = 0.0; gClickGuardS = 0.0;
            aWinIdx = 0; aWinCount = 0; aQuietTimerS = 0;
            aMoving = false; aClickGuardS = 0.0;
            aLifted = false; aLiftTimerS = 0.0; aLandTimerS = 0.0;
            gAccDx = 0; gAccDy = 0;
            aAccDx = 0; aAccDy = 0;
            aVelX = 0; aVelY = 0;
            aPrevAx = 0; aPrevAy = 0;
            gEuroX.reset(); gEuroY.reset();
            gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
            aEuroX.reset(); aEuroY.reset();
            aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
        }
    }

    public synchronized void notifyClickImpulse() {
        gClickGuardS = CLICK_STABILIZE_WINDOW_S;
        aClickGuardS = CLICK_STABILIZE_WINDOW_S;
        gAccDx = 0.0;
        gAccDy = 0.0;
        aAccDx = 0.0;
        aAccDy = 0.0;
        aVelX = 0.0;
        aVelY = 0.0;
        aPrevAx = 0.0;
        aPrevAy = 0.0;
    }

    public synchronized void recalibrate() {
        sensorUnreliable = false;
        unreliableSensorMask = 0;
        sensorUnreliableSinceMs = 0L;
        sensorUnreliableRetryCount = 0;
        if ("gyro".equals(engine)) {
            resetGyroCalib();
            if (running) {
                emitTelemetry("空中飞鼠归零中...", "请保持静止 0.3 秒", false, 0, 0, true);
            }
        } else {
            resetAccelCalib();
            if (running) {
                emitTelemetry("位移飞鼠校准中...", "请平放静止 0.5 秒", false, 0, 0, true);
            }
        }
    }

    public synchronized String start(String mode) {
        if (shutDown) {
            return "传感器线程已关闭";
        }
        stop();
        this.engine = "accel".equals(mode) ? "accel" : "gyro";
        this.paused = false;
        this.sampleCount = 0;
        this.hzWindowStartMs = SystemClock.elapsedRealtime();
        this.currentHz = 0;
        this.lastTelemetryMs = 0L;

        if (sensorManager == null) {
            return "传感器服务不可用";
        }
        if (accelSensor == null || gyroSensor == null) {
            return "当前设备必须同时支持加速度计和陀螺仪，无法启动飞鼠";
        }
        sensorUnreliable = false;
        unreliableSensorMask = 0;
        sensorUnreliableSinceMs = 0L;
        sensorUnreliableRetryCount = 0;

        if ("gyro".equals(engine)) {
            gAhrs.reset();
            gHasGravity = false;
            gUpX = 0; gUpY = 0; gUpZ = 1;
            resetGyroCalib();
            boolean accelOk = false;
            boolean gyroOk = false;
            try {
                accelOk = sensorManager.registerListener(this, accelSensor, 20000, sensorHandler);
                gyroOk = sensorManager.registerListener(this, gyroSensor, 10000, sensorHandler);
            } catch (RuntimeException ex) {
                sensorManager.unregisterListener(this);
                return "空中飞鼠传感器注册异常：" + ex.getMessage();
            }
            if (!accelOk || !gyroOk) {
                sensorManager.unregisterListener(this);
                return !accelOk ? "加速度计注册失败，空中飞鼠无法启动" : "陀螺仪注册失败，空中飞鼠无法启动";
            }
            running = true;
            emitTelemetry("空中飞鼠归零中...", "请保持静止 0.3 秒", false, 0, 0, true);
            return "";
        } else {
            aAhrs.reset();
            resetAccelCalib();
            boolean gyroOk = false;
            boolean accelOk = false;
            try {
                gyroOk = sensorManager.registerListener(this, gyroSensor, 10000, sensorHandler);
                accelOk = sensorManager.registerListener(this, accelSensor, 10000, sensorHandler);
            } catch (RuntimeException ex) {
                sensorManager.unregisterListener(this);
                return "位移飞鼠传感器注册异常：" + ex.getMessage();
            }
            if (!gyroOk || !accelOk) {
                sensorManager.unregisterListener(this);
                return !gyroOk ? "陀螺仪注册失败，位移飞鼠无法启动" : "加速度计注册失败，位移飞鼠无法启动";
            }
            running = true;
            emitTelemetry("位移飞鼠校准中...", "请平放静止 0.5 秒", false, 0, 0, true);
            return "";
        }
    }

    public boolean isRunning() {
        return running;
    }

    public synchronized void shutdown() {
        shutDown = true;
        stop();
        mainHandler.removeCallbacksAndMessages(null);
        sensorThread.quitSafely();
    }

    public synchronized void stop() {
        boolean wasRunning = running;
        running = false;
        if (sensorManager != null) {
            try {
                sensorManager.unregisterListener(this);
            } catch (Exception ignored) {
            }
        }
        gAccDx = 0; gAccDy = 0;
        gMoving = false; gQuietTimerS = 0.0; gClickGuardS = 0.0; gStillTimeS = 0.0;
        aAccDx = 0; aAccDy = 0;
        aVelX = 0; aVelY = 0;
        aPrevAx = 0; aPrevAy = 0;
        aMoving = false; aClickGuardS = 0.0;
        aLifted = false; aLiftTimerS = 0.0; aLandTimerS = 0.0;
        mainHandler.removeCallbacksAndMessages(null);
        if (wasRunning && !shutDown) {
            emitTelemetry("已停止", "0Hz", false, 0, 0, true);
        }
    }

    private void resetGyroCalib() {
        gCalibrating = true;
        gCalibCount = 0;
        gSumX = 0; gSumY = 0; gSumZ = 0;
        gMinX = 999; gMaxX = -999; gMinY = 999; gMaxY = -999; gMinZ = 999; gMaxZ = -999;
        gStillStreak = 0; gStillTimeS = 0.0; gLastAccelStill = true;
        gLastGyroMag = 0;
        gRefMag = 9.80665;
        gPrevRx = 1; gPrevRy = 0; gPrevRz = 0;
        gMoving = false; gQuietTimerS = 0.0; gClickGuardS = 0.0;
        gAhrs.reset();
        gEuroX.reset(); gEuroY.reset();
        gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
        gWinIdx = 0; gWinCount = 0;
        gLastGyroTsNs = 0L; gLastAccelTsNs = 0L; gLastGyroMs = 0L;
        gAccDx = 0; gAccDy = 0;
    }

    private void resetAccelCalib() {
        aCalibrating = true;
        aCalibCount = 0;
        aSumX = 0; aSumY = 0; aSumZ = 0;
        aMinX = 999; aMaxX = -999; aMinY = 999; aMaxY = -999; aMinZ = 999; aMaxZ = -999;
        aGyroBiasX = 0; aGyroBiasY = 0; aGyroBiasZ = 0;
        aGyroSumX = 0; aGyroSumY = 0; aGyroSumZ = 0;
        aGyroMinX = 999; aGyroMaxX = -999; aGyroMinY = 999; aGyroMaxY = -999; aGyroMinZ = 999; aGyroMaxZ = -999;
        aGyroCalibCount = 0;
        aPrevExX = 1; aPrevExY = 0; aPrevExZ = 0;
        aLastGyroMag = 0.0;
        aAhrs.reset();
        aEuroX.reset(); aEuroY.reset();
        aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
        aWinIdx = 0; aWinCount = 0;
        aLastAccelTsNs = 0L; aLastGyroTsNs = 0L; aLastGyroMs = 0L;
        aVelX = 0; aVelY = 0;
        aPrevAx = 0; aPrevAy = 0;
        aQuietTimerS = 0; aLiftTimerS = 0; aLandTimerS = 0;
        aLifted = false; aMoving = false; aClickGuardS = 0.0;
        aAccDx = 0; aAccDy = 0;
    }

    // =========================================================================
    // Mode 2: GyroMouseTracker (空中飞鼠) — faithful port of ImuMouseTracker.ets
    // =========================================================================
    private void onGyroModeAccel(float ax, float ay, float az, long tsNs) {
        if (!Double.isFinite(ax) || !Double.isFinite(ay) || !Double.isFinite(az) || tsNs < 0) return;
        double aDt = 0.02;
        if (tsNs > 0) {
            if (gLastAccelTsNs > 0) {
                if (tsNs <= gLastAccelTsNs) {
                    if (gLastAccelTsNs - tsNs > 50_000_000L) gLastAccelTsNs = tsNs;
                    return;
                }
                double dSec = (tsNs - gLastAccelTsNs) / 1e9;
                if (dSec <= 0.001) return;
                if (dSec > 0.1) {
                    if (dSec > HARD_GAP_RECALIB_S) {
                        resetGyroCalib();
                        gAhrs.reset();
                        gHasGravity = false;
                        emitTelemetry("传感器恢复，正在重新归零...", "请保持静止", false, 0, 0, true);
                    } else {
                        gAhrs.clearPrevGyro();
                    }
                    gLastAccelTsNs = tsNs;
                    return;
                }
                aDt = dSec;
            }
            gLastAccelTsNs = tsNs;
        } else if (gLastAccelTsNs > 0) {
            return;
        }
        double mag = Math.sqrt(ax * ax + ay * ay + az * az);
        if (mag <= 2.0) return;
        gLastAccelStill = Math.abs(mag - gRefMag) < 0.35;
        long nowMs = SystemClock.elapsedRealtime();
        boolean gyroFresh = (gLastGyroTsNs > 0 && Math.abs(tsNs - gLastGyroTsNs) < 250_000_000L)
                || (gLastGyroMs > 0 && nowMs >= gLastGyroMs && (nowMs - gLastGyroMs) < 250L);
        double effGyroMag = gyroFresh ? gLastGyroMag : 9.9;
        if (!gHasGravity) {
            if (mag <= 8.2 || mag >= 11.4) return;
            gRefMag = mag;
            gAhrs.setGravity(ax / mag, ay / mag, az / mag);
            gUpX = gAhrs.gx; gUpY = gAhrs.gy; gUpZ = gAhrs.gz;
            gHasGravity = true;
        } else {
            if (gyroFresh && effGyroMag < 0.08 && Math.abs(mag - gRefMag) < 0.45 && mag > 8.2 && mag < 11.4) {
                gRefMag += (1.0 - Math.exp(-aDt / 2.0)) * (mag - gRefMag);
            }
            gAhrs.fuseAccel(ax, ay, az, gRefMag, effGyroMag, aDt, true, 0.85, 0.45, 0.45, 0.25);
            gUpX = gAhrs.gx; gUpY = gAhrs.gy; gUpZ = gAhrs.gz;
        }
    }

    private void onGyroModeSample(float gxRaw, float gyRaw, float gzRaw, long tsNs) {
        if (!Double.isFinite(gxRaw) || !Double.isFinite(gyRaw) || !Double.isFinite(gzRaw) || tsNs < 0) return;
        double dt = 0.01;
        if (tsNs > 0) {
            if (gLastGyroTsNs > 0) {
                if (tsNs <= gLastGyroTsNs) {
                    if (gLastGyroTsNs - tsNs > 50_000_000L) {
                        gLastGyroTsNs = tsNs;
                        gAhrs.clearPrevGyro();
                        gEuroX.reset(); gEuroY.reset();
                        gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
                        gMoving = false; gQuietTimerS = 0.0;
                    }
                    return;
                }
                double dSec = (tsNs - gLastGyroTsNs) / 1e9;
                if (dSec <= 0.0005) return;
                if (dSec > 0.1) {
                    if (dSec > HARD_GAP_RECALIB_S) {
                        resetGyroCalib();
                        gAhrs.reset();
                        gHasGravity = false;
                        emitTelemetry("传感器恢复，正在重新归零...", "请保持静止", false, 0, 0, true);
                    } else {
                        gAhrs.clearPrevGyro();
                        gEuroX.reset(); gEuroY.reset();
                        gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
                        gMoving = false; gQuietTimerS = 0.0;
                        gWinIdx = 0; gWinCount = 0; gStillStreak = 0; gStillTimeS = 0.0;
                        gAccDx = 0; gAccDy = 0;
                    }
                    gLastGyroTsNs = tsNs;
                    gLastGyroMs = SystemClock.elapsedRealtime();
                    return;
                }
                dt = dSec;
            }
            gLastGyroTsNs = tsNs;
            gLastGyroMs = SystemClock.elapsedRealtime();
        } else if (gLastGyroTsNs > 0) {
            return;
        }

        updateHz();

        if (gCalibrating) {
            gCalibCount++;
            gSumX += gxRaw; gSumY += gyRaw; gSumZ += gzRaw;
            if (gxRaw < gMinX) gMinX = gxRaw; if (gxRaw > gMaxX) gMaxX = gxRaw;
            if (gyRaw < gMinY) gMinY = gyRaw; if (gyRaw > gMaxY) gMaxY = gyRaw;
            if (gzRaw < gMinZ) gMinZ = gzRaw; if (gzRaw > gMaxZ) gMaxZ = gzRaw;
            double cSpread = Math.max(gMaxX - gMinX, Math.max(gMaxY - gMinY, gMaxZ - gMinZ));
            double cMaxAbs = Math.max(
                    Math.max(Math.abs(gMinX), Math.abs(gMaxX)),
                    Math.max(Math.max(Math.abs(gMinY), Math.abs(gMaxY)), Math.max(Math.abs(gMinZ), Math.abs(gMaxZ))));
            if (cSpread > 0.15 || cMaxAbs > 0.30) {
                gCalibCount = 0;
                gSumX = 0; gSumY = 0; gSumZ = 0;
                gMinX = 999; gMaxX = -999; gMinY = 999; gMaxY = -999; gMinZ = 999; gMaxZ = -999;
                gWinIdx = 0; gWinCount = 0;
                emitTelemetry("检测到晃动，请保持静止 0.3 秒...", "等待静止", false, 0, 0, false);
                return;
            }
            if (gCalibCount >= GYRO_CALIB_SAMPLES) {
                gBiasX = gSumX / gCalibCount;
                gBiasY = gSumY / gCalibCount;
                gBiasZ = gSumZ / gCalibCount;
                gCalibrating = false;
                gStillStreak = 0;
                gWinIdx = 0; gWinCount = 0;
                gMoving = false; gQuietTimerS = 0.0;
                gAhrs.resetPrevGyroZero();
                gEuroX.reset(); gEuroY.reset();
                gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
                emitTelemetry("空中飞鼠就绪 · 1€防抖防串轴", currentHz + "Hz · 自动零漂锁", true, 0, 0, true);
            }
            return;
        }

        if (paused) {
            double pwx = gxRaw - gBiasX, pwy = gyRaw - gBiasY, pwz = gzRaw - gBiasZ;
            gLastGyroMag = Math.sqrt(pwx * pwx + pwy * pwy + pwz * pwz);
            if (gHasGravity) {
                gAhrs.updateGyro(pwx, pwy, pwz, dt);
                gUpX = gAhrs.gx; gUpY = gAhrs.gy; gUpZ = gAhrs.gz;
            }
            emitTelemetry("已暂停", "空中飞鼠 · " + currentHz + "Hz", false, 0, 0, false);
            return;
        }

        gWinX[gWinIdx] = gxRaw;
        gWinY[gWinIdx] = gyRaw;
        gWinZ[gWinIdx] = gzRaw;
        gWinIdx = (gWinIdx + 1) % GYRO_WIN_LEN;
        if (gWinCount < GYRO_WIN_LEN) gWinCount++;

        double wx = gxRaw - gBiasX;
        double wy = gyRaw - gBiasY;
        double wz = gzRaw - gBiasZ;
        gLastGyroMag = Math.sqrt(wx * wx + wy * wy + wz * wz);

        if (gHasGravity) {
            gAhrs.updateGyro(wx, wy, wz, dt);
            gUpX = gAhrs.gx; gUpY = gAhrs.gy; gUpZ = gAhrs.gz;
        }

        if (gWinCount >= GYRO_WIN_LEN) {
            double sX = 0, sY = 0, sZ = 0;
            for (int i = 0; i < GYRO_WIN_LEN; i++) {
                sX += gWinX[i]; sY += gWinY[i]; sZ += gWinZ[i];
            }
            double invN = 1.0 / GYRO_WIN_LEN;
            double invB = 1.0 / (GYRO_WIN_LEN - 1);
            double meanX = sX * invN, meanY = sY * invN, meanZ = sZ * invN;
            double sqX = 0, sqY = 0, sqZ = 0;
            for (int i = 0; i < GYRO_WIN_LEN; i++) {
                double dxW = gWinX[i] - meanX, dyW = gWinY[i] - meanY, dzW = gWinZ[i] - meanZ;
                sqX += dxW * dxW; sqY += dyW * dyW; sqZ += dzW * dzW;
            }
            double stdX = Math.sqrt(sqX * invB);
            double stdY = Math.sqrt(sqY * invB);
            double stdZ = Math.sqrt(sqZ * invB);
            double maxStd = Math.max(stdX, Math.max(stdY, stdZ));
            double maxRes = Math.max(Math.abs(meanX - gBiasX), Math.max(Math.abs(meanY - gBiasY), Math.abs(meanZ - gBiasZ)));
            double maxMeanAbs = Math.max(Math.abs(meanX), Math.max(Math.abs(meanY), Math.abs(meanZ)));
            if (maxStd < 0.045 && (maxRes < 0.12 || maxMeanAbs < 0.05)) {
                gStillStreak++;
                gStillTimeS += dt;
            } else {
                gStillStreak = 0;
                gStillTimeS = 0.0;
            }
            boolean accelStillOk = !gHasGravity || gLastAccelStill;
            boolean absRecover = gStillTimeS >= 1.5 && maxStd < 0.025 && maxMeanAbs < 0.05 && accelStillOk;
            boolean tightSnap = maxStd < 0.030 && maxRes < 0.030 && accelStillOk;
            boolean slowEmaLock = gStillTimeS >= 0.30 && maxStd < 0.035 && maxRes < 0.08 && accelStillOk;
            boolean gentleHold = maxStd < 0.045 && maxRes < 0.035 && gStillTimeS >= 0.25 && accelStillOk;
            if (absRecover || tightSnap || slowEmaLock || gentleHold) {
                if (!absRecover && !tightSnap && (slowEmaLock || (gentleHold && maxRes >= 0.02))) {
                    gBiasX = gBiasX * 0.80 + meanX * 0.20;
                    gBiasY = gBiasY * 0.80 + meanY * 0.20;
                    gBiasZ = gBiasZ * 0.80 + meanZ * 0.20;
                } else {
                    gBiasX = meanX; gBiasY = meanY; gBiasZ = meanZ;
                }
                gBiasX = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, gBiasX));
                gBiasY = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, gBiasY));
                gBiasZ = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, gBiasZ));
                gLastGyroMag = 0;
                gMoving = false; gQuietTimerS = 0.0;
                gAhrs.resetPrevGyroZero();
                gEuroX.reset(); gEuroY.reset();
                gEuroX.filter(0.0, 0.01); gEuroY.filter(0.0, 0.01);
                gAccDx = 0; gAccDy = 0;
                emitTelemetry("空中飞鼠 · 静止归零锁", "零漂锁定 · " + currentHz + "Hz", true, 0, 0, false);
                return;
            }
        }

        double omegaYaw = wx * gUpX + wy * gUpY + wz * gUpZ;
        double rx = gUpY * gUpY + gUpZ * gUpZ;
        double ry = -gUpX * gUpY;
        double rz = -gUpX * gUpZ;
        double rLen = Math.sqrt(rx * rx + ry * ry + rz * rz);
        if (rLen > 0.15) {
            rx /= rLen; ry /= rLen; rz /= rLen;
            gPrevRx = rx; gPrevRy = ry; gPrevRz = rz;
        } else {
            double dotP = gPrevRx * gUpX + gPrevRy * gUpY + gPrevRz * gUpZ;
            rx = gPrevRx - dotP * gUpX;
            ry = gPrevRy - dotP * gUpY;
            rz = gPrevRz - dotP * gUpZ;
            double pLen = Math.sqrt(rx * rx + ry * ry + rz * rz);
            if (pLen > 1e-6) {
                rx /= pLen; ry /= pLen; rz /= pLen;
                gPrevRx = rx; gPrevRy = ry; gPrevRz = rz;
            } else {
                rx = 0; ry = 0; rz = gUpX >= 0 ? -1 : 1;
                gPrevRx = rx; gPrevRy = ry; gPrevRz = rz;
            }
        }
        double omegaPitch = wx * rx + wy * ry + wz * rz;

        double rawDx = -omegaYaw;
        double rawDy = -omegaPitch * 1.45;
        if (invertAxes) {
            rawDx = -rawDx;
            rawDy = -rawDy;
        }

        if (gClickGuardS > 0.0) {
            double rawSpeed = Math.sqrt(rawDx * rawDx + rawDy * rawDy);
            if (rawSpeed >= CLICK_BREAKOUT_RAD_S) {
                gClickGuardS = 0.0;
            } else {
                gClickGuardS = Math.max(0.0, gClickGuardS - dt);
                gAccDx = 0.0;
                gAccDy = 0.0;
                emitTelemetry("空中飞鼠 · 点击防抖锁定", "点击稳像 · " + currentHz + "Hz", true, 0, 0, false);
                return;
            }
        }
        double filtDx = gEuroX.filter(rawDx, dt);
        double filtDy = gEuroY.filter(rawDy, dt);
        double speed = Math.sqrt(filtDx * filtDx + filtDy * filtDy);
        if (!gMoving) {
            if (speed > GYRO_WAKE_DEADZONE) {
                gMoving = true;
                gQuietTimerS = 0.0;
            }
        } else {
            if (speed <= GYRO_SUSTAIN_DEADZONE) {
                gQuietTimerS += dt;
                if (gQuietTimerS >= GYRO_QUIET_PARK_S) {
                    gMoving = false;
                    gQuietTimerS = 0.0;
                    gAccDx = 0; gAccDy = 0;
                }
            } else {
                gQuietTimerS = 0.0;
            }
        }
        int sendX = 0, sendY = 0;

        if (gMoving && speed > GYRO_SUSTAIN_DEADZONE) {
            double effective = (speed - GYRO_SUSTAIN_DEADZONE) / speed;
            double dpi = dpiScale;
            double slowGain = Math.sqrt(dpi);
            double fastGain = Math.max(slowGain * 1.25, dpi * 1.15);
            double tCurve = Math.min(1.0, Math.max(0.0, (speed - 0.10) / 1.50));
            double curve = tCurve * tCurve * (3.0 - 2.0 * tCurve);
            double dynGain = slowGain * (1.0 - curve) + fastGain * curve;
            double speedBoost = 0.35 + 0.65 * Math.min(1.6, speed * 1.15);
            double gain = 700.0 * dynGain * speedBoost * dt;

            double stepX = filtDx * effective * gain;
            double stepY = filtDy * effective * gain;
            if (gAccDx * stepX < 0.0) gAccDx = 0.0;
            if (gAccDy * stepY < 0.0) gAccDy = 0.0;
            gAccDx += stepX;
            gAccDy += stepY;
            if (!Double.isFinite(gAccDx)) gAccDx = 0.0;
            if (!Double.isFinite(gAccDy)) gAccDy = 0.0;
            long rawRoundX = Math.round(gAccDx);
            long rawRoundY = Math.round(gAccDy);
            if (rawRoundX > MAX_STEP_PX) {
                sendX = MAX_STEP_PX;
                gAccDx = 0.0;
            } else if (rawRoundX < -MAX_STEP_PX) {
                sendX = -MAX_STEP_PX;
                gAccDx = 0.0;
            } else {
                sendX = (int) rawRoundX;
                gAccDx -= sendX;
            }
            if (rawRoundY > MAX_STEP_PX) {
                sendY = MAX_STEP_PX;
                gAccDy = 0.0;
            } else if (rawRoundY < -MAX_STEP_PX) {
                sendY = -MAX_STEP_PX;
                gAccDy = 0.0;
            } else {
                sendY = (int) rawRoundY;
                gAccDy -= sendY;
            }

            if (sendX != 0 || sendY != 0) {
                pendingEmitDx = sendX;
                pendingEmitDy = sendY;
            }
        } else if (!gMoving) {
            gAccDx = 0; gAccDy = 0;
        }

        if (shouldEmitTelemetry(false)) {
            emitTelemetry(
                    "空中飞鼠 · 世界轴追踪中",
                    String.format(java.util.Locale.US, "Yaw %.2f · Pitch %.2f · %dHz", -omegaYaw, -omegaPitch, currentHz),
                    true, sendX, sendY, false);
        }
    }

    // =========================================================================
    // Mode 1: AccelMouseTracker (位移飞鼠) — Fixed-frame impulse + rest anchor
    // =========================================================================
    private void onAccelModeGyro(float gxRaw, float gyRaw, float gzRaw, long tsNs) {
        if (!Double.isFinite(gxRaw) || !Double.isFinite(gyRaw) || !Double.isFinite(gzRaw) || tsNs < 0) return;
        double dt = 0.01;
        if (tsNs > 0) {
            if (aLastGyroTsNs > 0) {
                if (tsNs <= aLastGyroTsNs) {
                    if (aLastGyroTsNs - tsNs > 50_000_000L) {
                        aLastGyroTsNs = tsNs;
                        aAhrs.clearPrevGyro();
                    }
                    return;
                }
                double dSec = (tsNs - aLastGyroTsNs) / 1e9;
                if (dSec <= 0.0005) return;
                if (dSec > 0.1) {
                    if (dSec > HARD_GAP_RECALIB_S) {
                        resetAccelCalib();
                        aAhrs.reset();
                        emitTelemetry("传感器恢复，正在重新归零...", "请保持静止", false, 0, 0, true);
                    } else {
                        aAhrs.clearPrevGyro();
                    }
                    aLastGyroTsNs = tsNs;
                    aLastGyroMs = SystemClock.elapsedRealtime();
                    return;
                }
                dt = dSec;
            }
            aLastGyroTsNs = tsNs;
            aLastGyroMs = SystemClock.elapsedRealtime();
        } else if (aLastGyroTsNs > 0) {
            return;
        }
        if (aCalibrating) {
            if (aGyroCalibCount >= 200) {
                return;
            }
            aGyroSumX += gxRaw; aGyroSumY += gyRaw; aGyroSumZ += gzRaw;
            if (gxRaw < aGyroMinX) aGyroMinX = gxRaw; if (gxRaw > aGyroMaxX) aGyroMaxX = gxRaw;
            if (gyRaw < aGyroMinY) aGyroMinY = gyRaw; if (gyRaw > aGyroMaxY) aGyroMaxY = gyRaw;
            if (gzRaw < aGyroMinZ) aGyroMinZ = gzRaw; if (gzRaw > aGyroMaxZ) aGyroMaxZ = gzRaw;
            aGyroCalibCount++;
            return;
        }
        aLastGyroRawX = gxRaw; aLastGyroRawY = gyRaw; aLastGyroRawZ = gzRaw;
        double awx = gxRaw - aGyroBiasX;
        double awy = gyRaw - aGyroBiasY;
        double awz = gzRaw - aGyroBiasZ;
        aLastGyroMag = Math.sqrt(awx * awx + awy * awy + awz * awz);
        aAhrs.updateGyro(awx, awy, awz, dt);
    }

    private void onAccelModeSample(float axRaw, float ayRaw, float azRaw, long tsNs) {
        if (!Double.isFinite(axRaw) || !Double.isFinite(ayRaw) || !Double.isFinite(azRaw) || tsNs < 0) return;
        double dt = 0.01;
        if (tsNs > 0) {
            if (aLastAccelTsNs > 0) {
                if (tsNs <= aLastAccelTsNs) {
                    if (aLastAccelTsNs - tsNs > 50_000_000L) {
                        aLastAccelTsNs = tsNs;
                        aEuroX.reset(); aEuroY.reset();
                        aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
                    }
                    return;
                }
                double dSec = (tsNs - aLastAccelTsNs) / 1e9;
                if (dSec <= 0.0005) return;
                if (dSec > 0.1) {
                    if (dSec > HARD_GAP_RECALIB_S) {
                        resetAccelCalib();
                        aAhrs.reset();
                        emitTelemetry("传感器恢复，正在重新归零...", "请保持静止", false, 0, 0, true);
                    } else {
                        aEuroX.reset(); aEuroY.reset();
                        aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
                        aWinIdx = 0; aWinCount = 0; aMoving = false;
                        aVelX = 0; aVelY = 0;
                        aPrevAx = 0; aPrevAy = 0;
                        aAccDx = 0; aAccDy = 0;
                    }
                    aLastAccelTsNs = tsNs;
                    return;
                }
                dt = dSec;
            }
            aLastAccelTsNs = tsNs;
        } else if (aLastAccelTsNs > 0) {
            return;
        }

        updateHz();

        if (aCalibrating) {
            aCalibCount++;
            aSumX += axRaw; aSumY += ayRaw; aSumZ += azRaw;
            if (axRaw < aMinX) aMinX = axRaw; if (axRaw > aMaxX) aMaxX = axRaw;
            if (ayRaw < aMinY) aMinY = ayRaw; if (ayRaw > aMaxY) aMaxY = ayRaw;
            if (azRaw < aMinZ) aMinZ = azRaw; if (azRaw > aMaxZ) aMaxZ = azRaw;
            double spread = Math.max(aMaxX - aMinX, Math.max(aMaxY - aMinY, aMaxZ - aMinZ));
            double wSpread = aGyroCalibCount > 0 ? Math.max(aGyroMaxX - aGyroMinX, Math.max(aGyroMaxY - aGyroMinY, aGyroMaxZ - aGyroMinZ)) : 0.0;
            double wMeanMag = aGyroCalibCount > 0 ? Math.sqrt(
                    Math.pow(aGyroSumX / aGyroCalibCount, 2) +
                    Math.pow(aGyroSumY / aGyroCalibCount, 2) +
                    Math.pow(aGyroSumZ / aGyroCalibCount, 2)) : 0.0;
            if (aCalibCount > 200 || spread > 0.65 || (aGyroCalibCount >= 10 && (wSpread > 0.18 || wMeanMag > 0.25))) {
                aCalibCount = 0;
                aSumX = 0; aSumY = 0; aSumZ = 0;
                aMinX = 999; aMaxX = -999; aMinY = 999; aMaxY = -999; aMinZ = 999; aMaxZ = -999;
                aGyroSumX = 0; aGyroSumY = 0; aGyroSumZ = 0; aGyroCalibCount = 0;
                aGyroMinX = 999; aGyroMaxX = -999; aGyroMinY = 999; aGyroMaxY = -999; aGyroMinZ = 999; aGyroMaxZ = -999;
                emitTelemetry("检测到晃动，请平放静止 0.5 秒...", "等待静止", false, 0, 0, false);
                return;
            }
            if (aCalibCount >= ACCEL_CALIB_SAMPLES && aGyroCalibCount >= ACCEL_GYRO_MIN_CALIB_SAMPLES) {
                double mx = aSumX / aCalibCount;
                double my = aSumY / aCalibCount;
                double mz = aSumZ / aCalibCount;
                double candMag = Math.sqrt(mx * mx + my * my + mz * mz);
                if (!Double.isFinite(candMag) || candMag < 6.5 || candMag > 13.5) {
                    aCalibCount = 0;
                    aSumX = 0; aSumY = 0; aSumZ = 0;
                    aMinX = 999; aMaxX = -999; aMinY = 999; aMaxY = -999; aMinZ = 999; aMaxZ = -999;
                    aGyroSumX = 0; aGyroSumY = 0; aGyroSumZ = 0; aGyroCalibCount = 0;
                    aGyroMinX = 999; aGyroMaxX = -999; aGyroMinY = 999; aGyroMaxY = -999; aGyroMinZ = 999; aGyroMaxZ = -999;
                    emitTelemetry("重力读数异常，请平放静止 0.5 秒...", "等待稳定重力", false, 0, 0, false);
                    return;
                }
                gMag0 = candMag;
                u0x = mx / gMag0; u0y = my / gMag0; u0z = mz / gMag0;
                aGyroBiasX = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroSumX / aGyroCalibCount));
                aGyroBiasY = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroSumY / aGyroCalibCount));
                aGyroBiasZ = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroSumZ / aGyroCalibCount));
                buildTangentBasis(u0x, u0y, u0z);
                aAhrs.setGravity(u0x, u0y, u0z);
                aCalibrating = false;
                aWinIdx = 0; aWinCount = 0;
                aVelX = 0; aVelY = 0;
                aPrevAx = 0; aPrevAy = 0;
                aEuroX.reset(); aEuroY.reset();
                aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
                emitTelemetry("位移飞鼠就绪 · 桌面平移操控", currentHz + "Hz · 静止锚定", true, 0, 0, true);
            }
            return;
        }

        if (paused) {
            aVelX = 0; aVelY = 0; aAccDx = 0; aAccDy = 0;
            emitTelemetry("已暂停", "位移飞鼠 · " + currentHz + "Hz", false, 0, 0, false);
            return;
        }

        // Remove gravity using AHRS-projected body-frame gravity unit vector
        double linX = axRaw - aAhrs.gx * gMag0;
        double linY = ayRaw - aAhrs.gy * gMag0;
        double linZ = azRaw - aAhrs.gz * gMag0;

        // Normal impulse lift-to-reset check
        double aMag = Math.sqrt(axRaw * axRaw + ayRaw * ayRaw + azRaw * azRaw);
        double normalImp = Math.abs(linX * aAhrs.gx + linY * aAhrs.gy + linZ * aAhrs.gz);
        double magDev = Math.abs(aMag - gMag0);
        if (normalImp > 1.3 || magDev > 2.2) {
            aLiftTimerS += dt;
            aLandTimerS = 0.0;
            if (aLiftTimerS >= 0.08) {
                aLifted = true;
                aVelX = 0; aVelY = 0; aAccDx = 0; aAccDy = 0;
                aPrevAx = 0; aPrevAy = 0;
            }
        } else {
            aLiftTimerS = 0.0;
            if (aLifted) {
                long nowMs = SystemClock.elapsedRealtime();
                boolean gyroFresh = (aLastGyroTsNs > 0 && Math.abs(tsNs - aLastGyroTsNs) < 250_000_000L)
                        || (aLastGyroMs > 0 && nowMs >= aLastGyroMs && (nowMs - aLastGyroMs) < 250L);
                if (magDev < 0.45 && gyroFresh && aLastGyroMag < 0.15) {
                    aLandTimerS += dt;
                    if (aLandTimerS >= 0.11) {
                        aLifted = false;
                        aLandTimerS = 0.0;
                        aWinIdx = 0; aWinCount = 0;
                        aAhrs.setGravity(axRaw / Math.max(2.0, aMag), ayRaw / Math.max(2.0, aMag), azRaw / Math.max(2.0, aMag));
                        aAhrs.clearPrevGyro();
                        buildTangentBasis(aAhrs.gx, aAhrs.gy, aAhrs.gz);
                        aEuroX.reset(); aEuroY.reset();
                        aEuroX.filter(0.0, 0.01); aEuroY.filter(0.0, 0.01);
                    }
                } else {
                    aLandTimerS = 0.0;
                }
            }
        }
        if (aLifted) {
            emitTelemetry("位移飞鼠 · 抬起重置中", "放下静止后恢复", true, 0, 0, false);
            return;
        }

        // Sliding window stationary check (rest anchoring) — decoupled from hMag to prevent AHRS/ZUPT deadlock
        aWinX[aWinIdx] = axRaw; aWinY[aWinIdx] = ayRaw; aWinZ[aWinIdx] = azRaw;
        aWinIdx = (aWinIdx + 1) % ACCEL_WIN_LEN;
        if (aWinCount < ACCEL_WIN_LEN) aWinCount++;

        long nowMsAnchor = SystemClock.elapsedRealtime();
        boolean aGyroFresh = (aLastGyroTsNs > 0 && Math.abs(tsNs - aLastGyroTsNs) < 250_000_000L)
                || (aLastGyroMs > 0 && nowMsAnchor >= aLastGyroMs && (nowMsAnchor - aLastGyroMs) < 250L);
        if (aWinCount >= ACCEL_WIN_LEN && aGyroFresh && aLastGyroMag < 0.15) {
            double sX = 0, sY = 0, sZ = 0;
            for (int i = 0; i < ACCEL_WIN_LEN; i++) {
                sX += aWinX[i]; sY += aWinY[i]; sZ += aWinZ[i];
            }
            double invN = 1.0 / ACCEL_WIN_LEN;
            double invB = 1.0 / (ACCEL_WIN_LEN - 1);
            double meanX = sX * invN, meanY = sY * invN, meanZ = sZ * invN;
            double sqX = 0, sqY = 0, sqZ = 0;
            for (int i = 0; i < ACCEL_WIN_LEN; i++) {
                double dxW = aWinX[i] - meanX, dyW = aWinY[i] - meanY, dzW = aWinZ[i] - meanZ;
                sqX += dxW * dxW; sqY += dyW * dyW; sqZ += dzW * dzW;
            }
            double stdX = Math.sqrt(sqX * invB);
            double stdY = Math.sqrt(sqY * invB);
            double stdZ = Math.sqrt(sqZ * invB);
            double maxStd = Math.max(stdX, Math.max(stdY, stdZ));
            if (maxStd < 0.14 && magDev < 0.55) {
                aAhrs.fuseAccel(axRaw, ayRaw, azRaw, gMag0, aGyroFresh ? aLastGyroMag : 9.9, dt, true, 0.55, 0.25, 0.35, 0.45);
                if (aGyroFresh && aLastGyroMag < 0.04) {
                    double alphaB = 1.0 - Math.exp(-dt / 2.5);
                    aGyroBiasX = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroBiasX + alphaB * (aLastGyroRawX - aGyroBiasX)));
                    aGyroBiasY = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroBiasY + alphaB * (aLastGyroRawY - aGyroBiasY)));
                    aGyroBiasZ = Math.max(-MAX_GYRO_BIAS_RAD, Math.min(MAX_GYRO_BIAS_RAD, aGyroBiasZ + alphaB * (aLastGyroRawZ - aGyroBiasZ)));
                    if (magDev < 0.35 && aMag > 8.2 && aMag < 11.4) {
                        gMag0 += 0.002 * (aMag - gMag0);
                    }
                }
                aVelX = 0.0;
                aVelY = 0.0;
                aPrevAx = 0.0;
                aPrevAy = 0.0;
                aMoving = false;
                aAccDx = 0.0;
                aAccDy = 0.0;
                linX = axRaw - aAhrs.gx * gMag0;
                linY = ayRaw - aAhrs.gy * gMag0;
                linZ = azRaw - aAhrs.gz * gMag0;
            }
        }

        // Keep horizontal tangent basis orthogonal to current AHRS gravity every frame
        buildTangentBasis(aAhrs.gx, aAhrs.gy, aAhrs.gz);
        double hAx = linX * exX + linY * exY + linZ * exZ;
        double hAy = linX * eyX + linY * eyY + linZ * eyZ;
        if (invertAxes) {
            hAx = -hAx;
            hAy = -hAy;
        }
        if (aClickGuardS > 0.0) {
            double rawHMag = Math.sqrt(hAx * hAx + hAy * hAy);
            if (rawHMag >= 0.90) {
                aClickGuardS = 0.0;
            } else {
                aClickGuardS = Math.max(0.0, aClickGuardS - dt);
                aVelX = 0.0; aVelY = 0.0;
                aPrevAx = 0.0; aPrevAy = 0.0;
                aMoving = false;
                aAccDx = 0.0; aAccDy = 0.0;
                emitTelemetry("位移飞鼠 · 点击防抖锁定", "点击稳像 · " + currentHz + "Hz", true, 0, 0, false);
                return;
            }
        }
        double fAx = aEuroX.filter(hAx, dt);
        double fAy = aEuroY.filter(hAy, dt);
        double hMag = Math.sqrt(fAx * fAx + fAy * fAy);

        // Push-and-brake impulse integration with dual-threshold hysteresis & zero-crossing clamp
        double wakeGate = 0.24;
        double sustainGate = 0.16;
        if (!aMoving) {
            if (hMag > wakeGate) {
                aMoving = true;
                aQuietTimerS = 0.0;
            }
        } else if (hMag > sustainGate) {
            aQuietTimerS = 0.0;
        }
        double activeGate = aMoving ? sustainGate : wakeGate;
        if (aMoving && hMag > activeGate) {
            aQuietTimerS = 0.0;
            double eff = (hMag - activeGate) / hMag;
            double ix = fAx * eff;
            double iy = -fAy * eff;
            double newVx = aVelX + 0.5 * (aPrevAx + ix) * dt;
            double newVy = aVelY + 0.5 * (aPrevAy + iy) * dt;
            // Clamp braking zero-crossings to prevent reverse rebound
            if ((aVelX > 0.0 && newVx < 0.0) || (aVelX < 0.0 && newVx > 0.0)) newVx = 0.0;
            if ((aVelY > 0.0 && newVy < 0.0) || (aVelY < 0.0 && newVy > 0.0)) newVy = 0.0;
            double vMag = Math.sqrt(newVx * newVx + newVy * newVy);
            if (vMag > ACCEL_MAX_SPEED_MPS) {
                double s = ACCEL_MAX_SPEED_MPS / vMag;
                newVx *= s;
                newVy *= s;
            }
            aVelX = newVx;
            aVelY = newVy;
            aPrevAx = ix;
            aPrevAy = iy;
        } else {
            aQuietTimerS += dt;
            aPrevAx = 0.0;
            aPrevAy = 0.0;
            if (aQuietTimerS >= 0.065) {
                aMoving = false;
                aVelX = 0.0;
                aVelY = 0.0;
                aAccDx = 0.0;
                aAccDy = 0.0;
            } else if (aQuietTimerS >= 0.030) {
                double decay = Math.exp(-dt / 0.025);
                aVelX *= decay;
                aVelY *= decay;
            }
        }

        double speed = Math.sqrt(aVelX * aVelX + aVelY * aVelY);
        int sendX = 0, sendY = 0;
        if (speed > 0.008) {
            double gain = 1400.0 * dpiScale * dt;
            double stepX = aVelX * gain;
            double stepY = aVelY * gain;
            if (aAccDx * stepX < 0.0) aAccDx = 0.0;
            if (aAccDy * stepY < 0.0) aAccDy = 0.0;
            aAccDx += stepX;
            aAccDy += stepY;
            if (!Double.isFinite(aAccDx)) aAccDx = 0.0;
            if (!Double.isFinite(aAccDy)) aAccDy = 0.0;
            long rawRoundX = Math.round(aAccDx);
            long rawRoundY = Math.round(aAccDy);
            if (rawRoundX > MAX_STEP_PX) {
                sendX = MAX_STEP_PX;
                aAccDx = 0.0;
            } else if (rawRoundX < -MAX_STEP_PX) {
                sendX = -MAX_STEP_PX;
                aAccDx = 0.0;
            } else {
                sendX = (int) rawRoundX;
                aAccDx -= sendX;
            }
            if (rawRoundY > MAX_STEP_PX) {
                sendY = MAX_STEP_PX;
                aAccDy = 0.0;
            } else if (rawRoundY < -MAX_STEP_PX) {
                sendY = -MAX_STEP_PX;
                aAccDy = 0.0;
            } else {
                sendY = (int) rawRoundY;
                aAccDy -= sendY;
            }
            if (sendX != 0 || sendY != 0) {
                pendingEmitDx = sendX;
                pendingEmitDy = sendY;
            }
        }

        if (shouldEmitTelemetry(false)) {
            emitTelemetry(
                    "位移飞鼠 · 桌面追踪中",
                    String.format(java.util.Locale.US, "Vx %.2f · Vy %.2f · %dHz", aVelX, aVelY, currentHz),
                    true, sendX, sendY, false);
        }
    }

    private void buildTangentBasis(double ux, double uy, double uz) {
        // Continuous Gram-Schmidt projection of previous tangent X axis onto plane orthogonal to gravity u
        double dotPrev = aPrevExX * ux + aPrevExY * uy + aPrevExZ * uz;
        exX = aPrevExX - dotPrev * ux;
        exY = aPrevExY - dotPrev * uy;
        exZ = aPrevExZ - dotPrev * uz;
        double lx = Math.sqrt(exX * exX + exY * exY + exZ * exZ);
        if (lx < 1e-4) {
            if (Math.abs(ux) < 0.9) {
                exX = 1.0 - ux * ux;
                exY = -ux * uy;
                exZ = -ux * uz;
            } else {
                exX = -uy * ux;
                exY = 1.0 - uy * uy;
                exZ = -uy * uz;
            }
            lx = Math.sqrt(exX * exX + exY * exY + exZ * exZ);
        }
        if (lx > 1e-6) {
            exX /= lx; exY /= lx; exZ /= lx;
        } else {
            exX = 1; exY = 0; exZ = 0;
        }
        aPrevExX = exX; aPrevExY = exY; aPrevExZ = exZ;
        // ey = u x ex
        eyX = uy * exZ - uz * exY;
        eyY = uz * exX - ux * exZ;
        eyZ = ux * exY - uy * exX;
        double ly = Math.sqrt(eyX * eyX + eyY * eyY + eyZ * eyZ);
        if (ly > 1e-6) {
            eyX /= ly; eyY /= ly; eyZ /= ly;
        }
    }

    private void updateHz() {
        long now = SystemClock.elapsedRealtime();
        sampleCount++;
        if (now < hzWindowStartMs) {
            hzWindowStartMs = now;
            sampleCount = 1;
        } else if (now - hzWindowStartMs >= 1000L) {
            currentHz = (int) Math.round((sampleCount * 1000.0) / Math.max(1L, now - hzWindowStartMs));
            sampleCount = 0;
            hzWindowStartMs = now;
        }
    }

    private boolean shouldEmitTelemetry(boolean force) {
        if (listener == null) return false;
        if (force) return true;
        long now = SystemClock.elapsedRealtime();
        return lastTelemetryMs == 0L || now < lastTelemetryMs || (now - lastTelemetryMs) >= 120L;
    }

    private void emitTelemetry(String statusText, String metricText, boolean trackingOk, int dx, int dy, boolean force) {
        if (!shouldEmitTelemetry(force)) return;
        lastTelemetryMs = SystemClock.elapsedRealtime();
        try {
            JSONObject obj = new JSONObject();
            obj.put("running", running);
            obj.put("calibrating", "gyro".equals(engine) ? gCalibrating : aCalibrating);
            obj.put("hz", currentHz);
            obj.put("statusText", statusText);
            obj.put("metricText", metricText);
            obj.put("trackingOk", trackingOk);
            obj.put("lastDx", dx);
            obj.put("lastDy", dy);
            final String json = obj.toString();
            mainHandler.post(() -> listener.onTelemetry(json));
        } catch (Exception ignored) {
        }
    }
}
