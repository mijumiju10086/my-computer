import Foundation
import CoreMotion
import UIKit

/// Native CoreMotion fly-mouse engine for iPhone ONLY.
/// Hard redline: strictly disabled on iPad (and all non-phone idioms).
final class FlyMouseEngine {
    private let motion = CMMotionManager()
    private let queue: OperationQueue = {
        let q = OperationQueue()
        q.name = "com.pivotlink.ios.flymouse"
        q.maxConcurrentOperationCount = 1
        q.qualityOfService = .userInteractive
        return q
    }()

    private var running = false
    private var paused = false
    private var engineMode = "gyro"
    private var dpiScale: Double = 1.0
    private var invertAxes = false
    private var biasZ: Double = 0.0
    private var biasX: Double = 0.0
    private var calibSamples = 0
    private var calibSumZ: Double = 0.0
    private var calibSumX: Double = 0.0
    private var clickDampUntil: TimeInterval = 0
    private var lastSampleTs: TimeInterval = 0
    private var accDx: Double = 0.0
    private var accDy: Double = 0.0
    private var hzCount = 0
    private var lastTelemetryTs: TimeInterval = 0

    var onDelta: ((Int, Int) -> Void)?
    var onTelemetry: ((String, String) -> Void)?

    static var isPhoneDevice: Bool {
        UIDevice.current.userInterfaceIdiom == .phone
    }

    var isAvailable: Bool {
        guard Self.isPhoneDevice else { return false }
        return motion.isDeviceMotionAvailable || motion.isGyroAvailable || motion.isAccelerometerAvailable
    }

    func setDpi(_ value: Double) {
        dpiScale = max(0.3, min(3.5, value))
    }

    func setInvertAxes(_ invert: Bool) {
        invertAxes = invert
    }

    func setPaused(_ value: Bool) {
        paused = value
        if !value {
            accDx = 0
            accDy = 0
            lastSampleTs = 0
        }
    }

    func notifyClickImpulse() {
        clickDampUntil = CACurrentMediaTime() + 0.09
    }

    func recalibrate() {
        calibSamples = 0
        calibSumZ = 0
        calibSumX = 0
        accDx = 0
        accDy = 0
        onTelemetry?("正在校准零偏，请保持握持静止…", "校准中")
    }

    /// Returns empty string on success, or a localized error string on failure.
    func start(mode: String) -> String {
        guard Self.isPhoneDevice else {
            return "飞鼠功能仅支持 iPhone，iPad 不可用"
        }
        guard isAvailable else {
            return "当前设备缺少陀螺仪/运动传感器"
        }
        stop()
        engineMode = (mode == "accel") ? "accel" : "gyro"
        running = true
        lastSampleTs = 0
        accDx = 0
        accDy = 0
        hzCount = 0
        lastTelemetryTs = CACurrentMediaTime()
        recalibrate()

        let interval = 1.0 / 90.0
        if motion.isDeviceMotionAvailable {
            motion.deviceMotionUpdateInterval = interval
            motion.startDeviceMotionUpdates(to: queue) { [weak self] dm, _ in
                guard let self = self, self.running, let dm = dm else { return }
                let now = CACurrentMediaTime()
                let rx = self.engineMode == "accel" ? dm.userAcceleration.y * 2.2 : dm.rotationRate.x
                let rz = self.engineMode == "accel" ? -dm.userAcceleration.x * 2.2 : dm.rotationRate.z
                self.processSample(rx: rx, rz: rz, now: now)
            }
            return ""
        }
        if motion.isGyroAvailable {
            motion.gyroUpdateInterval = interval
            motion.startGyroUpdates(to: queue) { [weak self] gd, _ in
                guard let self = self, self.running, let gd = gd else { return }
                self.processSample(rx: gd.rotationRate.x, rz: gd.rotationRate.z, now: CACurrentMediaTime())
            }
            return ""
        }
        running = false
        return "当前设备不支持原生飞鼠传感器"
    }

    func stop() {
        running = false
        if motion.isDeviceMotionActive { motion.stopDeviceMotionUpdates() }
        if motion.isGyroActive { motion.stopGyroUpdates() }
        if motion.isAccelerometerActive { motion.stopAccelerometerUpdates() }
        accDx = 0
        accDy = 0
    }

    private func processSample(rx: Double, rz: Double, now: TimeInterval) {
        if paused {
            lastSampleTs = now
            return
        }
        if calibSamples < 25 {
            calibSumX += rx
            calibSumZ += rz
            calibSamples += 1
            if calibSamples == 25 {
                biasX = calibSumX / 25.0
                biasZ = calibSumZ / 25.0
                onTelemetry?("飞鼠追踪中（iPhone · 测试）", "就绪")
            }
            lastSampleTs = now
            return
        }
        let dt = lastSampleTs > 0 ? min(0.05, max(0.002, now - lastSampleTs)) : (1.0 / 90.0)
        lastSampleTs = now
        hzCount += 1

        var gx = -(rz - biasZ)
        var gy = -(rx - biasX)
        if invertAxes {
            gx = -gx
            gy = -gy
        }
        let deadzone = 0.035
        if abs(gx) < deadzone { gx = 0 }
        if abs(gy) < deadzone { gy = 0 }

        let damp = (now < clickDampUntil) ? 0.25 : 1.0
        let gain = 680.0 * dpiScale * damp
        accDx += gx * dt * gain
        accDy += gy * dt * gain

        let ix = Int(accDx.rounded(.towardZero))
        let iy = Int(accDy.rounded(.towardZero))
        if ix != 0 || iy != 0 {
            accDx -= Double(ix)
            accDy -= Double(iy)
            let clampedX = max(-120, min(120, ix))
            let clampedY = max(-120, min(120, iy))
            onDelta?(clampedX, clampedY)
        }

        if now - lastTelemetryTs >= 1.0 {
            let hz = Int((Double(hzCount) / max(0.1, now - lastTelemetryTs)).rounded())
            hzCount = 0
            lastTelemetryTs = now
            onTelemetry?("飞鼠追踪中（iPhone · 测试）", "\(hz)Hz")
        }
    }
}
