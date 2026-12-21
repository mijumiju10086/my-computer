# 星连 PivotLink

华为纯血鸿蒙（HarmonyOS NEXT）↔ 非华为电脑（Windows / macOS / Linux）零账号、纯局域网跨生态互联套件。

## 目录结构

- `harmony/`：纯血鸿蒙 ArkTS / ArkUI 工程（API 12+，已通过 DevEco `hvigorw` 实机编译）
  - **默认标准模式（可直接上架华为应用市场）**：UDP 19811 局域网自动发现、6 位一次性 PIN 配对、流式二进制文件收发（无 3MB 上限、无 base64 膨胀）、电脑→手机自动写剪贴板、手机→电脑 `PasteButton` 零弹窗一键推送、响铃查找、`DATA_TRANSFER` 合规后台保活。
  - **极客增强模式（默认关闭，自选无线调试 / 星枢）**：预留 `/api/media/list` 接口，可配合实机验证通过的 `mediatool` 实现无线相册/截屏增量同步与 `uinput` 键鼠反控。
- `desktop/`：跨平台桌面端（Python 3.10+ 零第三方依赖，自动绕过系统代理 `NO_PROXY` 直连）
  - `lan_client.py`：UDP 发现、PIN 配对、流式大文件上传/下载、剪贴板、响铃协议客户端
  - `clipboard_bridge.py`：Windows / macOS / Linux 跨平台剪贴板监听与防回环写入
  - `server.py` + `ui/index.html`：OLED 纯黑极简桌面端 Web UI（`http://127.0.0.1:19800`）
  - `tests/test_pivotlink.py`：端到端自动化集成测试套件

## 快速开始

1. **电脑端**：直接双击根目录的 `启动星连.bat`（macOS / Linux 运行 `python3 desktop/server.py` 后打开 `http://127.0.0.1:19800`）。
2. **鸿蒙端**：用 DevEco Studio 打开 `harmony/` 目录，配置你的开发者签名后点击运行安装到手机（无签名命令行构建可执行 `powershell -ExecutionPolicy Bypass -File harmony\build.ps1`）。
3. **配对**：手机和电脑连同一 Wi-Fi 或手机热点 → 电脑点「扫描局域网」→ 输入手机屏幕上的 6 位配对码即可开始使用。
