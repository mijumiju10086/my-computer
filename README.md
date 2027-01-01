# My Computer

Windows 11 电脑 ↔ HarmonyOS NEXT 手机 / 鸿蒙平板 ↔ Android 手机 / Android 平板 ↔ 网页版，100% 独立、零账号、纯局域网/USB 跨生态互联套件。各端功能保持一致（鸿蒙不支持的系统级功能除外）。

- **官方网站与下载**：[https://mijumiju10086.github.io/my-computer/](https://mijumiju10086.github.io/my-computer/)
- **最新版本**：[Release v2.2.4](https://github.com/mijumiju10086/my-computer/releases/tag/v2.2.4)

## 实机界面预览

| Windows 11 桌面控制台 | 平板 / 网页控制端 | 手机紧凑端 |
| :---: | :---: | :---: |
| ![Windows 控制台](docs/screenshots/windows-console.png) | ![平板与网页端](docs/screenshots/web-tablet.png) | ![手机紧凑端](docs/screenshots/mobile-compact.png) |

## 核心特性

- **零门槛配对**：电脑自动生成 6 位一次性配对码与离线矢量二维码，支持 UDP `19812` 自动发现电脑，无需手动查 IP 或配置代理。
- **低延迟跨端操控**：平板/手机横屏触控板、全键盘、滚轮反控电脑（内置防粘键看门狗）；桌面端可选边缘滑入键鼠共享。
- **双向文件与剪贴板互通**：流式二进制大文件直传、UTF-16LE 无乱码双向剪贴板，内置「隐私暂停剪贴板 5 分钟」一键开关。
- **投屏零音频与双模查找**：电脑投屏/镜像全程零音频采集与传输；查找手机支持「静音震动」与「响铃+震动」双模式自由切换。
- **纯本地隐私与标准数据目录**：零云端、零遥测，运行数据统一存放于 `%LOCALAPPDATA%\MyComputer`（支持 `MYCOMPUTER_DATA_DIR` 覆盖），程序目录可只读部署。

## 目录结构

- `My Computer.exe` / `desktop/MyComputerTray.cs`：Windows 系统托盘启动器（自动探测随包 `runtime\pythonw.exe` 或系统 Python 3.10+）
- `desktop/`：跨平台桌面端（Python 3.10+ 零第三方依赖，自动绕过系统代理直连）
  - `server.py` + `ui/index.html`：桌面端控制台（`http://127.0.0.1:19800`）
  - `win_net_utils.py` / `tls_cert.py` / `lan_client.py`：Windows 系统工具与 UDP `proto=2` HMAC-SHA256 发现验签、自签名 TLS 证书（fail-closed ACL 与原子替换）及无代理局域网客户端
  - `tablet_server.py` + `ui/tablet.html`：跨端伴侣服务（端口 `19801`，统一承接平板操控、文件双向互传与配对）
  - `tests/`：端到端、安全行为测试、静态红线与 AST 符号检查自动化测试套件
- `android_tablet/`：Android 手机 / 平板原生 WebView 壳 + 单线程 HTTP/1.1 指令通道（`com.pivotlink.tablet`）；位移/空中飞鼠（测试）仅安卓手机端提供，安卓平板端无飞鼠入口
- `harmony/`：HarmonyOS NEXT ArkTS / ArkUI 工程（API 12+，服务端口 `19810` / 控制通道 `19813`）；位移/空中飞鼠（测试）仅鸿蒙手机端提供，鸿蒙平板与鸿蒙电脑（2in1）无飞鼠入口（当前无独立鸿蒙电脑安装包）
- `scripts/build_release.ps1`：一键同步前端、重编托盘 exe、运行全量测试并打包绿色版发布压缩包

## 快速开始

1. **电脑端**：双击 `My Computer.exe`（或运行 `python desktop/server.py`），自动打开本地控制台，在「概览与秒传」页查看 6 位配对码与配对二维码。如遇 Windows 防火墙拦截，直接点击页内「允许设备连接」一键放行。
2. **手机端 / 平板端**：与电脑连接同一 Wi-Fi 或个人热点 → 自动发现电脑 → 输入 6 位配对码（或扫码直连）即可完成配对并自动记住设备。

## 构建与自检

```powershell
# 运行全量自动化测试与 AST 静态门禁（与 CI 一致）
python -m unittest discover -s desktop/tests -p "test_*.py" -v

# 一键同步资源、重编 My Computer.exe、执行测试并生成绿色发布包
powershell -ExecutionPolicy Bypass -File scripts/build_release.ps1
```
