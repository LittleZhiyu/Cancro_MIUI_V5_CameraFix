# 小米 4 LTE（cancro）MIUI V5 相机修复

> 适用于小米 4 LTE（`cancro`，后期批次三星 `S5K3M2` 后置传感器）  
> ROM：MIUI V5 `KXDCNBH34.0`（Android 4.4.4 KitKat）

## 项目简介

本项目修复 MIUI V5 `KXDCNBH34.0` 在后期批次 `cancro` 上的两个实际问题：

1. 后置 `S5K3M2` 相机不可用或打开即崩溃；
2. 快速执行 Back / Home / Recents 动画时，屏幕出现 45 度对角倾斜。

修复保留 100% 原生 MIUI V5 Camera APK，以及 Android / MIUI 框架、SurfaceFlinger、Display HAL 和 Adreno GPU 库；只替换与 V6 内核 ABI 紧密相关的相机内核、相机 HAL 与用户态传感器库。补丁仅适用于上述机型和 ROM，请勿用于其他版本。

## 主要亮点

- **100% 原生 V5 用户空间**：保留 MIUI V5 Camera APK、Android/MIUI 框架、SurfaceFlinger、Display HAL 与 Adreno GPU 库。
- **同时解决两个问题**：修复后置 `S5K3M2` 相机不可用/崩溃，并消除快速 Back / Home / Recents 动画时的 45 度对角倾斜。
- **非破坏性一键操作**：不需要 TWRP、Root 或 USB 调试，不擦除用户数据；内置 `KXDCNBH34.0` 版本校验，ROM 不匹配时中止，避免误刷。
- **真机端到端验证**：在真实小米 4 LTE（`cancro`）上，无人值守 Fastboot 流程约 13 秒完成；冷启动确认内核 `3.4.0-g8035498`、Wi-Fi（`wlan`）正常、`persist.hwc.mdpcomp.enable=false` 与 `debug.mdpcomp.maxlayer=0` 生效，且 `BACK` 与 `FRONT` 两颗相机均可用。

## 发布包（GitHub Releases）

> **Important**  
> 两个 ZIP 都包含从官方 ROM 提取或改编的二进制组件，体积也较大。请把它们作为 **GitHub Releases 附件**发布，不要提交到 Git 仓库；仓库的 `.gitignore` 已忽略 `*.zip` 和 `*.img`。

| 方案 | 文件名 | 大小 | SHA-256 |
|---|---|---|---|
| 方案一（推荐） | `MIUI_V5_KXDCNBH34.0_CameraFix_Fastboot_Patch.zip` | 24,224,256 字节（约 23.1 MB） | `a336abd6dc050680839b59e43a6badcbdf1c33f9c552c7b957964c46e5239def` |
| 方案二 | `MIUI_V5_KXDCNBH34.0_CameraFix_Recovery_Patch.zip` | 13,988,655 字节（约 13.3 MB） | `7a9e2d38bebf6f23e72d4eb79dada4c14f9abc5c5b0d22b0b4076d88610a3f2e` |

### 方案一（推荐）：独立 Fastboot 一键补丁包

**`MIUI_V5_KXDCNBH34.0_CameraFix_Fastboot_Patch.zip`**

适用：已解锁 Bootloader、当前运行 MIUI V5 `KXDCNBH34.0` 的小米 4 LTE（`cancro`）。无需第三方 Recovery、Root 或 USB 调试，也不会清除数据。

#### 为什么包内同时有 `boot_patcher.img` 和 `boot.img`？

Fastboot 不能直接向 ext4 格式的 `/system` 分区写入单个文件，因此采用两阶段流程：

1. `images/boot_patcher.img` 只从 RAM 临时启动，不写入 `boot` 分区。它先校验 `/system/build.prop` 中的 `KXDCNBH34.0`，再把内嵌的 124 个 `/system` 文件安装进系统；完成后写一个 RAM 标记并自动回到 Fastboot。
2. 回到 Fastboot 后，主机脚本把干净的永久镜像 `images/boot.img` 刷入 `boot` 和 `boot1`，最后重启。

`boot_patcher.img` 只额外携带 124 个 `/system` 文件、清单和两个小脚本，不包含 `boot.img` 或平台工具。

#### 为什么附带 Google platform-tools r33.0.3？

2014 年小米 4 的 LK bootloader 与较新的 `fastboot 37.x` 存在兼容性问题，后者可能卡住。包内固定附带 Google platform-tools **r33.0.3**（包含 `fastboot.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll` 和 `NOTICE.txt`），即使系统 PATH 中装了别的版本也会优先使用包内版本。

#### Windows 步骤

1. 将 ZIP 完整解压到一个普通文件夹，保持 `images/`、`platform-tools/` 与脚本的相对位置不变。
2. 关闭手机，按住 **音量下 + 电源键** 进入 Fastboot，连接 USB。
3. 双击 `patch_camera.bat`；也可以在解压目录的命令提示符中运行：

   ```bat
   patch_camera.bat
   ```

   如需在脚本结束时自动退出而不按任意键，可加参数：

   ```bat
   patch_camera.bat --no-pause
   ```

4. 脚本会自动完成以下 5 步，期间不要拔线：
   - 检查 Fastboot 设备；
   - 执行 `fastboot boot images\boot_patcher.img`，随后等待 5 秒，让手机在 RAM 中修补 `/system` 并回到 Fastboot；
   - 执行 `fastboot flash boot images\boot.img`；
   - 执行 `fastboot flash boot1 images\boot.img`；
   - 执行 `fastboot reboot`。

看到 `CameraFix patch finished successfully.` 后，等待手机自动重启即可。

#### Linux / macOS 步骤

1. 准备可在本机执行并位于 PATH 中的 `fastboot`（建议使用 Google platform-tools r33.0.3）。发布包内的 `.exe` 是 Windows 版本；如果你的 `platform-tools/fastboot` 可执行，`patch_camera.sh` 会优先使用它。
2. 关机后按住 **音量下 + 电源键** 进入 Fastboot，连接 USB。
3. 解压 ZIP 后，在解压目录运行：

   ```sh
   sh patch_camera.sh
   ```

脚本与 Windows 版执行同样的 5 步，并自动等待 5 秒后继续刷写。Linux/macOS 版没有暂停参数。

### 方案二：Recovery 卡刷包

**`MIUI_V5_KXDCNBH34.0_CameraFix_Recovery_Patch.zip`**

适用：已经安装 TWRP 或 CWM 的用户。**官方小米 Recovery 会校验签名，拒绝未签名的第三方 ZIP**。

刷入步骤（不需要 Wipe）：

1. 将 Recovery ZIP 复制到手机内部存储或 SD 卡。
2. 重启进入 TWRP / CWM，选择 **Install / Install Zip**，选中该 ZIP。
3. 确认刷入，**不要执行 Wipe / Factory Reset**。
4. 完成后选择 **Reboot System**。

Recovery 脚本会检查 `cancro` 设备代号与 `ro.build.version.incremental` 是否为 `KXDCNBH34.0`，解包 124 个 `/system` 文件并设置权限与 SELinux 标签，刷入永久 `boot.img`；若 `boot1` 分区存在，还会把 `boot` 复制到 `boot1`。

## 从源码构建

需要 Python 3（只用标准库）以及两份解压后的官方完整 ROM 目录：

- `./rom_v5`：MIUI V5 `KXDCNBH34.0` 解压目录（至少包含 `boot.img`、`system/build.prop`、`META-INF/com/google/android/update-binary` 及对应 `system/` 文件树）；
- `./rom_v6`：MIUI 6 `V6.7.4.0.KXDCNCH` 解压目录（包含 `boot.img` 与 `system/...`）；
- `./platform-tools-r33`（可选）：Google platform-tools r33.0.3 目录，需包含 `fastboot.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll`、`NOTICE.txt`。不提供时构建出的 Fastboot 包不会内嵌平台工具，主机脚本将使用 PATH 中的 `fastboot`。

在仓库根目录执行：

```sh
python scripts/build_patches.py --v5-dir ./rom_v5 --v6-dir ./rom_v6 --out-dir ./out --platform-tools-dir ./platform-tools-r33
```

构建脚本只读取输入目录、只向 `--out-dir` 写入产物，不会运行 adb、fastboot 或任何网络命令。`./out` 中会生成两个 ZIP 以及供真机验证的 `./out/fastboot_patch/` 目录。

## 仓库结构

```text
OpenSources/
├── .gitignore
├── LICENSE
├── README.md
├── docs/
│   └── TECHNICAL_NOTES.md
└── scripts/
    ├── bootimg.py
    ├── build_patches.py
    ├── elf_parser.py
    ├── fdt_parser.py
    └── ramdisk.py
```

仓库不包含 ZIP、镜像或平台工具二进制；这些产物通过 Releases 附件发布。

## 技术摘要

修复的核心是使用 **V6 内核 + V6 QCDT + 打过补丁的 V5 ramdisk** 组成混合启动镜像，并只为相机链路与显示合成选择必要的 V6 相机用户态组件和少量内核模块。V5 的 Camera APK、框架、SurfaceFlinger、Display HAL 与 Adreno 库全部保持不变。

- 相机：V6 内核补上 `s5k3m2` 驱动和对应 DTB 节点，并使用匹配其 ISPIF/VFE ABI 的 V6 相机 HAL/守护进程。
- 显示：在 `init.target.rc` 的 `on boot` 中关闭 MDP 叠层合成，改用 Adreno 330 GLES 合成，解决 V6 `mdss_mdp` 与 V5 `hwcomposer.msm8974.so` 的叠加缩放不匹配。
- Fastboot 两阶段：RAM 补丁器同步完成 `/system` 修补后只写标记；由 `on boot` 启动的后台服务在 `init` 进入主循环后异步处理重启请求。

完整根因、流程与 124 文件清单见 [`docs/TECHNICAL_NOTES.md`](docs/TECHNICAL_NOTES.md)。

## 常见问题（FAQ）

**Windows 运行脚本后 `fastboot devices` 找不到设备？**  
确认 Bootloader 已解锁、手机处于 Fastboot 模式，并尝试更换 USB 数据线或端口；必要时安装小米或 Google 的 Windows USB 驱动。脚本会先检查设备，找不到时不会继续刷写。

**如果当前 ROM 不是 `KXDCNBH34.0` 会怎样？**  
Fastboot 包中的 RAM 补丁器会逐行读取 `/system/build.prop`，要求存在精确行 `ro.build.version.incremental=KXDCNBH34.0`。不匹配时会写 `normal` 标记并重启回普通 Android，不修改 `/system`，后续刷写步骤不会完成。Recovery 包同样会在版本校验处中止。

**会清除用户数据吗？**  
不会。补丁只写入 `boot`、`boot1` 和 124 个 `/system` 文件，不格式化 `data` 或 `cache`。仍建议在刷入前自行备份重要数据。

**为什么要同时刷 `boot` 和 `boot1`（双系统）？**  
`cancro` 具有 `boot` 与 `boot1` 两个启动分区。为避免双系统启动时其中一个分区仍指向旧内核，Fastboot 脚本把同一份永久 `boot.img` 依次刷入两者；Recovery 包在 `boot1` 存在时也会同步一份。

**补丁有自动回滚或备份吗？**  
没有内置备份/回滚逻辑。请提前备份原始 ROM 或保留官方完整包，以便需要时恢复。

## 许可证与法律 / 风险声明

- 本仓库中的**脚本与文档**采用 [MIT License](LICENSE)。
- Xiaomi MIUI / Qualcomm 的二进制固件、库与 blobs 仍归其各自权利人所有，不属于 MIT 授权范围。通过构建生成或分发这些组件前，请自行确认拥有相应权利。
- 本项目与小米、Qualcomm、三星、Google 均无关联。
- 刷机有风险，可能导致设备无法启动或数据丢失；请确认设备为 `cancro`、ROM 为 `KXDCNBH34.0` 并已备份后再操作，风险由使用者自行承担。
