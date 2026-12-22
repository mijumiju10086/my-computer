import { vibrator } from '@kit.SensorServiceKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkRing';

/**
 * Find-My-Phone alert controller (strictly silent / vibration-only for library use).
 * Never emits any audible audio output.
 */
export class RingManager {
  private ringing: boolean = false;
  private ringGen: number = 0;
  private timerId: number = -1;
  private onStateChange?: (ringing: boolean, silent: boolean) => void;

  public setListener(cb: (ringing: boolean, silent: boolean) => void): void {
    this.onStateChange = cb;
  }

  public isRinging(): boolean {
    return this.ringing;
  }

  public startRing(durationSec: number = 25, _silent: boolean = true): void {
    if (this.ringing) {
      this.stopRing();
    }
    this.ringGen += 1;
    const myGen: number = this.ringGen;
    this.ringing = true;
    if (this.onStateChange) {
      this.onStateChange(true, true);
    }

    this.pulseVibration();

    let remaining: number = Number.isFinite(durationSec) ? Math.max(3, Math.min(60, Math.floor(durationSec))) : 25;
    this.timerId = setInterval(() => {
      remaining -= 2;
      if (remaining <= 0 || !this.ringing || myGen !== this.ringGen) {
        this.stopRing();
        return;
      }
      this.pulseVibration();
    }, 2000);
  }

  public stopRing(): void {
    this.ringGen += 1;
    if (this.timerId !== -1) {
      clearInterval(this.timerId);
      this.timerId = -1;
    }
    if (this.ringing) {
      this.ringing = false;
      try {
        vibrator.stopVibrationSync();
      } catch (err) {
        hilog.warn(DOMAIN, TAG, 'stopVibrationSync ignored: %{public}s', String(err));
      }
      if (this.onStateChange) {
        this.onStateChange(false, true);
      }
    }
  }

  private pulseVibration(): void {
    try {
      // Use 'touch' / 'physicalFeedback' so vibration still works when phone is in Mute/DND (e.g. library)
      vibrator.startVibration(
        { type: 'time', duration: 900 },
        { usage: 'touch' }
      ).catch(() => {
        vibrator.startVibration(
          { type: 'preset', effectId: 'haptic.clock.timer', count: 2 },
          { usage: 'physicalFeedback' }
        ).catch(() => {
          vibrator.startVibration(
            { type: 'time', duration: 800 },
            { usage: 'unknown' }
          ).catch((err: Error) => {
            hilog.warn(DOMAIN, TAG, 'startVibration all usages failed: %{public}s', err.message);
          });
        });
      });
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'pulseVibration error: %{public}s', String(err));
    }
  }
}
