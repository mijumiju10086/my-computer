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

  public isActive(): boolean {
    return this.active;
  }

  public async start(context: common.UIAbilityContext): Promise<boolean> {
    if (this.active) {
      return true;
    }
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
      await backgroundTaskManager.startBackgroundRunning(
        context,
        backgroundTaskManager.BackgroundMode.DATA_TRANSFER,
        agent
      );
      this.active = true;
      try {
        backgroundTaskManager.on('continuousTaskCancel', () => {
          this.active = false;
          hilog.warn(DOMAIN, TAG, 'DATA_TRANSFER background task cancelled by system');
        });
      } catch (_cbErr) {
      }
      hilog.info(DOMAIN, TAG, 'DATA_TRANSFER background task started');
      return true;
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'startBackgroundRunning failed: %{public}s', String(err));
      return false;
    }
  }

  public async stop(context: common.UIAbilityContext): Promise<void> {
    if (!this.active) {
      return;
    }
    try {
      await backgroundTaskManager.stopBackgroundRunning(context);
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'stopBackgroundRunning error: %{public}s', String(err));
    }
    this.active = false;
  }
}
