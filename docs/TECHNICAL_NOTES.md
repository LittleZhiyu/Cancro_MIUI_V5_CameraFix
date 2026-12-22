# 技术说明

本文记录小米 4 LTE（`cancro`，后期批次三星 `S5K3M2` 后置传感器）在 MIUI V5 `KXDCNBH34.0` 上相机修复与显示修复的根因、设计取舍和实测验证要点。

## 1. 目标环境

- 设备：Xiaomi Mi 4 LTE（`cancro`）
- 系统：MIUI V5 `KXDCNBH34.0`（Android 4.4.4 KitKat）
- 后置传感器：后期批次 Samsung `S5K3M2`，传感器 ID `0x30d2`
- 原厂 V5 内核：`3.4.0-gbb551a9`
- 使用的 V6 内核：`3.4.0-g8035498`（来自 MIUI 6 `V6.7.4.0.KXDCNCH`）

## 2. S5K3M2（0x30d2）在 V5 上的失效根因

V5 内核 `3.4.0-gbb551a9` 没有后期批次 `S5K3M2` 的相机驱动，DTB 中也没有对应的 `5a.qcom,camera` 与 `eeprom` 节点；内核同样没有提供可供可加载 `.ko` 使用的 `__ksymtab_msm_sensor` 符号。因此只补一个 `s5k3m2` 内核模块无法工作。

V6 内核 `3.4.0-g8035498` 增加了 `s5k3m2` 驱动与对应 DTB 节点。相机用户态也必须匹配这颗内核：Qualcomm camera daemon、HAL 与 ISPIF/VFE pipeline 的 ioctl ABI 均以 V6 内核为准。修复因此采用 V6 内核与 V6 相机用户态组件，同时保留 100% 原生 V5 `Camera.apk`、Android/MIUI frameworks 与其他系统框架。

## 3. 混合 boot 镜像

永久 `boot.img` 由以下部分组成：

- V6 内核：`3.4.0-g8035498`
- V6 QCDT
- 打过补丁的 V5 ramdisk

永久 `boot.img` 中，V5 ramdisk 的修改仅限以下内容：

1. 增加 `bu63163` 对焦马达的 sysfs 权限设置：

   ```text
   chown system system /sys/devices/fda0c000.qcom,cci/1c.qcom,actuator/bu63163
   ```

2. 给 `security-check1` 服务增加 `disabled`。
3. 将三个 V6 内核模块放入 `/system/lib/modules/`（`pronto_wlan.ko` 位于 `pronto/` 子目录），以满足 V6 内核的 vermagic 兼容性：
   - `pronto_wlan.ko`
   - `radio-iris-transport.ko`
   - `scsi_wait_scan.ko`
4. 在 `init.target.rc` 的 `on boot` 开头加入 MDP 合成属性（见下一节）。

验证通过的永久镜像为 `11,827,200` 字节，SHA-256：

```text
e58c61e9d7d01cea9fe948119ff05bd448cfe8cf287394246de04cd71885df1d
```

永久镜像不包含 RAM 补丁器专用的 `exec` 行、`camfix_reboot` 服务或 `reboot_camfix.sh`。

## 4. 45 度对角屏幕倾斜

根因是 V6 内核的 `mdss_mdp` 与 V5 `hwcomposer.msm8974.so` 在 overlay 缩放路径上的行为不匹配：V6 内核的 MDP 叠层合成与 V5 HWC 的 overlay 缩放假设不一致，快速 Back / Home / Recents 动画期间会出现 45 度对角倾斜。

修复方式是在 `init.target.rc` 的 `on boot` 中关闭 MDP 叠层合成：

```rc
on boot
    setprop persist.hwc.mdpcomp.enable false
    setprop debug.mdpcomp.maxlayer 0
```

这样显示合成会改走 Adreno 330 的 GLES 路径，同时继续使用 100% 原生 V5 Display HAL、GPU 库与 SurfaceFlinger。真机冷启动后确认两个属性均已生效，快速导航动画不再出现倾斜。

## 5. 两阶段 RAM-only Fastboot 补丁器

### 5.1 `boot_patcher.img`

`boot_patcher.img` 使用与永久镜像相同的 V6 内核和 V6 QCDT，以及打补丁的 V5 ramdisk。ramdisk 中额外嵌入：

- `/patch/system/...`：124 个待安装的 `/system` 文件；
- `/patch/manifest.txt`：每行 `<mode> <uid> <gid> <size> <relpath>`；
- `/sbin/patch_camfix.sh`：同步安装脚本；
- `/sbin/reboot_camfix.sh`：异步重启交接脚本。

`boot_patcher.img` **不包含** `boot.img`，也不包含平台工具，因此 ramdisk 压缩后保持在 14 MiB 限制以内。

### 5.2 同步安装：`on post-fs-data`

`init.target.rc` 在 `chmod 0660 /dev/sysmatdrv` 之后保留同步执行：

```rc
exec /system/bin/sh /sbin/patch_camfix.sh
```

它位于 `on boot` 之前，因此 124 个文件会在启动进入 `on boot` 之前完成安装。脚本流程如下：

1. 逐行读取 `/system/build.prop`，要求精确存在：

   ```text
   ro.build.version.incremental=KXDCNBH34.0
   ```

   不匹配时写入 `normal` 标记并退出，不修改 `/system`。
2. 通过 busybox 或 toolbox 将 `/system` 重新挂载为可写。
3. 按 `/patch/manifest.txt` 复制每个文件，执行 `chown`、`chmod`、`chcon u:object_r:system_file:s0`，并用 `[ -s ... ]` 确认目标文件存在且非空。
4. `sync`，将 `/system` 重新挂载为只读，再次 `sync`。
5. 若全部 124 个文件成功，写入：

   ```sh
   echo "bootloader" > /dev/.camfix_reboot
   ```

   否则（ROM 不匹配、重新挂载失败或任一文件失败）写入：

   ```sh
   echo "normal" > /dev/.camfix_reboot
   ```

6. 立即 `exit 0`，让 `init` 完成 `on post-fs-data`。

脚本内**不直接调用** `/system/bin/reboot`。在真机上确认：该命令在 Android 4.4 中只执行 `property_set("sys.powerctl", ...)` 和 `pause()`；如果从 `on post-fs-data` 的同步 `exec` 中调用，`init` 仍阻塞在 `exec` 等待，尚未进入主 `poll()` 循环，`sys.powerctl` 不会被处理。因此重启必须交给 `on boot` 的后台服务。

### 5.3 异步重启交接：`service camfix_reboot`

只在 `boot_patcher.img` 的 `init.target.rc` 中加入以下服务（位于 `security-check1` 附近）：

```rc
service camfix_reboot /system/bin/sh /sbin/reboot_camfix.sh
    user root
    group root
    oneshot
    disabled
```

在 `on boot` 的 `mdpcomp` 两行之后加入：

```rc
    start camfix_reboot
```

`init` 进入主循环后会启动该一次性后台服务。`/sbin/reboot_camfix.sh` 等待 1 秒后读取 `/dev/.camfix_reboot`：

```sh
#!/system/bin/sh
sleep 1
MODE=""
if [ -f /dev/.camfix_reboot ]; then
    IFS= read -r MODE < /dev/.camfix_reboot
fi
if [ "$MODE" = "bootloader" ]; then
    /system/bin/setprop sys.powerctl reboot,bootloader
    /system/bin/reboot bootloader
else
    /system/bin/setprop sys.powerctl reboot
    /system/bin/reboot
fi
```

此时 `init` 已能处理 `sys.powerctl`，设备会按标记返回 Fastboot 或普通重启。

### 5.4 主机端流程

`patch_camera.bat` / `patch_camera.sh` 的 5 个步骤是：检查设备、`fastboot boot images/boot_patcher.img`、刷入 `boot`、刷入 `boot1`、`fastboot reboot`。在 `fastboot boot` 之后等待 5 秒（Windows 使用 `ping -n 6 127.0.0.1 >nul`，Linux/macOS 使用 `sleep 5`），给 RAM 补丁器时间完成修补并回到 Fastboot；Windows 使用 `ping` 而不是 `timeout`，是为了避免非交互 shell 中的 stdin 重定向错误。

包内固定使用 Google platform-tools r33.0.3：较新的 `fastboot 37.x` 在 2014 年 Mi 4 的 LK bootloader 上会挂起。

## 6. 124 个 `/system` 文件清单

除 `system/bin/mm-qcamera-daemon` 为 `0755 0 2000` 外，其余 123 个文件均为 `0644 0 0`。安装时统一设置 SELinux 标签 `u:object_r:system_file:s0`。本清单与构建脚本校验的四字段 manifest 一致；`boot_patcher.img` 的 `/patch/manifest.txt` 在此基础上额外记录文件大小（`<mode> <uid> <gid> <size> <relpath>`）。

### `system/bin`（1）

```text
system/bin/mm-qcamera-daemon
```

### `system/lib/hw`（1）

```text
system/lib/hw/camera.msm8974.so
```

### `system/lib`（8）

```text
system/lib/libchromatix_imx214_liveshot.so
system/lib/libchromatix_imx219_liveshot.so
system/lib/libchromatix_imx225_liveshot.so
system/lib/libchromatix_imx226_liveshot.so
system/lib/libchromatix_s5k3m2_liveshot.so
system/lib/libmm-qcamera.so
system/lib/libmmcamera_interface.so
system/lib/libmmjpeg_interface.so
```

### `system/lib/modules`（2）

```text
system/lib/modules/radio-iris-transport.ko
system/lib/modules/scsi_wait_scan.ko
```

### `system/lib/modules/pronto`（1）

```text
system/lib/modules/pronto/pronto_wlan.ko
```

### `system/vendor/lib`（111）

```text
system/vendor/lib/libactuator_ak7345.so
system/vendor/lib/libactuator_ak7345_camcorder.so
system/vendor/lib/libactuator_ak7345_camera.so
system/vendor/lib/libactuator_bu6313.so
system/vendor/lib/libactuator_bu6313_camcorder.so
system/vendor/lib/libactuator_bu6313_camera.so
system/vendor/lib/libactuator_lc8214.so
system/vendor/lib/libactuator_lc8214_camcorder.so
system/vendor/lib/libactuator_lc8214_camera.so
system/vendor/lib/libchromatix_imx132_default_video.so
system/vendor/lib/libchromatix_imx132_liveshot.so
system/vendor/lib/libchromatix_imx132_preview.so
system/vendor/lib/libchromatix_imx132_snapshot.so
system/vendor/lib/libchromatix_imx214_default_video.so
system/vendor/lib/libchromatix_imx214_hfr_120.so
system/vendor/lib/libchromatix_imx214_preview.so
system/vendor/lib/libchromatix_imx214_snapshot.so
system/vendor/lib/libchromatix_imx214_snapshot_hdr.so
system/vendor/lib/libchromatix_imx214_snapshot_w.so
system/vendor/lib/libchromatix_imx214_video_hdr.so
system/vendor/lib/libchromatix_imx214_video_hdr_uhd.so
system/vendor/lib/libchromatix_imx214_video_uhd.so
system/vendor/lib/libchromatix_imx215_common.so
system/vendor/lib/libchromatix_imx215_snapshot.so
system/vendor/lib/libchromatix_imx215_snapshot_w.so
system/vendor/lib/libchromatix_imx219_default_video.so
system/vendor/lib/libchromatix_imx219_preview.so
system/vendor/lib/libchromatix_imx219_snapshot.so
system/vendor/lib/libchromatix_imx224_common.so
system/vendor/lib/libchromatix_imx224_default_video.so
system/vendor/lib/libchromatix_imx224_hfr_120.so
system/vendor/lib/libchromatix_imx224_preview.so
system/vendor/lib/libchromatix_imx224_snapshot.so
system/vendor/lib/libchromatix_imx224_snapshot_hdr.so
system/vendor/lib/libchromatix_imx224_snapshot_w.so
system/vendor/lib/libchromatix_imx224_video_hdr.so
system/vendor/lib/libchromatix_imx224_video_hdr_uhd.so
system/vendor/lib/libchromatix_imx224_video_uhd.so
system/vendor/lib/libchromatix_imx225_common.so
system/vendor/lib/libchromatix_imx225_default_video.so
system/vendor/lib/libchromatix_imx225_hfr_120.so
system/vendor/lib/libchromatix_imx225_preview.so
system/vendor/lib/libchromatix_imx225_snapshot.so
system/vendor/lib/libchromatix_imx225_snapshot_hdr.so
system/vendor/lib/libchromatix_imx225_snapshot_w.so
system/vendor/lib/libchromatix_imx225_video_hdr.so
system/vendor/lib/libchromatix_imx225_video_hdr_uhd.so
system/vendor/lib/libchromatix_imx225_video_uhd.so
system/vendor/lib/libchromatix_imx226_common.so
system/vendor/lib/libchromatix_imx226_default_video.so
system/vendor/lib/libchromatix_imx226_hfr_120.so
system/vendor/lib/libchromatix_imx226_preview.so
system/vendor/lib/libchromatix_imx226_snapshot.so
system/vendor/lib/libchromatix_imx226_snapshot_hdr.so
system/vendor/lib/libchromatix_imx226_snapshot_w.so
system/vendor/lib/libchromatix_imx226_video_hdr.so
system/vendor/lib/libchromatix_imx226_video_hdr_uhd.so
system/vendor/lib/libchromatix_imx226_video_uhd.so
system/vendor/lib/libchromatix_ov4689_common.so
system/vendor/lib/libchromatix_ov4689_default_video.so
system/vendor/lib/libchromatix_ov4689_hfr.so
system/vendor/lib/libchromatix_ov4689_liveshot.so
system/vendor/lib/libchromatix_ov4689_preview.so
system/vendor/lib/libchromatix_ov4689_zsl.so
system/vendor/lib/libchromatix_s5k3m2_common.so
system/vendor/lib/libchromatix_s5k3m2_default_video.so
system/vendor/lib/libchromatix_s5k3m2_hfr_120fps.so
system/vendor/lib/libchromatix_s5k3m2_preview.so
system/vendor/lib/libchromatix_s5k3m2_snapshot.so
system/vendor/lib/libchromatix_s5k3m2_snapshot_hdr.so
system/vendor/lib/libchromatix_s5k3m2_snapshot_w.so
system/vendor/lib/libchromatix_s5k3m2_video_hdr.so
system/vendor/lib/libchromatix_s5k3m2_video_hdr_uhd.so
system/vendor/lib/libchromatix_s5k3m2_video_uhd.so
system/vendor/lib/libmmcamera2_c2d_module.so
system/vendor/lib/libmmcamera2_cpp_module.so
system/vendor/lib/libmmcamera2_frame_algorithm.so
system/vendor/lib/libmmcamera2_iface_modules.so
system/vendor/lib/libmmcamera2_imglib_modules.so
system/vendor/lib/libmmcamera2_isp_modules.so
system/vendor/lib/libmmcamera2_pproc_modules.so
system/vendor/lib/libmmcamera2_q3a_special.so
system/vendor/lib/libmmcamera2_sensor_modules.so
system/vendor/lib/libmmcamera2_stats_algorithm.so
system/vendor/lib/libmmcamera2_stats_modules.so
system/vendor/lib/libmmcamera2_vpe_module.so
system/vendor/lib/libmmcamera_hdr_gb_lib.so
system/vendor/lib/libmmcamera_hdr_lib.so
system/vendor/lib/libmmcamera_imx132.so
system/vendor/lib/libmmcamera_imx134.so
system/vendor/lib/libmmcamera_imx135.so
system/vendor/lib/libmmcamera_imx214.so
system/vendor/lib/libmmcamera_imx215.so
system/vendor/lib/libmmcamera_imx219.so
system/vendor/lib/libmmcamera_imx224.so
system/vendor/lib/libmmcamera_imx225.so
system/vendor/lib/libmmcamera_imx226.so
system/vendor/lib/libmmcamera_ofilm_oty5f03_eeprom.so
system/vendor/lib/libmmcamera_ov4689.so
system/vendor/lib/libmmcamera_s5k3m2.so
system/vendor/lib/libmmcamera_sunny_p12v01m_eeprom.so
system/vendor/lib/libmmcamera_sunny_p5v23c_eeprom.so
system/vendor/lib/libmmcamera_sunny_q8v18a_eeprom.so
system/vendor/lib/libmmcamera_tintless_algo.so
system/vendor/lib/libmmcamera_tintless_bg_pca_algo.so
system/vendor/lib/libmmcamera_tuning.so
system/vendor/lib/libmmcamera_wavelet_lib.so
system/vendor/lib/libmmcamera_x4_s5k3m2_eeprom.so
system/vendor/lib/libmmcamera_x5_imx214_eeprom.so
system/vendor/lib/libmmjpeg.so
system/vendor/lib/liboemcamera.so
```

## 7. 真机验证摘要

- 约 13 秒无人值守 Fastboot 流程完成；重启后冷启动正常。
- 内核版本确认为 `3.4.0-g8035498`，Wi-Fi（`wlan`）正常。
- `persist.hwc.mdpcomp.enable=false` 与 `debug.mdpcomp.maxlayer=0` 生效，快速 Back / Home / Recents 动画不再出现 45 度对角倾斜。
- 相机列表确认 `BACK` 与 `FRONT` 两颗相机均可用；124 个 `/system` 文件全部安装成功。
