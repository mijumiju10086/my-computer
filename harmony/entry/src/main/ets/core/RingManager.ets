import { vibrator } from '@kit.SensorServiceKit';
import { deviceInfo } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';
import { audio } from '@kit.AudioKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkRing';
const SAMPLE_RATE: number = 44100;

/**
 * Find-My-Device alert controller.
 * Defaults to Sound + Vibration (silent = false), with an explicit silent/vibrate-only toggle.
 * Synthesizes an offline dual-tone PCM chime via @kit.AudioKit (zero external audio assets).
 */
export class RingManager {
  private ringing: boolean = false;
  private silentMode: boolean = false;
  private defaultSilent: boolean = false;
  private ringGen: number = 0;
  private timerId: number = -1;
  private renderer: audio.AudioRenderer | null = null;
  private pcmCycle: Uint8Array = new Uint8Array(0);
  private pcmOffset: number = 0;
  private onStateChange?: (ringing: boolean, silent: boolean) => void;

  public setListener(cb: (ringing: boolean, silent: boolean) => void): void {
    this.onStateChange = cb;
  }

  public setDefaultSilent(silent: boolean): void {
    this.defaultSilent = silent;
  }

  public getDefaultSilent(): boolean {
    return this.defaultSilent;
  }

  public isRinging(): boolean {
    return this.ringing;
  }

  public isSilent(): boolean {
    return this.silentMode;
  }

  public startRing(durationSec: number = 25, silent?: boolean): void {
    if (this.ringing) {
      this.stopRing();
    }
    this.ringGen += 1;
    const myGen: number = this.ringGen;
    const useSilent: boolean = (typeof silent === 'boolean') ? silent : this.defaultSilent;
    this.silentMode = useSilent;
    this.ringing = true;
    if (this.onStateChange) {
      this.onStateChange(true, useSilent);
    }

    this.pulseVibration();
    if (!useSilent) {
      this.startAudioChime(myGen);
    }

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
    this.stopAudioChime();
    if (this.ringing) {
      this.ringing = false;
      if (String(deviceInfo.deviceType ?? '').toLowerCase() !== '2in1') {
        try {
          vibrator.stopVibrationSync();
        } catch (err) {
          hilog.warn(DOMAIN, TAG, 'stopVibrationSync ignored: %{public}s', String(err));
        }
      }
      if (this.onStateChange) {
        this.onStateChange(false, this.silentMode);
      }
    }
  }

  private buildChimeCyclePcm(): Uint8Array {
    if (this.pcmCycle.byteLength > 0) {
      return this.pcmCycle;
    }
    // 1.6s cycle at 44.1kHz mono 16-bit PCM:
    // [0..220ms] 880Hz + 1320Hz, [220..300ms] silence, [300..560ms] 1046.5Hz + 1568Hz, [560..1600ms] silence
    const totalSamples: number = Math.floor(SAMPLE_RATE * 1.6);
    const buf: ArrayBuffer = new ArrayBuffer(totalSamples * 2);
    const view: Int16Array = new Int16Array(buf);
    const twoPi: number = Math.PI * 2;
    const p1End: number = Math.floor(SAMPLE_RATE * 0.22);
    const p2Start: number = Math.floor(SAMPLE_RATE * 0.30);
    const p2End: number = Math.floor(SAMPLE_RATE * 0.56);
    const fadeSamples: number = Math.floor(SAMPLE_RATE * 0.015);

    for (let i = 0; i < totalSamples; i++) {
      let sample: number = 0;
      if (i < p1End) {
        const t: number = i / SAMPLE_RATE;
        let env: number = 1.0;
        if (i < fadeSamples) {
          env = i / fadeSamples;
        } else if (p1End - i < fadeSamples) {
          env = (p1End - i) / fadeSamples;
        }
        sample = (0.55 * Math.sin(twoPi * 880 * t) + 0.35 * Math.sin(twoPi * 1320 * t)) * env;
      } else if (i >= p2Start && i < p2End) {
        const rel: number = i - p2Start;
        const len: number = p2End - p2Start;
        const t: number = rel / SAMPLE_RATE;
        let env: number = 1.0;
        if (rel < fadeSamples) {
          env = rel / fadeSamples;
        } else if (len - rel < fadeSamples) {
          env = (len - rel) / fadeSamples;
        }
        sample = (0.55 * Math.sin(twoPi * 1046.5 * t) + 0.35 * Math.sin(twoPi * 1568 * t)) * env;
      }
      view[i] = Math.max(-32767, Math.min(32767, Math.round(sample * 24000)));
    }
    this.pcmCycle = new Uint8Array(buf);
    return this.pcmCycle;
  }

  private startAudioChime(gen: number): void {
    this.stopAudioChime();
    const pcm: Uint8Array = this.buildChimeCyclePcm();
    this.pcmOffset = 0;

    const streamInfo: audio.AudioStreamInfo = {
      samplingRate: audio.AudioSamplingRate.SAMPLE_RATE_44100,
      channels: audio.AudioChannel.CHANNEL_1,
      sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE,
      encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW
    };
    const rendererInfo: audio.AudioRendererInfo = {
      usage: audio.StreamUsage.STREAM_USAGE_RINGTONE,
      rendererFlags: 0
    };
    const options: audio.AudioRendererOptions = {
      streamInfo: streamInfo,
      rendererInfo: rendererInfo
    };

    audio.createAudioRenderer(options).then((r: audio.AudioRenderer) => {
      if (!this.ringing || gen !== this.ringGen) {
        r.release().catch(() => {});
        return;
      }
      this.renderer = r;
      r.on('writeData', (outBuf: ArrayBuffer) => {
        const dst: Uint8Array = new Uint8Array(outBuf);
        if (!this.ringing || gen !== this.ringGen || pcm.byteLength === 0) {
          dst.fill(0);
          return audio.AudioDataCallbackResult.VALID;
        }
        let pos: number = 0;
        while (pos < dst.byteLength) {
          const remain: number = pcm.byteLength - this.pcmOffset;
          const take: number = Math.min(remain, dst.byteLength - pos);
          dst.set(pcm.subarray(this.pcmOffset, this.pcmOffset + take), pos);
          pos += take;
          this.pcmOffset += take;
          if (this.pcmOffset >= pcm.byteLength) {
            this.pcmOffset = 0;
          }
        }
        return audio.AudioDataCallbackResult.VALID;
      });
      r.start().catch((err: Error) => {
        hilog.warn(DOMAIN, TAG, 'AudioRenderer start failed: %{public}s', err.message);
      });
    }).catch((err: Error) => {
      hilog.warn(DOMAIN, TAG, 'createAudioRenderer failed: %{public}s', err.message);
    });
  }

  private stopAudioChime(): void {
    const r: audio.AudioRenderer | null = this.renderer;
    this.renderer = null;
    if (r !== null) {
      try {
        r.off('writeData');
      } catch (_offErr) {
      }
      try {
        r.stop().then(() => {
          r.release().catch(() => {});
        }).catch(() => {
          r.release().catch(() => {});
        });
      } catch (_e) {
      }
    }
  }

  private pulseVibration(): void {
    if (String(deviceInfo.deviceType ?? '').toLowerCase() === '2in1') {
      return;
    }
    try {
      vibrator.startVibration(
        { type: 'time', duration: 900 },
        { usage: 'touch' }
      ).catch((err: Error) => {
        hilog.warn(DOMAIN, TAG, 'startVibration failed: %{public}s', err.message);
      });
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'pulseVibration error: %{public}s', String(err));
    }
  }
}
