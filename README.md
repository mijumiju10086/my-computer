# My Computer (PivotLink)

Windows 11 电脑 ↔ HarmonyOS NEXT 手机 ↔ Android 平板，100% 独立、零账号、纯局域网/USB 跨生态互联套件。

## 目录结构

- `harmony/`：纯血鸿蒙 ArkTS / ArkUI 手机端工程（API 12+，服务端口 `19810` / 控制通道 `19813`）
  - **核心能力**：电脑出码 6 位一次性 PIN 配对、横屏触控板与全键盘反控电脑、流式二进制文件收发、剪贴板互通、仅震动查找设备（绝对静音无外放）、`DATA_TRANSFER` 后台保活。
  - **极客增强模式（默认关闭，自选 USB / 无线调试）**：支持本地 `mediatool` 无线相册增量同步与 `uinput` 反向键鼠共享。
- `android_tablet/`：Android 平板原生 WebView 壳 + 单线程 HTTP/1.1 原生指令通道（`com.pivotlink.tablet`）
- `desktop/`：跨平台桌面端（Python 3.10+ 零第三方依赖，自动绕过系统代理直连）
  - `server.py` + `ui/index.html`：桌面端控制台（`http://127.0.0.1:19800`）
  - `tablet_server.py` + `ui/tablet.html`：跨端伴侣服务（端口 `19801`，统一承接平板操控、文件双向互传与手机/平板配对）
  - `pc_control.py` / `pc_to_phone_input.py` / `clipboard_bridge.py` / `lan_client.py` / `geek_bridge.py`
  - `tests/test_pivotlink.py`：端到端与静态红线自动化测试套件

## 快速开始

1. **电脑端**：运行 `python desktop/server.py` 后打开 `http://127.0.0.1:19800`，在「概览与秒传」页查看当前 6 位配对码与本机局域网地址（端口 `19801`）。
2. **手机端 / 平板端**：与电脑连接同一 Wi-Fi 或手机热点 → 点击右上角「添加电脑」→ 输入电脑 IP 与 6 位配对码即可完成配对并自动记忆上次设备。
