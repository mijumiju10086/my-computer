import { AbilityConstant, UIAbility, Want } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';
import { deviceInfo } from '@kit.BasicServicesKit';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN: number = 0x0001;
const TAG: string = 'MyComputerAbility';

export default class EntryAbility extends UIAbility {
  private collectUri(uris: string[], raw: Object | undefined): void {
    if (raw === undefined || raw === null) {
      return;
    }
    if (Array.isArray(raw)) {
      const arr: Object[] = raw as Object[];
      for (let i = 0; i < arr.length; i++) {
        const u: string = String(arr[i] ?? '').trim();
        if (u.length > 0 && uris.indexOf(u) < 0) {
          uris.push(u);
        }
      }
    } else {
      const u: string = String(raw).trim();
      if (u.length > 0 && uris.indexOf(u) < 0) {
        uris.push(u);
      }
    }
  }

  private handleIncomingWant(want: Want | undefined): void {
    if (!want) {
      return;
    }
    const uris: string[] = [];
    if (want.uri && want.uri.length > 0) {
      this.collectUri(uris, want.uri);
    }
    try {
      const params: Record<string, Object> | undefined = want.parameters;
      if (params) {
        this.collectUri(uris, params['ability.params.stream']);
        this.collectUri(uris, params['ohos.extra.param.key.fileUri']);
        this.collectUri(uris, params['fileUri']);
      }
    } catch (_e) {
    }
    if (uris.length > 0) {
      const prevSeq: number = AppStorage.get<number>('incomingShareSeq') ?? 0;
      AppStorage.setOrCreate('incomingShareUris', uris);
      AppStorage.setOrCreate('incomingShareSeq', prevSeq + 1);
      hilog.info(DOMAIN, TAG, 'Incoming share URIs count: %{public}d', uris.length);
    }
  }

  private syncAvoidAreas(win: window.Window): void {
    try {
      const sysArea: window.AvoidArea = win.getWindowAvoidArea(window.AvoidAreaType.TYPE_SYSTEM);
      AppStorage.setOrCreate('statusBarHeightPx', sysArea.topRect.height);
    } catch (_e) {
    }
    try {
      const navArea: window.AvoidArea = win.getWindowAvoidArea(window.AvoidAreaType.TYPE_NAVIGATION_INDICATOR);
      AppStorage.setOrCreate('navBarHeightPx', navArea.bottomRect.height);
    } catch (_e) {
    }
  }

  onCreate(want: Want, _launchParam: AbilityConstant.LaunchParam): void {
    AppStorage.setOrCreate('abilityContext', this.context);
    this.handleIncomingWant(want);
    hilog.info(DOMAIN, TAG, 'My Computer EntryAbility onCreate');
  }

  onNewWant(want: Want, _launchParam: AbilityConstant.LaunchParam): void {
    this.handleIncomingWant(want);
    hilog.info(DOMAIN, TAG, 'My Computer EntryAbility onNewWant');
  }

  onForeground(): void {
    const prev: number = AppStorage.get<number>('fgResumeSeq') ?? 0;
    AppStorage.setOrCreate('fgResumeSeq', prev + 1);
  }

  onBackground(): void {
    const prev: number = AppStorage.get<number>('bgReleaseSeq') ?? 0;
    AppStorage.setOrCreate('bgReleaseSeq', prev + 1);
  }

  onWindowStageCreate(windowStage: window.WindowStage): void {
    windowStage.loadContent('pages/Index', (err) => {
      if (err.code) {
        hilog.error(DOMAIN, TAG, 'loadContent failed: %{public}s', JSON.stringify(err));
        return;
      }
      try {
        const win: window.Window = windowStage.getMainWindowSync();
        AppStorage.setOrCreate('mainWindow', win);
        win.setWindowBackgroundColor('#FCFCFD');
        const isPc2in1: boolean = String(deviceInfo.deviceType ?? '').toLowerCase() === '2in1';
        if (!isPc2in1) {
          win.setWindowLayoutFullScreen(true).catch(() => {});
          win.setWindowSystemBarProperties({
            statusBarColor: '#00000000',
            statusBarContentColor: '#16191E',
            navigationBarColor: '#00000000',
            navigationBarContentColor: '#16191E'
          }).catch(() => {});
          this.syncAvoidAreas(win);
          win.on('avoidAreaChange', () => {
            this.syncAvoidAreas(win);
          });
        }
      } catch (_e) {
      }
    });
  }
}
