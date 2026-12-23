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
   - 危险操作全量二次确认：响铃/震动查找、电脑端移除平板信任、平板端移除本机信任、电脑端删除手机共享文件、Android 系统分享文件上传前原生弹窗确认文件名与大小。
3. **安全加固**
   - **TLS 证书指纹按主机固定**：`setPinnedFingerprintForHost(host, fp)` 绑定配对主机 IP，拒绝指纹不匹配与静默 TOFU 覆盖。
   - **最小权限与电脑端解绑**：新增电脑端 `POST /api/tablet/revoke`（仅本机回环 + 本地鉴权令牌）；平板端 `/api/devices/revoke`、`/api/peers/revoke`、`/api/devices/rename` 仅允许操作本机，越权返回 HTTP 403。
   - **传输与存储收敛**：移除 `tablet_pin.txt` 磁盘明文写入；收紧 CORS 仅放行 `null` / 本机 / RFC1918 来源；Android 端启用 `network_security_config` 与 `MIXED_CONTENT_NEVER_ALLOW`，移除 `ACTION_VIEW`/`BROWSABLE` 入口；移除文件上传静默 HTTPS→HTTP 明文降级。
   - **卸载清理**：Windows 卸载器自动清理 5 条 My Computer 防火墙规则，并提供可选复选框清理 `%LOCALAPPDATA%\MyComputer\edge_profile` 缓存目录。
4. **隐私与合规**
   - `docs/隐私政策.md` 升级至 v2.0（对应应用 2.2.0），覆盖 HarmonyOS、Android（`com.pivotlink.tablet`）与 Windows 三端权限与本地数据流说明。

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
| `dist/MyComputer-Setup-v2.2.0-win64.exe` | 9034752 | `1fba4ba85354a13fd12149e98c78bf6dc7847e38712e993610ed5a440c354509` |
| `dist/MyComputer-v2.2.0-win64.zip` | 8984411 | `2d003b8394cd3638b834561a72ab10f965b486908e75cc50d61b18e1fb930194` |
| `My Computer.exe` | 45568 | `8173a203d3cdc0f70bf404cdc2b25e520cc7fa55e77b58a7eb546e5e6332c6b9` |
| `android_tablet/build/MyComputerTablet.apk` | 107127 | `b5cb99990d3992c68b344baaf24ffe22361b66a17d484bd6035fc720401013f5` |
| `desktop/ui/MyComputerTablet.apk` | 107127 | `b5cb99990d3992c68b344baaf24ffe22361b66a17d484bd6035fc720401013f5` |
