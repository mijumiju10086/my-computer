import { backgroundTaskManager } from '@kit.BackgroundTasksKit';
import { wantAgent, WantAgent } from '@kit.AbilityKit';
import { common } from '@kit.AbilityKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'PivotLinkBG';

/**
 * AppGallery-compliant background continuous task (DATA_TRANSFER) for keeping LAN file & clipboard socket alive.
 */
export class KeepAliveManager {
  private active: boolean = false;
  private startPromise: Promise<boolean> | null = null;
  private stopRequested: boolean = false;
  private generation: number = 0;
  private cancelHooked: boolean = false;
  private suspendDelayId: number = -1;
  private onStateChange: ((active: boolean) => void) | null = null;

  public setOnStateChange(cb: (active: boolean) => void): void {
    this.onStateChange = cb;
  }

  public isActive(): boolean {
    return this.active;
  }

  private setActive(v: boolean): void {
    this.active = v;
    if (this.onStateChange) {
      try {
        this.onStateChange(v);
      } catch (_e) {
      }
    }
  }

  public async start(context: common.UIAbilityContext): Promise<boolean> {
    if (this.active && !this.stopRequested) {
      return true;
    }
    if (this.startPromise && !this.stopRequested) {
      return await this.startPromise;
    }
    const myGen: number = ++this.generation;
    this.stopRequested = false;
    if (this.startPromise) {
      try {
        await this.startPromise;
      } catch (_e) {
      }
      if (this.stopRequested || myGen !== this.generation) {
        return false;
      }
      if (this.active) {
        return true;
      }
    }
    const task: Promise<boolean> = this.doStart(context, myGen);
    this.startPromise = task;
    try {
      return await task;
    } finally {
      if (this.startPromise === task) {
        this.startPromise = null;
      }
    }
  }

  private async doStart(context: common.UIAbilityContext, myGen: number): Promise<boolean> {
    try {
      const info: wantAgent.WantAgentInfo = {
        wants: [
          {
            bundleName: context.abilityInfo.bundleName,
            abilityName: context.abilityInfo.name
          }
        ],
        actionType: wantAgent.OperationType.START_ABILITY,
        requestCode: 19810,
        actionFlags: [wantAgent.WantAgentFlags.UPDATE_PRESENT_FLAG]
      };
      const agent: WantAgent = await wantAgent.getWantAgent(info);
      if (this.stopRequested || myGen !== this.generation) {
        return false;
      }
      let started: boolean = false;
      try {
        const modes: string[] = ['dataTransfer', 'bluetoothInteraction'];
        await backgroundTaskManager.startBackgroundRunning(context, modes, agent);
        started = true;
      } catch (_multiErr) {
        await backgroundTaskManager.startBackgroundRunning(
          context,
          backgroundTaskManager.BackgroundMode.DATA_TRANSFER,
          agent
        );
        started = true;
      }
      if (started) {
        if (this.stopRequested || myGen !== this.generation) {
          try {
            await backgroundTaskManager.stopBackgroundRunning(context);
          } catch (_se) {
          }
          this.setActive(false);
          return false;
        }
        this.setActive(true);
        if (!this.cancelHooked) {
          try {
            backgroundTaskManager.on('continuousTaskCancel', () => {
              this.setActive(false);
              hilog.warn(DOMAIN, TAG, 'background continuous task cancelled by system');
            });
            this.cancelHooked = true;
          } catch (_cbErr) {
          }
        }
        hilog.info(DOMAIN, TAG, 'background continuous task started');
      }
      return started;
    } catch (err) {
      this.setActive(false);
      hilog.warn(DOMAIN, TAG, 'startBackgroundRunning failed: %{public}s', String(err));
      return false;
    }
  }

  public async ensureActive(context: common.UIAbilityContext): Promise<boolean> {
    this.cancelShortDelay();
    if (this.active) {
      return true;
    }
    return await this.start(context);
  }

  public requestShortDelay(): void {
    if (this.suspendDelayId >= 0) {
      return;
    }
    try {
      const delayInfo: backgroundTaskManager.DelaySuspendInfo = backgroundTaskManager.requestSuspendDelay(
        'MyComputerKeepAlive',
        () => {
          this.cancelShortDelay();
        }
      );
      this.suspendDelayId = delayInfo.requestId;
      hilog.info(DOMAIN, TAG, 'suspendDelay acquired id=%{public}d', this.suspendDelayId);
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'requestSuspendDelay failed: %{public}s', String(err));
    }
  }

  public cancelShortDelay(): void {
    if (this.suspendDelayId < 0) {
      return;
    }
    const id: number = this.suspendDelayId;
    this.suspendDelayId = -1;
    try {
      backgroundTaskManager.cancelSuspendDelay(id);
    } catch (_e) {
    }
  }

  public async stop(context: common.UIAbilityContext): Promise<void> {
    this.generation++;
    this.stopRequested = true;
    this.cancelShortDelay();
    if (!this.active && !this.startPromise) {
      return;
    }
    try {
      await backgroundTaskManager.stopBackgroundRunning(context);
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'stopBackgroundRunning error: %{public}s', String(err));
    }
    this.setActive(false);
  }
}
