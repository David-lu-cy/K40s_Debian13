# K40s_Debian13

将 **Redmi K40S / POCO F4（`munch`，骁龙 870）** 改造为独占整机运行的 **Linux 7.4 + Debian 13 `trixie` arm64** 便携服务器、5G 网关、Docker 主机和 AMOLED 监控副屏。

本仓库是聚合入口：[`kernel/`](./kernel) 与 [`dashboard/`](./dashboard) 为 Git Submodule，[`docker/`](./docker)、[`remote-desktop/`](./remote-desktop)、[`usb-network/`](./usb-network) 与 [`ops/`](./ops) 为内置子项目。实现细节以子模块当前提交为准；GitHub 上其他分支不能替代本工作树的源码。

本版文档融合六大主线（`kernel`、`dashboard`、`docker`、`remote-desktop`、`usb-network` 及 `ops/` 运维套件）的最新运行时实现。内核审计基线对应 [`b393de8`](https://github.com/David-lu-cy/k40s-mainline-linux/commit/b393de8cc9c004ee9f03107b9d804e9c4f471f68) 和 [Actions Run 52156854520](https://github.com/David-lu-cy/k40s-mainline-linux/actions/runs/52156854520)，SMB5 硬件停充旁路升级对应补丁 `0177`（Actions Run `52238954575`）；聚合仓库的 Submodule gitlink 以 `git submodule status` 核对为准。

## 系统分层

```mermaid
flowchart TB
    ABL["Android Bootloader / Fastboot"] --> UEFI["12 GB EDK2 UEFI"]
    UEFI --> ESP["super 内 4K FAT32 EFI 系统分区<br/>GRUB + kernel + initramfs + DTB"]
    ESP --> KERNEL["Linux 7.4<br/>device + cachy 补丁；可选 mglru"]
    KERNEL --> ROOTFS["Debian 13 trixie<br/>LABEL=LINUX_ROOT / ext4 userdata"]
    ROOTFS --> NET["SDX55M 5G SA / IPv4 + IPv6<br/>IMS / VoLTE / VoNR / SMS"]
    ROOTFS --> CONTAINERS["Docker CE + Compose v2<br/>cgroup v2 + nftables"]
    ROOTFS --> DISPLAY["物理屏 Wayland Kiosk<br/>Dashboard :8090"]
    ROOTFS --> DESKTOP["labwc + wayvnc + waybar<br/>无头远程桌面 :5900"]
    ROOTFS --> POWER["munch-charge-guard<br/>60% 停充 / 45% 复充 / VSYS 旁路"]
    ROOTFS --> RESCUE["USB NCM 172.16.42.1<br/>SSH + GRUB Telnet :23"]
    CONTAINERS --> SNAPSHOT["只读 Docker 事件快照<br/>cgroup + /proc/pid/net/dev net_io"]
    NET --> SMS["毛玻璃短信抽屉 + 多平台 Webhook<br/>公开 API 默认不返回短信"]
    SNAPSHOT --> DISPLAY
    SMS --> DISPLAY
```

构建产物和刷写入口见 [`kernel/README.md`](./kernel/README.md)。在线更新先备份当前 `boot`、EFI 和 rootfs；不要在电池电量不足或 USB 连接不稳定时刷写分区。

## 仓库职责

| 路径 | 归属 | 内容 |
| --- | --- | --- |
| [`kernel/`](./kernel) | [`David-lu-cy/k40s-mainline-linux`](https://github.com/David-lu-cy/k40s-mainline-linux) | 176 个补丁集、EDK2/GRUB 启动链、Debian rootfs、5G/IMS、Chromium Kiosk 防频闪启动器、Google Tasks 零依赖引擎与硬件控制助手 |
| [`dashboard/`](./dashboard) | [`David-lu-cy/k40s-dashboard`](https://github.com/David-lu-cy/k40s-dashboard) | 20:9 防频闪合成隔离仪表盘（锁定 `873x393`）、月轨时钟、桌面伴侣 Hub、Google Tasks 双向任务面板、USB 5G 共享磁贴与壁纸打包器 |
| [`docker/`](./docker) | 本总仓库 | Docker CE 安装与 overlay 注入、UFS 日志调优、非特权容器快照导出器 |
| [`remote-desktop/`](./remote-desktop) | 本总仓库 | 中文 Wayland 无头工作站（labwc、wayvnc、waybar、`munch-browser`、PCManFM、Mousepad、Foot、Fuzzel、btop、`zh_CN.UTF-8`）及注入器 |
| [`usb-network/`](./usb-network) | 本总仓库 | USB 3.1 NCM 固定派生 MAC、`WINNCM` 描述符、大核 RPS/XPS 调优、0.4s 链路自愈、免抢网关 DHCP 与独立 USB 5G 共享 NAT 表 |
| [`ops/`](./ops) | 本总仓库 | 宿主机一键热部署/体检/固件备份 `munch_deploy.py`、设备端 `munch-health-doctor` 巡检自愈、Tailscale 5G 组网与宿舍轻量容器模板 |
| [`docs/`](./docs) | 本总仓库 | 全栈架构、补丁索引、运维、救砖与真机验收报告 |
| [`tests/`](./tests) | 本总仓库 | 跨子项目文档、配置、注入与安全边界测试 |

## 硬件支持矩阵

| 部件 | 主线支持与固件要求 | 运行时入口 |
| --- | --- | --- |
| SM8250 / 骁龙 870、8/12 GB RAM、UFS 3.1 | device DTS + `munch_defconfig`；ext4、`fast_commit`、定期 `fstrim` | `/sys`，`lsblk`，`fstrim` |
| 20:9 AMOLED、FocalTech FT3658U 触控 | DRM panel + 输入驱动；60 Hz 面板时序 | Kiosk，labwc，libinput |
| SDX55M 外置 5G Modem | MHI、QRTR、Sahara、EFS；依赖本机签名固件与运营商配置 | `cat /run/munch-modem/status.json` |
| 5G SA 数据与 IPv6 | WDS mux 8、`rmnet_data0`；IMS 使用 mux 10/11 | `munch-modem-daemon.py` |
| SMS over IMS / QMI WMS | GSM-7、UCS-2、长短信拼接、最多 30 条收件箱 | 仪表盘 `/api/stats` |
| Q6 语音与 NXP TFA9874 音频 | ADSP、q6voice、MHI voice channels 补丁已包含；需要本机 ADSP/ACDB 固件，VoLTE/VoNR 语音通话尚未实现 | ALSA/QDSP6、IMS 短信 |
| QCA6390 Wi-Fi 6 | ath11k；需要本机 board/M3 固件 | NetworkManager |
| Adreno 650 / Venus | 需要本机签名 zap、GMU/SQE、Venus 固件 | DRM / remoteproc |
| OV64B40 / OV8856 摄像头与 CSI | 驱动和 DTS 已包含；当前不保证完整摄像功能，且依赖传感器/ISP 标定 | media / CAMSS |
| Goodix 指纹、SMB5 充电、USB 外设 | 驱动与 DTS 已包含；`munch-charge-guard` 以 60% 停充、45% 复充和温度保护维持 PMIC VSYS 旁路供电，不挂起 USB 输入 | input / power-supply / ConfigFS |

“补丁已存在”不等于每部设备都完成固件标定。Wi-Fi、音频、DSP、摄像头和 Modem 遇到问题时先检查私有固件，再排查内核。

5G 公网说明：蜂窝网默认只给 CGNAT 内网 IPv4 与运营商公网 IPv6，且本机 `nftables` 默认拦截 5G 入站连接；异地远程访问推荐通过 Wi-Fi 运行 `munch-install-tailscale.sh` 走 Tailscale。若出现「5G/短信正常但数据 `RX=0`」，守护进程会自动重拨并清理旧 IPv6 地址，具体排查见 [运维与排障手册 3.5 节](./docs/OPERATIONS_AND_TROUBLESHOOTING.md#35-公网-ipipv6-入站边界与-5g-数据面假死排查)。

## 分区与安全红线

| 名称 / 路径 | 用途 | 注意事项 |
| --- | --- | --- |
| `boot` | 12 GB EDK2 UEFI 镜像的目标分区 | 只写入本机构建并校验过的 `munch-uefi.img` |
| `super` 内 EFI | 512 MiB、4 KiB 扇区、FAT32；GRUB、内核、initramfs、DTB | 动态分区布局不可凭经验改写；先导出分区表 |
| `userdata` | Debian rootfs，卷标 `LINUX_ROOT` | 首次扩容后使用；备份个人数据、SSH 密钥和 Docker 数据 |
| 本机 firmware 备份 | ADSP/CDSP/Venus/GPU/Wi-Fi/ACDB 等 | 含专有和签名内容，不上传公开仓库 |
| Android/MIUI 分区 | 回退 ROM 与恢复环境 | 型号、地区 ROM、bootloader 锁状态必须匹配 |

禁止把某一部手机的 `super`、Modem、EFS、校准分区直接刷到另一部手机。操作前导出分区表并保存原始镜像；`fastboot` 和写盘命令只应在明确目标、核对尺寸后执行。

## 并行开发与子模块同步

可用 Orca 或普通 Git 工作树将四条工作流分开，主协调工作树只负责集成：

| 工作树 | 修改范围 | 集成前检查 |
| --- | --- | --- |
| `main` | 总 README、`docs/`、跨项目测试与 `ops/` 聚合 | 链接、补丁索引、全仓测试 |
| `kernel` | 内核补丁、启动链、rootfs、Kiosk/Tasks/控制后端与统一 overlay | Kernel 单测、Shell 语法、自测 |
| `dashboard` | 前端防频闪、Google Tasks 面板、控制中心与构建器 | Dashboard 单测、构建自检与 `873x393` 布局 |
| `docker` | Docker 注入、安装与快照 | Docker 测试与注入幂等性 |
| `remote-desktop` | 中文 Wayland 工作站、labwc/wayvnc/waybar、`munch-browser` 与桌面 CLI | 注入幂等性、CLI 自测、VNC 认证与分辨率 |
| `usb-network` | USB NCM 固定 MAC、`WINNCM`、0.4s 守护、免抢网关 DHCP 与 5G 共享 NAT | 注入幂等性、控制器/守护自测与 34 项单测 |

```bash
git clone --recurse-submodules https://github.com/David-lu-cy/K40s_Debian13.git
cd K40s_Debian13
git submodule status
git submodule update --init --recursive

# 只有在确实需要跟踪远端新提交时执行；它会改变子模块检出版本。
git submodule update --remote --merge
```

子模块内部先提交自己的变更，再到总仓库更新对应 gitlink。多个工作树不要同时写同一个注入目标；`kernel/overlay` 和 Dashboard 发布目录以各自工作树约定为准。

## 宿主机构建与注入流水线

先初始化 Submodule，再在总仓库根目录执行。Dashboard 默认主题无需图片，私有壁纸在宿主机完成转码和打包，避免占用手机后端内存。

```bash
# 1. 默认程序化主题，或替换为 --wallpaper/--we-pkg。
python3 dashboard/scripts/build_dashboard.py \
  --mode default \
  --inject-overlay kernel/overlay

# 2. 注入 Docker CE、中文 Wayland 桌面、USB NCM 网络与运维自愈套件。
python3 docker/scripts/inject_docker.py \
  --inject-overlay kernel/overlay \
  --apt-mirror tuna \
  --registry-mirror https://your-private-mirror.example.com
python3 remote-desktop/scripts/inject_remote_desktop.py --inject-overlay kernel/overlay
python3 usb-network/scripts/inject_usb_network.py --inject-overlay kernel/overlay
python3 ops/scripts/inject_ops.py --inject-overlay kernel/overlay

# 3. 按内核手册执行完整构建。
cd kernel
bash scripts/resolve_kernel_source.sh build
make -C build/linux ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- \
  -j"$(nproc)" Image dtbs modules
make -C build/linux ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- \
  INSTALL_MOD_PATH="$PWD/build/modules" modules_install
bash scripts/build_modem_tools.sh build/modem-bins
bash scripts/build_initramfs.sh build/out
bash scripts/build_uefi_and_efi_super.sh \
  build/linux/arch/arm64/boot/Image \
  build/linux/arch/arm64/boot/dts/qcom/sm8250-xiaomi-munch.dtb \
  build/out/initramfs.cpio.gz \
  build/out
bash scripts/build_rootfs.sh \
  build/modules \
  build/modem-bins \
  build/out \
  dashboard-a
```

实际构建脚本、环境变量、依赖和产物名以 [`kernel/scripts/`](./kernel/scripts) 与内核 README 为准。私有 URL、访问令牌、`AI_CONTEXT.md` 和本机签名固件不得进入公开提交。

## 部署与在线更新

完整刷写流程见[运维与救砖手册](./docs/OPERATIONS_AND_TROUBLESHOOTING.md)。原则是先准备 UEFI、EFI 系统分区和 rootfs，再逐项核对目标；首次启动优先使用 USB NCM，不依赖 Wi-Fi 或公网。

- USB 网络：手机固定 `172.16.42.1/24`（`WINNCM` 描述符 + 派生固定 MAC），DHCP 客户端地址 `172.16.42.10–172.16.42.50`；默认 `routerless` 免抢电脑网关，可经控制台或 `sudo munch-usb-ctl tethering on` 按需开启 USB 5G 共享 NAT。
- 在线热部署与巡检：宿主机可执行 `python ops/scripts/munch_deploy.py status --json` 或 `deploy-all` 原子同步全部 overlay 并保留既有 VNC/Dashboard/OAuth 凭据；设备端 `munch-health-doctor` 提供 6 维体检与有限自愈。
- SSH：USB 接入后连接 `ssh linux@172.16.42.1`；首次登录立即完成密钥硬化。
- Dashboard：`http://172.16.42.1:8090`；支持 Google Tasks 双向同步（`/api/gtasks` 及宿主机 `kernel/scripts/sync_google_tasks.py`），写操作要求 Bearer token 或可信本机 Kiosk。
- Wayland VNC：`5900`，中文工作站内置 Chromium（`munch-browser`）、PCManFM、Mousepad、Foot、Fuzzel、btop 与双向剪贴板；默认启用密码与 TLS/RSA 认证，使用 `munch-desktop-ctl status` 查看会话与显示模式。
- 内核文件级热更新：保留现有 `/boot` 文件系统，将同一构建的 Image、双 DTB、initramfs 写入 `/boot/boot/`，并先把匹配模块解压到 `/usr/lib/modules/` 后运行 `depmod`；此路径不清空 `/boot/autoinst/`。
- Fastboot 整刷 `super`：会重建 EFI FAT32 并清空预先放入旧 `/boot/autoinst/` 的模块包，必须确保新镜像自带匹配归档，或 rootfs 已注入同一构建的模块。两条路径的完整步骤见运维手册。
- 短信与电源：远端浏览器需凭 Bearer token 解锁短信抽屉，公开 `/api/stats` 的 `sms` 始终为空；Bark、企业微信和 Telegram 验证码推送配置及 mock 自测见[运维手册 3.4 节](./docs/OPERATIONS_AND_TROUBLESHOOTING.md#34-短信抽屉与-bark--企业微信--telegram-推送)；`munch-charge-guard` 状态见 `/run/munch-power/charge_guard.json`，不要把“60% 电量”直接等同于正在旁路。
- 救援：串口/GRUB Telnet `:23` 仅在主动进入救援环境时使用；不要把 Telnet 暴露到 5G 公网。

## 文档导航

- [全栈架构与 176 个内核补丁索引](./docs/ARCHITECTURE.md)
- [运维、调优与救砖排障](./docs/OPERATIONS_AND_TROUBLESHOOTING.md)
- [真机只读全栈验收报告（脱敏）](./docs/LIVE_ACCEPTANCE_REPORT.md)
- [内核构建、镜像与硬件细节](./kernel/README.md)
- [仪表盘预览与 API 契约](./dashboard/README.md)
- [Docker CE 安装与调优](./docker/README.md)
- [无头 Wayland 远程桌面套件](./remote-desktop/README.md)
- [USB NCM 高速网卡与 5G 随身共享套件](./usb-network/README.md)
- [宿主机热部署、健康巡检与 Tailscale 运维套件](./ops/README.md)

## 验证

```bash
python -m unittest discover -s tests -v
python -m unittest discover -s dashboard/tests -v
python -m unittest discover -s docker/tests -v
python -m unittest discover -s remote-desktop/tests -v
python -m unittest discover -s usb-network/tests -v
python -m unittest discover -s ops/tests -v
python -m unittest discover -s kernel/tests -v
python kernel/overlay/usr/local/bin/munch-dashboard.py --self-test
python kernel/overlay/usr/local/sbin/munch-control-helper.py --self-test
python kernel/overlay/usr/local/sbin/munch-charge-guard.py --self-test
python kernel/overlay/usr/local/sbin/munch-modem-daemon.py --self-test
python kernel/overlay/usr/local/sbin/tqftpserv-v3 --self-test
python kernel/overlay/usr/local/sbin/munch-docker-stats.py --self-test
python kernel/scripts/push_host_companion.py --self-test
python kernel/scripts/sync_google_tasks.py --self-test
python dashboard/scripts/build_dashboard.py --self-test
python docker/scripts/inject_docker.py --self-test
python remote-desktop/scripts/inject_remote_desktop.py --self-test
python usb-network/scripts/inject_usb_network.py --self-test
python usb-network/overlay/usr/local/bin/munch-usb-ctl --self-test
python usb-network/overlay/usr/local/sbin/munch-usb-daemon.py --self-test
python ops/scripts/inject_ops.py --self-test
python ops/scripts/munch_deploy.py --self-test
python ops/overlay/usr/local/bin/munch-health-doctor --self-test
```

这些检查覆盖文本格式、Python 语法、协议边界和配置一致性；真实启动、Modem 注册、屏幕显示及刷写仍需在隔离测试设备上验证。
