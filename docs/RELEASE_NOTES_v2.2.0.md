# My Computer v2.2.0 发布说明（Release Notes）

**发布版本**：`v2.2.0`  
**构建日期**：2026-12-23  
**定位**：零账号、零云端、纯局域网 / USB / 蓝牙直连跨设备互联工具（Windows + Android 平板 + HarmonyOS 手机）

## 主要更新

1. **平板低延迟投屏与镜像/扩展屏增强**
   - 自适应帧率与静止画面跳帧，降低无线投屏延迟与带宽占用。
   - 镜像屏快捷键栏、内联文本输入、自适应/铺满切换（含 `fit-cover` 触控坐标裁剪偏移补偿）、隐藏栏悬浮球与虚拟鼠标拖拽锁安全释放。
   - 扩展屏与虚拟显示器检测增加 20 秒 TTL 缓存（支持 `?refresh=1` 强制刷新）；投屏流限制并发上限（`MAX_STREAM_CLIENTS = 3`）并自动替换同设备旧流。
2. **界面重构与交互安全**
   - 桌面端与平板端第一屏聚焦连接状态、常用功能与同步开关，低频/极客功能折叠收纳。
   - 鸿蒙手机端「电脑设备管理」页面新增「本机 6 位配对码」展示与刷新按钮（`phoneLocalPinCode` / `phoneRefreshPinBtn`），供电脑端配对本机使用，不写入日志或网络明文外泄。
   - 危险操作全量二次确认：响铃/震动查找、电脑端移除平板信任、平板端移除本机信任、电脑端删除手机共享文件、Android 系统分享文件上传前原生弹窗确认文件名与大小。
3. **安全加固**
   - **TLS 证书指纹按主机固定**：`setPinnedFingerprintForHost(host, fp)` 绑定配对主机 IP，拒绝指纹不匹配与静默 TOFU 覆盖。
   - **最小权限与电脑端解绑**：新增电脑端 `POST /api/tablet/revoke`（仅本机回环 + 本地鉴权令牌）；平板端 `/api/devices/revoke`、`/api/peers/revoke`、`/api/devices/rename` 仅允许操作本机，越权返回 HTTP 403。
   - **传输与存储边界**：移除 `tablet_pin.txt` 磁盘明文写入；收紧 CORS 仅放行 `null` / 本机 / RFC1918 来源；Android `network_security_config.xml` 允许系统层局域网明文 HTTP（仅用于内网发现、首次 6 位配对码握手及携带短期 ticket 的 WebView MJPEG 画面流 `19801`，因 Android XML 不支持内网网段通配），配合 `MIXED_CONTENT_COMPATIBILITY_MODE` 与应用层严格 RFC1918/回环校验；配对后鉴权 API 与文件上传走 TLS `19802` + 按主机指纹固定校验（Android 端文件上传走原生 `AndroidBridge.uploadFilesNative` → `openDirectConnection`），禁止静默明文降级。
   - **卸载清理**：Windows 卸载器检测到 5 条 My Computer 防火墙规则存在时，使用单次合并 `Verb = "runas"` 提权清理（含 `p.HasExited` 15 秒超时与 `p.ExitCode != 0` 检查；非静默模式弹窗提示，静默模式写入 stderr 并返回非零退出码 `2`），并提供可选复选框清理 `%LOCALAPPDATA%\MyComputer\edge_profile` 缓存目录。
   - **审计与并发安全**：桌面端 `server.py` 将 `tablet_server.ON_AUDIT_EVENT` 绑定至 `STATE.log` 记录 `display_mode` 与 `usb` 操作；`/api/screen/stream` 429 响应移出 `_ACTIVE_STREAMS_LOCK`；`list_monitors` 3s 缓存补齐线程锁。
4. **隐私与合规**
   - `docs/隐私政策.md` 与 `docs/privacy.html` 同步升级至 v2.0（对应应用 2.2.0），覆盖 HarmonyOS、Android（`com.pivotlink.tablet` 8 项实际清单权限）与 Windows 三端本地数据流及局域网明文边界说明。

## Windows 未签名程序与校验说明

- 本版本 Windows 可执行文件（`My Computer.exe`、`MyComputer-Setup-v2.2.0-win64.exe`）**未使用商业 EV 代码签名证书签名**，首次运行时 Windows Defender SmartScreen 可能会提示「未知发布者」。
- 运行前请务必在 PowerShell 中核对下载产物的 SHA-256 校验值与下方发布哈希完全一致：

```powershell
Get-FileHash -Algorithm SHA256 .\MyComputer-Setup-v2.2.0-win64.exe
Get-FileHash -Algorithm SHA256 .\MyComputer-v2.2.0-win64.zip
Get-FileHash -Algorithm SHA256 .\MyComputerTablet.apk
```

- **Android APK 签名证书 SHA-256 指纹（v2/v3）**：
  `c19d31d882cb42f0bf8ceef511eeaa3c6fbb5f03abae0e04b3e9853e7b0e6c0d`

## 产物 SHA-256 校验清单（最终构建）

| 产物文件 | 大小（字节） | SHA-256 |
| --- | ---: | --- |
| `dist/MyComputer-Setup-v2.2.0-win64.exe` | 9572864 | `75edee69933b0cdc54052e65083d51448ce47c8ee815b930b59cf96f8ee7dfe9` |
| `dist/MyComputer-v2.2.0-win64.zip` | 9462848 | `a9c21f1ed0575bf592c7000ad5915ed5200c73ab83c59c9acb71aa07a203e4a8` |
| `My Computer.exe` | 103936 | `4ddcaedb62955b0afe3b59ca1e336d136be94854c0a5d54ffa985d0448f98d7b` |
| `android_tablet/build/MyComputerTablet.apk` | 287351 | `26a167bf28dac7bea3c87b40718df93433f5ad6f4c88039f28b0e5f4d58a82c6` |
| `desktop/ui/MyComputerTablet.apk` | 287351 | `26a167bf28dac7bea3c87b40718df93433f5ad6f4c88039f28b0e5f4d58a82c6` |
| `harmony/entry/build/default/outputs/default/entry-default-signed.hap`（调试签名 `com.pivotlink.harmony`） | 1253038 | `ee7299017b70b4bcf8e3eb6b8665a6b209ceb313acef224b36950ccf8089039a` |
