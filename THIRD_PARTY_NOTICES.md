# Third-Party Notices & Bundled Binary Provenance

This repository is licensed under the MIT License (see `LICENSE`). The bundled binary assets below are tracked for offline installer reliability and cross-device display/capture interoperability.

## 1. Virtual Display Driver (MttVDD)

- **Repository path**: `desktop/vdd_bundle/VirtualDisplayDriver-x64.Driver.Only.zip`
- **Size**: `189,381` bytes
- **SHA-256**: `9238068C6288E05445381E7BFB111D71E1A554D44F5F9293D5156D181C83C066`
- **Upstream project**: [VirtualDrivers/Virtual-Display-Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver) (`x64.Driver.Only` release archive)
- **Contents**: `MttVDD.dll`, `MttVDD.cat`, `MttVDD.inf`, `vdd_settings.xml`
- **License**: See upstream repository MIT License.
- **Verification**: `desktop/vdd_manager.py` validates archive signatures, INF/DLL/XML SHA-256 hashes, and `pnputil` installation status before activating the driver.

## 2. `mc_adb_grab.dex`

- **Repository path**: `desktop/mc_adb_grab.dex`
- **Size**: `4,252` bytes
- **SHA-256**: `D1768ECA9E35843AD8CFE81ABB578B80C3493755ED0845B3839C2377D44EC9FB` (pinned in `.github/workflows/ci.yml` and desktop tests)
- **Role**: Minimal Android `app_process` screencap helper invoked over ADB when mirror streaming falls back to ADB capture.
- **Provenance Status**: Recompiled directly from the hardened Java source (`tools/mc_adb_grab/McGrab.java`, with `try/finally` cleanup and integer-overflow bounds) via `tools/mc_adb_grab/build.ps1` (JDK + Android SDK `d8` + `android-34/android.jar`). SHA-256 pinning enforces tamper detection against the checked-in binary.
- **Note**: Retain source build provenance alongside future dex updates so the artifact remains reproducibly auditable.
