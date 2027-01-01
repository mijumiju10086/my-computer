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
- **Size**: `3,844` bytes
- **SHA-256**: `18E735D026F4E92B8B4EAAABCAF0B40E7E84C60F5EE983F2673698BAADFE777E` (pinned in `.github/workflows/ci.yml` and desktop tests)
- **Origin & Forensic Metadata**: Project-local ADB helper dex compiled for low-latency screen frame capture over USB tunnel. DEX header `dex\n035`, original source filename recorded as `McGrab.java`, compiled with `D8 8.2.2-dev` (`compilation-mode: debug`, `min-api: 1`, sha-1 `facedf41bbd28b563d1e9e09c5f72d7c5ca598d5`). Static string inspection confirms use of `android.graphics.Bitmap`, `java.nio.ByteBuffer`, and `java.lang.ProcessBuilder` only.
- **Provenance Status**: Reconstructed Java source (hardened with `try/finally` cleanup and integer-overflow bounds), build script, and token-level equivalence check are archived under `tools/mc_adb_grab/` (`McGrab.java`, `build.ps1`, `verify_equivalence.py`). **Important**: `desktop/mc_adb_grab.dex` (`SHA-256: 18E735D0...`) has **not yet been recompiled** from the hardened `McGrab.java` because this build environment lacks an Android SDK (`javac` + `d8` + `android.jar`). SHA-256 pinning enforces tamper detection against the current checked-in binary until rebuilt with an Android SDK.
- **Note**: Retain source build provenance alongside future dex updates so the artifact remains reproducibly auditable.
