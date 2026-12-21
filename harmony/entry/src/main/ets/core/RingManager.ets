import { audio } from '@kit.AudioKit';
import { vibrator } from '@kit.SensorServiceKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkRing';
const SAMPLE_RATE: number = 48000;

/**
 * Find-My-Phone alert controller.
 * - Normal mode (silent=false): loud STREAM_USAGE_ALARM radar chime + alarm vibration.
 * - Silent/library mode (silent=true): vibration only, zero audio output.
 */
export class RingManager {
  private ringing: boolean = false;
  private silentMode: boolean = false;
  private ringGen: number = 0;
  private timerId: number = -1;
  private renderer: audio.AudioRenderer | null = null;
  private sampleIndex: number = 0;
  private onStateChange?: (ringing: boolean, silent: boolean) => void;

  public setListener(cb: (ringing: boolean, silent: boolean) => void): void {
    this.onStateChange = cb;
  }

  public isRinging(): boolean {
    return this.ringing;
  }

  public startRing(durationSec: number = 25, silent: boolean = false): void {
    if (this.ringing) {
      this.stopRing();
    }
    this.ringGen += 1;
    const myGen: number = this.ringGen;
    this.ringing = true;
    this.silentMode = silent;
    this.sampleIndex = 0;
    if (this.onStateChange) {
      this.onStateChange(true, silent);
    }

    if (!silent) {
      this.startAudioAlarm(myGen);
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
    this.stopAudioAlarm();
    if (this.ringing) {
      this.ringing = false;
      this.silentMode = false;
      try {
        vibrator.stopVibrationSync();
      } catch (err) {
        hilog.warn(DOMAIN, TAG, 'stopVibrationSync ignored: %{public}s', String(err));
      }
      if (this.onStateChange) {
        this.onStateChange(false, false);
      }
    }
  }

  private async startAudioAlarm(gen: number): Promise<void> {
    this.stopAudioAlarm();
    try {
      const streamInfo: audio.AudioStreamInfo = {
        samplingRate: audio.AudioSamplingRate.SAMPLE_RATE_48000,
        channels: audio.AudioChannel.CHANNEL_1,
        sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE,
        encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW
      };
      const rendererInfo: audio.AudioRendererInfo = {
        usage: audio.StreamUsage.STREAM_USAGE_ALARM,
        rendererFlags: 0
      };
      const options: audio.AudioRendererOptions = {
        streamInfo: streamInfo,
        rendererInfo: rendererInfo
      };
      const r: audio.AudioRenderer = await audio.createAudioRenderer(options);
      if (gen !== this.ringGen || !this.ringing || this.silentMode) {
        await r.release();
        return;
      }
      this.renderer = r;
      try {
        await r.setVolume(1.0);
      } catch (_e) {
      }
      if (gen !== this.ringGen || !this.ringing || this.silentMode) {
        this.stopAudioAlarm();
        return;
      }
      r.on('writeData', (buffer: ArrayBuffer) => {
        this.fillAlarmPcm(buffer);
      });
      await r.start();
      if (gen !== this.ringGen || !this.ringing || this.silentMode) {
        this.stopAudioAlarm();
        return;
      }
      hilog.info(DOMAIN, TAG, 'AudioRenderer alarm started');
    } catch (err) {
      hilog.error(DOMAIN, TAG, 'startAudioAlarm failed: %{public}s', String(err));
    }
  }

  private stopAudioAlarm(): void {
    const r: audio.AudioRenderer | null = this.renderer;
    this.renderer = null;
    if (r !== null) {
      try {
        r.off('writeData');
      } catch (_e) {
      }
      r.stop().catch(() => {}).finally(() => {
        r.release().catch(() => {});
      });
    }
  }

  private fillAlarmPcm(buffer: ArrayBuffer): void {
    const view: Int16Array = new Int16Array(buffer);
    const cycleSamples: number = Math.floor(SAMPLE_RATE * 1.2);
    const beep1End: number = Math.floor(SAMPLE_RATE * 0.22);
    const beep2Start: number = Math.floor(SAMPLE_RATE * 0.32);
    const beep2End: number = Math.floor(SAMPLE_RATE * 0.62);

    for (let i = 0; i < view.length; i++) {
      const pos: number = this.sampleIndex % cycleSamples;
      let amp: number = 0;
      let freq1: number = 880;
      let freq2: number = 1320;

      if (pos < beep1End) {
        amp = 26000;
      } else if (pos >= beep2Start && pos < beep2End) {
        amp = 28000;
        freq1 = 1046.5;
        freq2 = 1568.0;
      }

      if (amp > 0) {
        const t: number = this.sampleIndex / SAMPLE_RATE;
        const wave: number = 0.65 * Math.sin(2 * Math.PI * freq1 * t) + 0.35 * Math.sin(2 * Math.PI * freq2 * t);
        view[i] = Math.round(amp * wave);
      } else {
        view[i] = 0;
      }
      this.sampleIndex++;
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
