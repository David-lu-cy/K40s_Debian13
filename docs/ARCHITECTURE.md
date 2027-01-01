# 全栈架构与内核补丁深潜手册

本文面向开发者和 AI 维护者，描述总仓库当前代码，而不是上游 GitHub 默认分支的抽象能力。路径均相对总仓库根目录。启动与刷写命令见 [运维手册](./OPERATIONS_AND_TROUBLESHOOTING.md)，各脚本参数以 [`kernel/README.md`](../kernel/README.md) 为准。

## 1. 构建信任链与运行时拓扑

`kernel/scripts/resolve_kernel_source.sh` 在临时 `build/linux` 中初始化 Git 仓库，按 tag 获取上游 stable Linux，并把解析出的提交与固定 SHA 比较：

- 默认 `KERNEL_TAG=v7.4`。
- 固定提交 `87b69755cfd30f028f8f8822a7f1ea88036f7d88`。
- 默认 `KERNEL_PATCH_SETS="device cachy"`；`device` 必须存在，`mglru` 默认不启用。
- 按完整文件名的全局 `NNNN` 顺序执行 `git am`，不是逐个目录独立应用。缺号 `0027` 是现有编号事实。
- `munch_defconfig` 后再运行 `scripts/config` 和 `olddefconfig`，逐项检查关键 Kconfig 是否被依赖裁掉。

本次内核审计锚定 [`b393de8`](https://github.com/David-lu-cy/k40s-mainline-linux/commit/b393de8cc9c004ee9f03107b9d804e9c4f471f68) 与 [CI 52156854520](https://github.com/David-lu-cy/k40s-mainline-linux/actions/runs/52156854520)：上游 `v7.4` 固定为 `87b69755cfd30f028f8f8822a7f1ea88036f7d88`，实际应用 123 个 device 和 19 个 cachy 补丁，33 个可选 mglru 补丁未应用，因为内核自带 MGLRU 已启用。包内 431 个 `.ko` 的 vermagic 均为 `7.4.0+`，三项 bundle 产物通过 SHA256 校验。`CONFIG_MODVERSIONS=n` 意味着相同 `7.4.0+` 字符串不能证明不同构建 ABI 相同，必须绑定 Image、DTB、initramfs、模块包哈希与构建 ID。

EDK2、GRUB、initramfs、rootfs 是独立构建阶段。EDK2 提供 12 GB UEFI 启动镜像；EFI 系统分区是位于 `super` 内的 512 MiB、4 KiB 扇区 FAT32。GRUB 负责加载内核/initramfs/DTB，并允许救援 Shell；rootfs 用 `LABEL=LINUX_ROOT` 定位，不绑定易变化的块设备序号。

```mermaid
flowchart LR
    subgraph Host["宿主机 / CI"]
        SRC["固定 Linux v7.4 提交"] --> PATCH["git am: device + cachy<br/>可选 mglru"]
        PATCH --> CFG["munch_defconfig + Kconfig 加固"]
        CFG --> IMG["Image + modules + DTB"]
        FW["本机 firmware 备份<br/>pack_local_firmware.py"] --> OVERLAY["rootfs overlay"]
        DASH["Dashboard 构建器"] --> OVERLAY
        DOCKER["Docker 注入器"] --> OVERLAY
        RD["Remote Desktop 注入器"] --> OVERLAY
        USB["USB Network 注入器"] --> OVERLAY
        OPS["Ops 运维注入器"] --> OVERLAY
    end
    IMG --> ESP["super / FAT32 EFI"]
    OVERLAY --> ROOT["Debian 13 rootfs"]
    ESP --> BOOT["EDK2 → GRUB → Linux"]
    ROOT --> BOOT
```

## 2. Kconfig 定制项详解

下表归纳 `resolve_kernel_source.sh` 的显式配置。`=m` 项还需要随内核安装匹配模块，不能只替换 `Image`。

| 领域 | 关键配置 | 设计目的与约束 |
| --- | --- | --- |
| 启动与根文件系统 | `EFI_STUB`、`BLK_DEV_INITRD`、`DEVTMPFS_MOUNT`、`SCSI_UFS_QCOM`、`EXT4_FS`、`VFAT_FS` | EFI 直接启动能力、早期用户空间、UFS 与 ext4/VFAT 支持 |
| 启动参数 | `CMDLINE_FORCE=n`，固定 `CMDLINE` | 保留 GRUB 对 root、cgroup 和救援参数的控制；构建末尾再次拒绝 `CMDLINE_FORCE=y` |
| cgroup v2 | `CGROUPS`、`MEMCG`、`CPUSETS`、`CGROUP_PIDS`、`CGROUP_DEVICE`、`CGROUP_BPF`、`CFS_BANDWIDTH`、`BLK_CGROUP` 等 | Docker 资源控制；命令行用 `cgroup_no_v1=all` 与 `systemd.unified_cgroup_hierarchy=1` 保持统一层级 |
| 安全 | `SECCOMP`、`SECCOMP_FILTER`、`SECURITY_APPARMOR`、`SECURITY_LANDLOCK`、`USER_NS`、`KEYS` | 容器 seccomp、AppArmor、Landlock、用户命名空间与密钥管理 |
| 容器存储 | `OVERLAY_FS`、`BTRFS_FS`、`SQUASHFS`、`EROFS_FS`、`BLK_DEV_DM`、`DM_THIN_PROVISIONING`、`DM_CRYPT` | overlay2 及常见镜像/卷后端；模块与 rootfs 版本必须一致 |
| 虚拟网络 | `VETH`、`BRIDGE`、`BRIDGE_NETFILTER`、`MACVLAN`、`IPVLAN`、`VXLAN`、`TUN` | Docker bridge、容器 veth、macvlan、VPN 与隧道 |
| Netfilter/NAT | `NF_TABLES`、`NF_TABLES_INET`、`NFT_NAT`、`NFT_MASQ`、`NFT_REDIR`、`NFT_TPROXY`、`NFT_SOCKET`、`IP_SET`、xtables NAT/TPROXY | Docker 动态 NAT、透明代理、重定向和 nftables 主机防火墙 |
| Linux 7.4 兼容依赖 | `VLAN_8021Q=m`、`NETFILTER_XTABLES_LEGACY=y`、`IP_NF_IPTABLES_LEGACY=m`、`IP6_NF_IPTABLES_LEGACY=m`、`IP_VS_NFCT=y` | 满足 bridge VLAN 与 legacy iptables filter/NAT 的新依赖；`IP_VS_NFCT` 是布尔项，不能写成 `=m` |
| 网络诊断与 QoS | `INET_DIAG`、`UNIX_DIAG`、`NETLINK_DIAG`、`PACKET_DIAG`、`NET_SCH_CAKE`、`NET_SCH_FQ` | `ss` 等诊断能力，BBR/fq 与蜂窝链路队列管理 |
| VPN | `WIREGUARD`、XFRM、ESP、相关 crypto | WireGuard/IPsec 与远程维护通道 |
| 可观测性 | `IKCONFIG_PROC`、`FTRACE`、`DYNAMIC_FTRACE`、`KPROBES`、`BPF_SYSCALL`、`BPF_JIT` | `/proc/config.gz`、跟踪与 BPF 观测能力 |
| Watchdog/故障恢复 | `QCOM_WDT`、soft/hard lockup detector、`BOOTPARAM_SOFTLOCKUP_PANIC=1`、`PANIC_TIMEOUT=10` | 卡死时自动复位，减少无头服务器永久失联 |
| BTF | DWARF、`DEBUG_INFO_BTF`、`DEBUG_INFO_BTF_MODULES` | 支持 CO-RE/BTF 工具；构建需要匹配工具链和 pahole |
| USB peripheral | `USB_CONFIGFS`、`USB_CONFIGFS_NCM`、`USB_DWC3_QCOM` | `usb0` NCM 救援网络；关闭旧 gadget serial/zero 默认实现 |
| USB host | `USB_STORAGE`、`USB_UAS`、host DTB | 双 DTB 中切换主机角色，接外置存储或 USB 设备 |

### USB 双 DTB 机制

`build_uefi_and_efi_super.sh` 生成 peripheral 与 host 两种设备树。peripheral DTB 保留 `dr_mode = "peripheral"`，用于 NCM 和刷机救援；host DTB 删除 peripheral 限制并配合 VBUS 控制，使 DWC3 作为主机。切换的是启动时加载的 DTB，不是热插拔时随意改写活动设备树。切到 host 后 USB NCM/ADB 等外设能力随角色消失，应先准备 SSH 或本机控制台。

## 3. SDX55M 数据、IMS 与短信

### 3.1 启动顺序

1. `munch-tqftpserv-v3.service` 在 QRTR 上发布 service 4096 v3，向 Modem 提供 `/readonly/firmware/...` 和受限 `/readwrite/...` TFTP。
2. `munch-sdx55-boot.service` 的 `prepare` 建立 RAM 运行目录、镜像映射和 EFS 目录，`sdx55-boot -M -m ... -e ...` 完成无本地闪存 Modem 的 Sahara 引导与只读 NV/EFS 代理。
3. `munch-modem-daemon.service` 发布 IMSD service 770 v1，同时处理 WDS、NAS 和 WMS。
4. `munch-modem.service` 由 `munch-modem-ctl.sh start` 建立基础 IPv4 bearer；它依赖上述服务，失败有重启上限。
5. NetworkManager/systemd-resolved 管理基础接口之外的系统网络和 DNS；脚本设置默认路由与 MTU，避免明文 HTTP 对时依赖。

### 3.2 数据与 IMS 状态机

`munch-modem-daemon.py` 通过 `libqrtr.so.1` 和 `AF_QIPCRTR` 直接处理 QMI：

- NAS service 3：读取注册状态、无线接入技术、MCC/MNC；NR RAT 12 标识 5G。
- WDS service 1：基础 IPv4 与持久 IPv6 共用 mux 8 和 `rmnet_data0`。IPv6 失败采用 15 至 120 秒退避，不阻塞 IMS/WMS 主循环。
- IMSD service 770：解码 81voltd START/STOP 请求，兼容 1/2 字节 APN 长度。IPv4 IMS 使用 mux 10/`rmnet_ims0`，IPv6 IMS 使用 mux 11/`rmnet_ims1`，最多 8 个本地连接 ID。
- 建立 bearer 后回送 START 响应，再广播 connection changed indication；收到 WDS 断开或 STOP 后关闭句柄并广播失败状态。
- IMS 不设默认路由，只提供 Modem 内 VoLTE/VoNR/SMSoIP 专用 bearer，避免覆盖用户数据路由。

APN 优先级为显式配置 `APN`、`/run/munch-modem/resolved.env` 的 `RESOLVED_APN`、NAS PLMN 映射，未知 PLMN 最后使用 `3gnet`。MTU 只接受 1280–1500，否则回退到配置的 1400。不要把 IMS 当公网接口做 NAT 或端口转发。

### 3.3 SMS 状态机

- WMS 路由使用 `store-and-notify`，注册 MT indication，发送 RP-SMMA/memory available。
- 同时支持 storage indication 读取 UIM/NV slot 和 transfer-route MT-SMS；后者及时 ACK。
- 300 秒轮询补偿丢失 indication；`seen_slots` 防止重复，消失的 slot 会从集合清理以允许复用。
- 解码 GSM-7（含扩展表）、UCS-2 和 UTF-8；拼接 IEI `0x00` 的 8 位引用与 `0x08` 的 16 位引用。
- 收件箱只保留最新 30 条，去重键保留最近 200 个；NV 中已完成的普通短信仅保留少量，避免 11 个槽位耗尽。
- 收件箱和状态用临时文件加 `os.replace` 原子替换。权限优先为 root:`munch-dash`、0640；无该组时退回 0600。日志不记录号码和短信正文，`--debug-pdu` 才会写原始 PDU，生产环境不要开启。

### 3.4 毛玻璃短信抽屉与公开数据隔离

Dashboard 后端同时缓存完整快照和公开快照，公开版本强制把 `sms` 置为空数组。只有受信本机 Kiosk 或带有效 Bearer token 的请求能取得最多 5 条短信；Modem 持久收件箱最多保留 30 条。前端“短信 / 扩展”抽屉以 `role=dialog` 管理焦点，远端令牌只保存在页面内存中，清除令牌会立即清空已渲染内容。

前端从验证码、校验码、动态码、code、OTP、PIN 等关键词附近提取 4–8 位字母数字组合，提供一键复制；卡片通过 DOM 节点与文本内容构造，不把短信交给 `innerHTML`，因此短信正文不能注入 HTML。公开验收只检查 `sms == []` 和条数，不能为了截图把真实号码、验证码或正文写入文档。

### 3.5 多平台短信 Webhook

`_record_sms()` 在原子保存收件箱后启动守护线程，避免网络投递阻塞 QMI 主循环。配置字段为 `SMS_WEBHOOK_URL`、`MUNCH_WEBHOOK_FORMAT` 和 `MUNCH_WEBHOOK_CHAT_ID`：

| 格式 | 自动识别 / 载荷 | 投递语义 |
| --- | --- | --- |
| `bark` | `api.day.app` 或 `/bark`；`title`、`body`、`group=K40S-SMS` | 推送到 Bark |
| `gotify` | `/message?token=`；`title`、`message`、`priority=8` | 推送到 Gotify，URL 中令牌不得写日志 |
| `telegram` | `api.telegram.org/bot`；`text` 与 `chat_id` | `chat_id` 可来自 URL 查询参数或独立配置 |
| `auto` / 其他 | 未匹配时沿用原始短信字典 | 通用 JSON Webhook；也可显式指定格式覆盖自动识别 |

每次发送超时 5 秒，首次之外最多重试 3 次，退避为 1、2、4 秒。仅网络异常、HTTP 429 和 5xx 重试，其他 4xx 直接终止；2xx 视为成功。异常路径不打印 URL、响应正文、号码或短信内容。投递是内存中的异步任务，没有持久队列，守护进程重启可能丢失尚未完成的重试；公网投递应使用 HTTPS，并假定短信正文会离开设备。

## 4. Docker 零提权快照

`docker/overlay/usr/local/sbin/munch-docker-stats.py` 是仪表盘与 Docker daemon 之间的最小边界：

1. 通过 `/var/run/docker.sock` 请求 `/containers/json?all=1`，对运行容器再请求 `/containers/<id>/json` 获取 init PID。
2. 将结果归一化为最多 20 个容器，截断名称、镜像、状态与端口字符串，运行中容器优先排序。
3. 直接从 cgroup v2 的 `docker-<id>.scope` 读取 `memory.current`、`memory.max`、`cpu.stat`；新可见容器共享一次 150 ms CPU 采样窗口，之后按两次采样差计算并限制在 0–800%。
4. 以容器 `StartedAt`、PID 和 `/proc/<pid>` inode 组成缓存键，防止容器重启或 PID 复用后读错进程。若 `/proc/<pid>/ns/net` 与 `/proc/1/ns/net` 不是同一命名空间，则汇总 `/proc/<pid>/net/dev` 中除 `lo` 外各接口的接收字节（字段 0）和发送字节（字段 8），生成实时 `net_io`；服务使用 `PrivateNetwork`，因此必须与 init 而不是自身比较。无法读取进程网络时回退到 scope 的 `io.stat`，以 `R/W` 表示块设备 I/O。
5. 写入 `/run/munch-docker/containers.json.tmp`，chmod 0644 后 `os.replace`，读者只能看到完整旧快照或完整新快照。
6. 连接 `/events` 的 container 事件流；无运行容器时可无限等待，有运行容器时每 5 秒刷新资源数据。EOF、非 200 响应、畸形 JSON、socket 错误进入重连/重试路径。

Dashboard 的 `munch-dash` 用户只读取 JSON，不加入 `docker` 组。Docker socket 等价于 root 权限，任何用户、容器或网页都不应获得其写访问。

## 5. 无头 Wayland 桌面与 PMIC 旁路供电

### 5.1 中文 Wayland 工作站与物理屏 Chromium Kiosk 防频闪管线

`munch-desktop.service` 以 `linux:linux` 运行，systemd 建立独立的 `/run/munch-desktop`（0700）和 `/var/lib/munch-desktop`。labwc 使用 `WLR_BACKENDS=headless`、pixman 和 `WLR_LIBINPUT_NO_DEVICES=1` 创建虚拟 HEADLESS/NOOP 输出；会话优先启用 `zh_CN.UTF-8`，同步 `Munch-Dark` 窗口主题及 `/etc/munch-desktop/skel/` 下的 Fontconfig、GTK 3/4、Foot、Fuzzel 默认配置，并通过 `munch-browser` 包装器提供原生 Wayland 中文 Chromium、PCManFM、Mousepad、btop 与 `wl-clipboard` 双向剪贴板支持。

物理屏 Kiosk（`munch-kiosk-launch.sh`）在独立 `cage` 会话中运行，与远程桌面完全隔离输出、输入设备与背光状态。为根治 AMOLED 局部刷新与合成器抖动导致的频闪，前后端采用协同防频闪管线：

- 启动器优先选择原生 Wayland `chromium`（具备 `/dev/dri/renderD128` 时启用 Adreno 650 GPU 光栅化与 zero-copy，否则自动回退 `--disable-gpu` 或 `cog` DMA-BUF/软件渲染），并对 `/run/munch-dashboard/state` 的 DPMS 开关与 90°/270° 旋转施加 2 秒最小切换防抖窗口；`ScreenGuard` 在息屏后 1.5 秒内忽略合成器回流引发的假触控唤醒。
- 前端将仪表盘视口严格锁定为 `873x393` 一屏裁剪层，隔离动画合成层、移除秒针高频 `backdrop-filter`、将防烧屏像素微移取整为整数像素、对非时钟页采用静态背景，并在 `/api/control` 写入后维持 2500ms 本地状态保护窗口，消除乐观 UI 回跳。

启动器以 root 执行的 `--init` 阶段保留或生成 16 位十六进制密码、RSA 私钥和 TLS 证书，密码与私钥为 root:linux 0640。用户会话内用文件锁防止重复启动 waybar/wayvnc，读取保存的显示模式，并同步 labwc 默认配置；用户已修改的配置和符号链接会保留。Waybar 顶栏左侧提供快捷启动坞，右侧显示 CPU、内存、最高 SoC 热区温度、5G/USB 地址、电池与旁路状态。

`munch-desktop-ctl` 是唯一日常控制入口：

- `status [--json]`：只输出服务、labwc/wayvnc/waybar、监听、认证、实际/配置模式和凭据就绪布尔值，不泄露密码。
- `apps [--json]`：探测工作站快捷方式对应的浏览器、文件管理器、文本编辑器与系统监控二进制就绪状态。
- `mode [WxH@Hz]`：原子保存 `/var/lib/munch-desktop/mode`，并通过 `wlr-randr` 只切换 HEADLESS/NOOP 输出；失败时保留配置供下次启动。
- `password show|rotate|set`：只有该子命令显示或修改秘密，轮换后需 `restart` 才生效。
- `restart`：重启整个远程桌面会话，不影响物理 Kiosk。

独立安装默认绑定回环；K40S 镜像默认可绑定 `::` 或 `0.0.0.0`，由 nftables 仅放行 USB 与可信隧道。`MUNCH_DESKTOP_AUTH=0` 会被强制钳制到回环地址。VNC 的密码、RSA 私钥、TLS 私钥和运行时 `wayvnc.conf` 均不得进入公开文档或 Git。

### 5.2 `munch-charge-guard` 的 VSYS 旁路机制

守护进程读取 `bq27z561-0` 电量/温度和 `pm8150b-charger` 状态，默认每 30 秒执行一次：

1. 电量达到 60% 或电池温度达到 42°C 时，向 charger `status` 写入 `Not charging`，停止电池充电。
2. 只有电量回落至 45% 以下且温度不高于 39°C 才写入 `Charging` 恢复，形成 15% 滞回，避免阈值附近反复切换。
3. 内核补丁 `0177` 在 `smb5_init_seq` 锁定 `CHGR_CFG2` 软件寄存器控制（`CHARGING_ENABLE_CMD` `0x42`），并在驱动内通过 `charge_lock` 与 `user_charging_disabled` 序列化温控轮询，防止温度区变化覆盖用户停充指令；同时 `munch-charge-guard` 停充期间保持重申 `Not charging` 并支持 `desk60` / `travel100` 双模式动态切换。
4. 不设置 `USBIN_SUSPEND`，USB VBUS 输入仍向 PMIC VSYS 供电，USB NCM 也不断开；停充且充电器在线时上报 `bypass_active=true`，即“电池不充电、系统由输入经 VSYS 直供”。
5. `/run/munch-power/charge_guard.json` 通过临时文件加 `os.replace` 原子发布模式、阈值、循环次数和健康度。低权限 `munch-dashboard` 通过最小白名单 Unix Socket 服务 `munch-control-helper` 执行 `/api/control`（三档能效、充电模式、背光、手电筒、USB 5G 共享开关），通过 `/api/hub`（及宿主机 `push_host_companion.py`）持久化桌面伴侣名片、日历日程与实时 LRC 歌词，并通过零依赖引擎 `munch_gtasks.py` 提供 `/api/tasks`（离线乐观队列 CRUD、OAuth 刷新与宿主机 `sync_google_tasks.py` 桥接同步，脱敏存储于 `/var/lib/munch-dashboard/`）。

该机制依赖实际 PMIC/电量计 sysfs 契约，不能用服务 `active` 代替硬件状态验收。异常时应同时检查 `capacity`、`temp`、`online`、`status` 与快照时间戳，不要手工挂起 USB 输入来模拟停充。

### 5.3 USB NCM 固定地址、链路自愈与按需 5G 共享

`usb-network/` 将 USB Type-C 管理链路与按需网络共享解耦为三层组件：

- `munch-usb-gadget.sh`：从 `/etc/munch-usb/mac.env` 或 `/etc/machine-id` SHA-256 派生固定单播 MAC，在 ConfigFS 写入 Microsoft OS Descriptors（`MSFT100` / `compatible_id=WINNCM`）使 Windows 11 免驱匹配原生 NCM；内置在线防解绑保护，UDC 已绑定且未传入 `--force-rebind` 时仅校正接口地址与队列参数，绝不中断当前 SSH 会话。
- `munch-usb-ctl`：设置 `txqueuelen 2000`、`fq` 队列、GRO/GSO 及骁龙 870 大核（CPU 4–6，掩码 `0x70`）RPS/XPS 与 DWC3 IRQ 亲和性；切换共享时通过独立 `table inet munch_usb_nat` 执行原子替换与 TCP MSS 钳制，不触碰主机 `inet filter` 或 Docker 动态表，并将状态快照发布至 `/run/munch-usb/status.json`。
- `munch-usb-daemon.py`（由 `munch-usb-dhcp.service` 托管）：每 0.4 秒巡检 UDC/carrier/IPv4 地址并在异常时瞬时自愈；托管 `dnsmasq`（缺失时自动回退内置绑定 `usb0` 的纯 Python DHCPv4 服务）。默认 `routerless` 模式通过空 Option 3/6 抑制网关与 DNS 下发，确保电脑原有 Wi-Fi 上网不受劫持；开启 `tethering` 后切换为下发 `172.16.42.1` 网关并经手机 5G/Wi-Fi 出口转发。

### 5.4 宿主机热部署、健康医生与 Tailscale 组网

`ops/` 提供面向无人值守长期运行的运维闭环：

- `ops/scripts/munch_deploy.py` 与设备端接收器 `apply_overlay.py`：在宿主机内存中按 `kernel -> docker -> remote-desktop -> usb-network -> ops` 合并 overlay（可选调用 `build_dashboard.py` 在临时目录打包私有壁纸），经单条 SSH 通道校验 SHA256、排除受保护凭据文件（VNC 密钥/密码、Dashboard token、Google Tasks 凭据、固定 MAC），在同一目标文件系统暂存后原子 `os.replace`，失败逆序回滚，并仅对活跃服务执行安全热重载，全程不解绑 UDC 或重启 SSH。
- `munch-health-doctor`（配合 `munch-health-doctor.timer` 每 15 分钟只读巡检）：对 `power`、`usb`、`mobile`、`storage`、`display`、`services` 六大维度等权计分（0–100），支持 `heal` 对白名单业务服务执行有限自愈，以及 `scene dorm|travel` 一键联动充电上限、CPU 能效与免抢网关模式。
- `munch-install-tailscale.sh` 与 `munch-tailscale-router.service`：强制校验 `/etc/nftables.conf` 与线上 `input` 默认 `drop` 策略及 Tailscale GPG 主密钥指纹（`2596A99EAAB33821893C0A79458CA832957F5868`），可选将 `172.16.42.0/24` 作为子网路由安全发布至个人 tailnet。

## 6. nftables 公网边界与 MSS

`kernel/overlay/etc/nftables.conf` 仅替换 `inet filter`，避免 `flush ruleset` 删除 Docker 动态 NAT/bridge 表：

- `input`、`forward` 默认 drop，`output` 默认 accept。
- 回环与 `usb0` 用于本机及救援访问；SSH/VNC/Dashboard 只从 Tailscale/WireGuard 通配接口放行。
- Docker bridge 仅放行宿主机 DNS 转发；Wi-Fi/LAN 访问必须按明确子网另行开启。
- 5G `rmnet_data0` 没有管理端口或 Docker published port 的 accept 规则，因此 `docker run -p` 不会自动穿透主机 forward 策略。
- `forward` 对 TCP SYN 按出口路由 MTU 动态设置 MSS，缓解蜂窝 MTU 1400 下 PMTUD 黑洞；该规则不替代正确的接口 MTU。
- 修改后先 `nft -c -f /etc/nftables.conf`，再重载。不要让远程改防火墙的操作切断唯一 SSH 通道。

## 7. 内核审计结论的落地边界

`b393de8` 审计确认 GRUB 有 4 个入口，默认 peripheral 与 OTG host 两份 DTB 仅 USB `dr_mode` 不同；UFS、ext4、VFAT、DWC3 QCOM 和 NCM 均内建。Image SHA256 为 `e49af9d51a7c0fa58922998c35f2ea941a84e54cf962df3f8d53eef4e9e52ebf`，内嵌 IKCONFIG 原始配置 SHA256 为 `6879f7df149a9c7ead78a07c73517207fb581403f1b18de9594271911b505f9e`，可用于确认审计和部署是否仍是同一构建。

| 审计项 | 当前事实与维护要求 |
| --- | --- |
| 首次登录与救援 | 无公钥镜像仍有强制改密的初始凭据；主动 USB 救援终端无认证。交付前使用设备专属公钥，保留离线恢复路径，不把救援入口暴露到非 USB 网络。 |
| LSM | 配置列表写有 AppArmor、Landlock、Yama、Lockdown、LoadPin、SafeSetID、BPF LSM，但镜像只编入前两者。需要其余 LSM 时必须对齐编译配置、断言与 `/sys/kernel/security/lsm` 实测。 |
| 内核加固 | KASLR、严格 RWX、栈保护/清零和 seccomp 已具备；`FORTIFY_SOURCE`、`HARDENED_USERCOPY`、空闲链表加固及模块签名仍是候选，不能写成已启用。逐组试编并做硬件回归后再启用。 |
| CI ccache | 审计构建仅 15/4048 次命中（0.37%），且缓存目录未保存。工作流现已显式统一 `CCACHE_DIR=/home/runner/.ccache` 并支持 `run_id` 增量缓存保存；这不改变内核功能。 |
| 输入与 Modem 唤醒 | 运行时已合入失效 evdev 描述符剔除退避、无 SIM 卡与未注册状态 NAS 查询节流，以及有 TX 无 RX 连续超时数据通道假死自动重拨保护。 |
| 性能候选 | `NR_CPUS=64`、Power-Managed Domains Test 启动参数均是独立实验项。当前仍保留 512 CPU 掩码、BORE、500 Hz、MGLRU、ZRAM、BBR/FQ/CAKE、看门狗和热管理，不因审计建议自动改变默认启动。 |

## 8. 补丁应用与阅读规则

`Subject:` 保留上游邮件标题，是每张索引行的语义依据；目标子系统结合补丁路径与 `diff --git` 目标归纳。`device` 是硬件/配置必需组，`cachy` 改变调度与内存调优，`mglru` 触及核心 MM 和 zram，启用前必须单独构建、启动和压力测试。

`.patch` 是邮件格式补丁，正文空白属于 diff 语义，不能像 Markdown 一样机械裁剪尾随空格。修改补丁后必须重跑从固定上游提交开始的完整 `git am`，不能只在已修改源码树中检查语法。

## 9. 全量补丁索引（176 项）

以下表格由补丁邮件头生成。每一行对应仓库内一个 `.patch` 文件；“注意事项”标明其集成边界，具体变更以补丁 diff 为准。

## 9.1 device 补丁集

| 编号与文件 | 目标子系统 | 解决的问题 / 变更 | 注意事项 |
| --- | --- | --- | --- |
| `0001-dt-bindings-arm-qcom-Add-Xiaomi-POCO-F4.patch` | 设备树绑定 | dt-bindings: arm: qcom: Add Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0002-dt-bindings-input-touchscreen-Add-FocalTech-FT3658U.patch` | 设备树绑定 | dt-bindings: input: touchscreen: Add FocalTech FT3658U | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0003-Input-Add-driver-for-the-FocalTech-FT3658U-touchscreen.patch` | 输入 / 触控 / 指纹 | Input: Add driver for the FocalTech FT3658U touchscreen | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0004-dt-bindings-display-panel-Add-the-panel-of-the-Xiaomi-POCO-F.patch` | 设备树绑定 | dt-bindings: display: panel: Add the panel of the Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0005-drm-panel-Add-driver-for-the-panel-of-the-Xiaomi-POCO-F4.patch` | 显示 / DRM / DSI | drm/panel: Add driver for the panel of the Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0006-dt-bindings-power-supply-qcom-pmi8998-charger-add-SMB5-PMICs.patch` | 设备树绑定 | dt-bindings: power: supply: qcom,pmi8998-charger: add SMB5 PMICs | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0007-power-supply-qcom-smbx-add-SMB5-support.patch` | 电源 / 充电 / 稳压器 | power: supply: qcom_smbx: add SMB5 support | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0008-power-supply-qcom-smbx-Do-not-log-unknown-properties.patch` | 电源 / 充电 / 稳压器 | power: supply: qcom_smbx: Do not log unknown properties | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0009-dt-bindings-power-supply-qcom-pmi8998-charger-Add-the-fuel-g.patch` | 设备树绑定 | dt-bindings: power: supply: qcom,pmi8998-charger: Add the fuel gauge | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0010-dt-bindings-usb-qcom-dwc3-Add-extcon.patch` | 设备树绑定 | dt-bindings: usb: qcom,dwc3: Add extcon | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0011-power-supply-qcom-smbx-Add-Quick-Charge-and-battery-temperat.patch` | 电源 / 充电 / 稳压器 | power: supply: qcom_smbx: Add Quick Charge and battery temperature limits | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0012-ASoC-dt-bindings-Add-NXP-TFA9874.patch` | 设备树绑定 | ASoC: dt-bindings: Add NXP TFA9874 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0013-ASoC-codecs-Add-driver-for-the-NXP-TFA9874-speaker-amplifier.patch` | 音频 / QDSP6 | ASoC: codecs: Add driver for the NXP TFA9874 speaker amplifier | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0014-ASoC-qcom-q6afe-Handle-the-response-to-a-devote-request.patch` | 音频 / QDSP6 | ASoC: qcom: q6afe: Handle the response to a devote request | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0015-ASoC-qcom-q6asm-dai-Use-S32-LE-for-24-bit-samples.patch` | 音频 / QDSP6 | ASoC: qcom: q6asm-dai: Use S32_LE for 24 bit samples | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0016-ASoC-qcom-sm8250-Switch-off-the-MI2S-bit-clock-after-use.patch` | 音频 / QDSP6 | ASoC: qcom: sm8250: Switch off the MI2S bit clock after use | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0017-ASoC-qcom-qdsp6-Allow-96-kHz-and-32-bits-on-tertiary-MI2S.patch` | 音频 / QDSP6 | ASoC: qcom: qdsp6: Allow 96 kHz and 32 bits on tertiary MI2S | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0018-ASoC-qcom-qdsp6-Add-custom-topologies-and-module-parameters-.patch` | 音频 / QDSP6 | ASoC: qcom: qdsp6: Add custom topologies and module parameters for ports | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0019-ASoC-dt-bindings-qcom-q6dsp-lpass-ports-Add-speaker-protecti.patch` | 设备树绑定 | ASoC: dt-bindings: qcom,q6dsp-lpass-ports: Add speaker protection | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0020-ASoC-qcom-q6afe-dai-Run-the-speaker-protection-of-the-DSP.patch` | 音频 / QDSP6 | ASoC: qcom: q6afe-dai: Run the speaker protection of the DSP | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0021-ASoC-dt-bindings-qcom-sm8250-Add-the-sound-card-of-the-Xiaom.patch` | 设备树绑定 | ASoC: dt-bindings: qcom,sm8250: Add the sound card of the Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0022-ASoC-qcom-sm8250-Use-96-kHz-and-32-bits-on-the-Xiaomi-POCO-F.patch` | 音频 / QDSP6 | ASoC: qcom: sm8250: Use 96 kHz and 32 bits on the Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0023-bus-mhi-host-pci-generic-Add-SDX55M-without-flash.patch` | SDX55M / MHI / QRTR | bus: mhi: host: pci_generic: Add SDX55M without flash | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0024-bus-mhi-host-Add-character-devices-for-the-Sahara-and-EFS-ch.patch` | SDX55M / MHI / QRTR | bus: mhi: host: Add character devices for the Sahara and EFS channels | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0025-dt-bindings-regulator-Add-the-modem-power-on-sequence-of-Xia.patch` | 设备树绑定 | dt-bindings: regulator: Add the modem power-on sequence of Xiaomi phones | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0026-regulator-Add-the-modem-power-on-sequence-of-Xiaomi-phones.patch` | 电源 / 充电 / 稳压器 | regulator: Add the modem power-on sequence of Xiaomi phones | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0028-net-qrtr-mhi-Let-the-SDX55M-say-HELLO-first.patch` | SDX55M / MHI / QRTR | net: qrtr: mhi: Let the SDX55M say HELLO first | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0029-arm64-dts-qcom-pm8150b-Add-the-charger.patch` | munch / Qualcomm DTS | arm64: dts: qcom: pm8150b: Add the charger | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0030-arm64-dts-qcom-sm8250-Drop-the-DMA-pool-of-the-ADSP-remote-h.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250: Drop the DMA pool of the ADSP remote heap | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0031-arm64-dts-qcom-sm8250-Add-the-path-from-the-GPU-to-the-memor.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250: Add the path from the GPU to the memory | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0032-arm64-dts-qcom-Add-Xiaomi-POCO-F4.patch` | munch / Qualcomm DTS | arm64: dts: qcom: Add Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0033-media-i2c-ov8856-Report-the-media-bus-format-that-was-set.patch` | 摄像头 / CAMSS | media: i2c: ov8856: Report the media bus format that was set | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0034-arm64-dts-qcom-sm8250-xiaomi-munch-Add-the-ultrawide-camera.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Add the ultrawide camera | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0035-media-qcom-camss-csiphy-3ph-Fix-lane-mask-calculation.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Fix lane mask calculation | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0036-media-qcom-camss-csiphy-Introduce-PHY-configuration.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy: Introduce PHY configuration | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0037-media-qcom-camss-csiphy-3ph-Use-odd-bits-for-configuring-C-P.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Use odd bits for configuring C-PHY lanes | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0038-media-qcom-camss-Prepare-CSID-for-C-PHY-support.patch` | 摄像头 / CAMSS | media: qcom: camss: Prepare CSID for C-PHY support | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0039-media-qcom-camss-Initialize-lanes-after-lane-configuration-i.patch` | 摄像头 / CAMSS | media: qcom: camss: Initialize lanes after lane configuration is available | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0040-media-qcom-camss-csiphy-3ph-Add-Gen2-v1-1-MIPI-CSI-2-C-PHY-i.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Add Gen2 v1.1 MIPI CSI-2 C-PHY init | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0041-media-qcom-camss-csiphy-3ph-Update-Gen2-v1-1-MIPI-CSI-2-C-PH.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Update Gen2 v1.1 MIPI CSI-2 C-PHY init | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0042-media-qcom-camss-Account-for-C-PHY-when-calculating-link-fre.patch` | 摄像头 / CAMSS | media: qcom: camss: Account for C-PHY when calculating link frequency | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0043-media-qcom-camss-Enable-C-PHY-where-available.patch` | 摄像头 / CAMSS | media: qcom: camss: Enable C-PHY where available | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0044-media-qcom-camss-Program-CSIPHY-common-control-registers.patch` | 摄像头 / CAMSS | media: qcom: camss: Program CSIPHY common control registers | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0045-media-qcom-camss-Prepare-CSID-for-C-PHY-support-in-gen3.patch` | 摄像头 / CAMSS | media: qcom: camss: Prepare CSID for C-PHY support in gen3 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0046-media-qcom-camss-Add-sa8775p-C-PHY-3ph-lane-config.patch` | 摄像头 / CAMSS | media: qcom: camss: Add sa8775p C-PHY 3ph lane config | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0047-media-qcom-camss-Add-sa8300-C-PHY-3ph-lane-config.patch` | 摄像头 / CAMSS | media: qcom: camss: Add sa8300 C-PHY 3ph lane config | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0048-media-qcom-camss-Dynamic-data-rate-specific-C-PHY-register-s.patch` | 摄像头 / CAMSS | media: qcom: camss: Dynamic data-rate specific C-PHY register settings | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0049-media-qcom-camss-validate-local-remote-endpoint-bus-type.patch` | 摄像头 / CAMSS | media: qcom: camss: validate local/remote endpoint bus-type | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0050-media-qcom-camss-vfe-Set-the-rate-of-the-camera-NoC-clock-on.patch` | 摄像头 / CAMSS | media: qcom: camss: vfe: Set the rate of the camera NoC clock on SM8250 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0051-media-qcom-camss-csiphy-3ph-Compare-the-C-PHY-tables-with-th.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Compare the C-PHY tables with the symbol rate | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0052-media-qcom-camss-csiphy-3ph-Add-the-C-PHY-setup-of-SM8250.patch` | 摄像头 / CAMSS | media: qcom: camss: csiphy-3ph: Add the C-PHY setup of SM8250 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0053-dt-bindings-i2c-qcom-cci-Add-the-supply-of-the-bus.patch` | 设备树绑定 | dt-bindings: i2c: qcom-cci: Add the supply of the bus | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0054-i2c-qcom-cci-Enable-the-supply-of-the-bus.patch` | 硬件使能 / 内核基础设施 | i2c: qcom-cci: Enable the supply of the bus | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0055-dt-bindings-media-i2c-Add-OmniVision-OV64B40.patch` | 设备树绑定 | dt-bindings: media: i2c: Add OmniVision OV64B40 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0056-media-i2c-Add-a-driver-for-OmniVision-OV64B40.patch` | 摄像头 / CAMSS | media: i2c: Add a driver for OmniVision OV64B40 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0057-arm64-dts-qcom-sm8250-xiaomi-munch-Add-the-main-camera.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Add the main camera | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0058-arm64-dts-qcom-sm8250-xiaomi-munch-Enable-the-sensor-process.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Enable the sensor processor | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0059-firmware-qcom-scm-do-not-WARN-on-an-unsupported-qseecom-call.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: do not WARN on an unsupported qseecom call | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0060-firmware-qcom-scm-add-QSEECom-app-loading-and-listener-servi.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: add QSEECom app loading and listener services | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0061-tee-add-Qualcomm-QSEECOM-TEE-driver.patch` | TEE / SCM / 固件加载 | tee: add Qualcomm QSEECOM TEE driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0062-firmware-qcom-scm-add-QSEECom-app-shutdown.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: add QSEECom app shutdown | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0063-tee-qseecom-unload-an-application-when-its-load-session-clos.patch` | TEE / SCM / 固件加载 | tee: qseecom: unload an application when its load session closes | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0064-tee-qseecom-reject-a-request-too-short-for-the-address-it-mu.patch` | TEE / SCM / 固件加载 | tee: qseecom: reject a request too short for the address it must carry | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0065-Documentation-tee-document-the-QSEECOM-driver.patch` | TEE / SCM / 固件加载 | Documentation: tee: document the QSEECOM driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0066-tee-qseecom-replace-a-stale-registry-entry-instead-of-shadow.patch` | TEE / SCM / 固件加载 | tee: qseecom: replace a stale registry entry instead of shadowing it | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0067-tee-qseecom-require-CAP-SYS-ADMIN-to-open-the-privileged-dev.patch` | TEE / SCM / 固件加载 | tee: qseecom: require CAP_SYS_ADMIN to open the privileged device | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0068-firmware-qcom-scm-verify-the-image-really-is-TZ-memory.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: verify the image really is TZ memory | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0069-firmware-qcom-scm-do-not-truncate-the-listener-id.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: do not truncate the listener id | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0070-tee-qseecom-drop-the-references-the-core-took-before-replaci.patch` | TEE / SCM / 固件加载 | tee: qseecom: drop the references the core took before replacing a parameter | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0071-tee-qseecom-only-free-a-listener-once-TZ-has-let-go-of-it.patch` | TEE / SCM / 固件加载 | tee: qseecom: only free a listener once TZ has let go of it | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0072-tee-qseecom-refuse-an-invoke-that-cannot-be-staged-rather-th.patch` | TEE / SCM / 固件加载 | tee: qseecom: refuse an invoke that cannot be staged, rather than sending it | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0073-tee-qseecom-unregister-the-device-whose-registration-failed.patch` | TEE / SCM / 固件加载 | tee: qseecom: unregister the device whose registration failed | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0074-tee-qseecom-say-why-qcom-mdt-load-is-not-the-missing-piece.patch` | TEE / SCM / 固件加载 | tee: qseecom: say why qcom_mdt_load() is not the missing piece | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0075-Documentation-tee-say-what-the-copy-through-guarantee-actual.patch` | TEE / SCM / 固件加载 | Documentation: tee: say what the copy-through guarantee actually is | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0076-tee-qseecom-describe-the-two-struct-members-kernel-doc-was-m.patch` | TEE / SCM / 固件加载 | tee: qseecom: describe the two struct members kernel-doc was missing | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0077-tee-qseecom-record-that-the-image-layout-was-tested-not-infe.patch` | TEE / SCM / 固件加载 | tee: qseecom: record that the image layout was tested, not inferred | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0078-tee-qseecom-unload-an-application-that-could-not-be-handed-t.patch` | TEE / SCM / 固件加载 | tee: qseecom: unload an application that could not be handed to anyone | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0079-tee-qseecom-do-not-let-a-session-outlive-the-application-it-.patch` | TEE / SCM / 固件加载 | tee: qseecom: do not let a session outlive the application it names | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0080-tee-qseecom-use-the-facilities-the-kernel-already-has.patch` | TEE / SCM / 固件加载 | tee: qseecom: use the facilities the kernel already has | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0081-tee-qseecom-do-not-sleep-inside-the-supplicant-s-wait-condit.patch` | TEE / SCM / 固件加载 | tee: qseecom: do not sleep inside the supplicant's wait condition | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0082-tee-qseecom-allow-only-one-supplicant-at-a-time.patch` | TEE / SCM / 固件加载 | tee: qseecom: allow only one supplicant at a time | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0083-tee-qseecom-refuse-an-answer-to-a-request-that-has-moved-on.patch` | TEE / SCM / 固件加载 | tee: qseecom: refuse an answer to a request that has moved on | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0084-firmware-qcom-scm-answer-a-listener-before-abandoning-it.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: answer a listener before abandoning it | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0085-tee-qseecom-allocate-through-the-core-s-dynamic-shm-helper.patch` | TEE / SCM / 固件加载 | tee: qseecom: allocate through the core's dynamic shm helper | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0086-Documentation-tee-the-supplicant-s-blast-radius-and-what-a-f.patch` | TEE / SCM / 固件加载 | Documentation: tee: the supplicant's blast radius, and what a failed unload strands | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0087-MAINTAINERS-add-the-Qualcomm-QSEECOM-TEE-driver.patch` | TEE / SCM / 固件加载 | MAINTAINERS: add the Qualcomm QSEECOM TEE driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0088-soc-qcom-mdt-loader-assemble-an-image-as-one-contiguous-blob.patch` | TEE / SCM / 固件加载 | soc: qcom: mdt_loader: assemble an image as one contiguous blob | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0089-tee-qseecom-load-the-image-from-firmware-not-from-user-space.patch` | TEE / SCM / 固件加载 | tee: qseecom: load the image from firmware, not from user space | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0090-tee-qseecom-drop-every-parameter-s-reference-before-refusing.patch` | TEE / SCM / 固件加载 | tee: qseecom: drop every parameter's reference before refusing a receive | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0091-tee-qseecom-allow-one-receiver-not-one-opener-on-the-supplic.patch` | TEE / SCM / 固件加载 | tee: qseecom: allow one receiver, not one opener, on the supplicant device | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0092-tee-qseecom-bind-a-supplicant-s-answer-to-the-request-it-too.patch` | TEE / SCM / 固件加载 | tee: qseecom: bind a supplicant's answer to the request it took | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0093-tee-qseecom-keep-at-most-one-registry-entry-per-application-.patch` | TEE / SCM / 固件加载 | tee: qseecom: keep at most one registry entry per application id | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0094-firmware-qcom-scm-report-the-qseecom-paths-that-leave-TZ-par.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: report the qseecom paths that leave TZ parked | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0095-Documentation-tee-what-qseecom-does-not-report-back.patch` | TEE / SCM / 固件加载 | Documentation: tee: what qseecom does not report back | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0096-tee-qseecom-reference-count-applications-instead-of-giving-t.patch` | TEE / SCM / 固件加载 | tee: qseecom: reference-count applications instead of giving them an owner | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0097-tee-qseecom-say-why-this-driver-exists-alongside-QTEE.patch` | TEE / SCM / 固件加载 | tee: qseecom: say why this driver exists alongside QTEE | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0098-tee-qseecom-restate-why-this-driver-exists-as-a-case-analysi.patch` | TEE / SCM / 固件加载 | tee: qseecom: restate why this driver exists as a case analysis | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0099-Documentation-fixes.patch` | 硬件使能 / 内核基础设施 | Documentation: fixes | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0100-firmware-qcom-scm-add-QSEECOM-shared-library-loading.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: add QSEECOM shared library loading | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0101-soc-qcom-mdt-loader-assemble-ELF64-images-as-well-as-ELF32.patch` | TEE / SCM / 固件加载 | soc: qcom: mdt_loader: assemble ELF64 images as well as ELF32 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0102-tee-qseecom-load-common-libraries-and-harden-session-lifetim.patch` | TEE / SCM / 固件加载 | tee: qseecom: load common libraries and harden session lifetimes | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0103-tee-qseecom-wipe-application-invoke-staging-before-release.patch` | TEE / SCM / 固件加载 | tee: qseecom: wipe application invoke staging before release | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0104-tee-qseecom-reuse-the-device-pool-for-invoke-staging.patch` | TEE / SCM / 固件加载 | tee: qseecom: reuse the device pool for invoke staging | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0105-firmware-qcom-scm-Refuse-to-register-the-QSEECOM-RPMB-listen.patch` | TEE / SCM / 固件加载 | firmware: qcom: scm: Refuse to register the QSEECOM RPMB listener | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0106-dt-bindings-input-add-Goodix-fingerprint-sensor.patch` | 设备树绑定 | dt-bindings: input: add Goodix fingerprint sensor | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0107-input-misc-add-Goodix-SPI-fingerprint-sensor-driver.patch` | 输入 / 触控 / 指纹 | input: misc: add Goodix SPI fingerprint sensor driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0108-Documentation-input-document-the-Goodix-SPI-fingerprint-sens.patch` | 输入 / 触控 / 指纹 | Documentation: input: document the Goodix SPI fingerprint sensor driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0109-arm64-dts-qcom-sm8250-xiaomi-munch-Add-the-fingerprint-reade.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Add the fingerprint reader | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0162-drm-msm-dsi-phy-7nm-do-not-start-the-PLL-before-a-rate-is-se.patch` | 显示 / DRM / DSI | drm/msm/dsi/phy: 7nm: do not start the PLL before a rate is set | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0163-arm64-dts-qcom-sm8250-xiaomi-munch-Enable-the-video-codec.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Enable the video codec | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0164-ASoC-qdsp6-Add-shared-session-management-for-q6voice-service.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add shared session management for q6voice services | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0165-ASoC-qdsp6-Add-driver-for-Q6-Multimode-Voice-Manager-q6mvm.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add driver for Q6 Multimode Voice Manager (q6mvm) | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0166-ASoC-qdsp6-Add-driver-for-Q6-Core-Voice-Processor-q6cvp.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add driver for Q6 Core Voice Processor (q6cvp) | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0167-ASoC-qdsp6-Add-driver-for-Q6-Core-Voice-Stream-q6cvs.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add driver for Q6 Core Voice Stream (q6cvs) | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0168-ASoC-qdsp6-Add-voice-call-functionality-in-Q6-Voice-driver.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add voice call functionality in Q6 Voice driver | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0169-ASoC-qdsp6-Add-Q6-Voice-DAI-driver-v2-1.patch` | 音频 / QDSP6 | ASoC: qdsp6: Add Q6 Voice DAI driver (v2.1) | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0170-ASoC-qdsp6-q6voice-Add-getter-setter-for-rx-and-tx-ports.patch` | 音频 / QDSP6 | ASoC: qdsp6: q6voice: Add getter/setter for rx and tx ports | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0171-ASoC-qdsp6-q6voice-dai-Add-controls-for-voice-rx-and-tx-port.patch` | 音频 / QDSP6 | ASoC: qdsp6: q6voice-dai: Add controls for voice rx and tx ports | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0172-bus-mhi-host-pci-generic-Add-the-ADSP-and-voice-channels-of-.patch` | SDX55M / MHI / QRTR | bus: mhi: host: pci_generic: Add the ADSP and voice channels of the SDX55 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0173-bus-mhi-host-Add-the-MHI-satellite-for-the-ADSP.patch` | SDX55M / MHI / QRTR | bus: mhi: host: Add the MHI satellite for the ADSP | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0174-ASoC-qdsp6-q6voice-Share-the-voice-mailbox-of-an-external-mo.patch` | 音频 / QDSP6 | ASoC: qdsp6: q6voice: Share the voice mailbox of an external modem | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0175-arm64-dts-qcom-sm8250-xiaomi-munch-Add-the-voice-services.patch` | munch / Qualcomm DTS | arm64: dts: qcom: sm8250-xiaomi-munch: Add the voice services | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0176-arm64-configs-Add-a-defconfig-for-the-Xiaomi-POCO-F4.patch` | 构建配置 | arm64: configs: Add a defconfig for the Xiaomi POCO F4 | 必需硬件组；验证 DTS、固件与模块配套。 |
| `0177-power-supply-qcom-smbx-support-SMB5-charging-disable-bypass.patch` | 电源 / PM8150B SMB5 | power: supply: qcom_smbx: support SMB5 charging disable bypass | 必需硬件组；软件寄存器停充并保持 USBIN/VSYS 旁路在线。 |

## 9.2 cachy 补丁集

| 编号与文件 | 目标子系统 | 解决的问题 / 变更 | 注意事项 |
| --- | --- | --- | --- |
| `0143-Kconfig-Add-CONFIG-CACHY.patch` | 构建配置 | Kconfig: Add CONFIG_CACHY | 默认启用；与基线对比延迟和功耗。 |
| `0144-Kconfig-hz-Add-additional-timer-frequency-options.patch` | 构建配置 | Kconfig.hz: Add additional timer frequency options | 默认启用；与基线对比延迟和功耗。 |
| `0145-mm-Increase-VM-READAHEAD-PAGES-to-256K.patch` | 内存管理 / MGLRU | mm: Increase VM_READAHEAD_PAGES to 256K | 默认启用；与基线对比延迟和功耗。 |
| `0146-CACHY-mm-vmscan-Increase-vm-swappiness-to-100.patch` | 内存管理 / MGLRU | CACHY: mm/vmscan: Increase vm_swappiness to 100 | 默认启用；与基线对比延迟和功耗。 |
| `0147-CACHY-sched-fair-Tweak-EEVDF-for-interactivity.patch` | CPU 调度 / BORE | CACHY: sched/fair: Tweak EEVDF for interactivity | 默认启用；与基线对比延迟和功耗。 |
| `0148-Kconfig-Restore-CONFIG-OPTIMIZE-FOR-PERFORMANCE-O3.patch` | 构建配置 | Kconfig: Restore CONFIG_OPTIMIZE_FOR_PERFORMANCE_O3 | 默认启用；与基线对比延迟和功耗。 |
| `0149-Input-evdev-use-call-rcu-when-detaching-client.patch` | 输入 / 触控 / 指纹 | Input: evdev - use call_rcu when detaching client | 默认启用；与基线对比延迟和功耗。 |
| `0150-CACHY-Enable-background-reclaim-of-hugepages.patch` | 通用性能调优 | CACHY: Enable background reclaim of hugepages | 默认启用；与基线对比延迟和功耗。 |
| `0151-CACHY-Disable-watermark-boosting-by-default.patch` | 通用性能调优 | CACHY: Disable watermark boosting by default | 默认启用；与基线对比延迟和功耗。 |
| `0152-CACHY-Disable-proactive-compaction-by-default.patch` | 通用性能调优 | CACHY: Disable proactive compaction by default | 默认启用；与基线对比延迟和功耗。 |
| `0153-readdir-add-unlikely-hint-on-len-check.patch` | 通用性能调优 | readdir: add unlikely hint on len check | 默认启用；与基线对比延迟和功耗。 |
| `0154-sched-core-add-some-branch-hints-based-on-gcov-analysis.patch` | CPU 调度 / BORE | sched/core: add some branch hints based on gcov analysis | 默认启用；与基线对比延迟和功耗。 |
| `0155-list-Mark-some-functions-as-always-inline.patch` | 通用性能调优 | list: Mark some functions as __always_inline | 默认启用；与基线对比延迟和功耗。 |
| `0156-mm-swap-state-Disable-swap-in-readahead.patch` | 内存管理 / MGLRU | mm/swap_state: Disable swap-in readahead | 默认启用；与基线对比延迟和功耗。 |
| `0157-CACHY-Disable-DELAY-DEQUEUE.patch` | CPU 调度 / BORE | CACHY: Disable DELAY_DEQUEUE | 默认启用；与基线对比延迟和功耗。 |
| `0158-sched-fair-Avoid-redundant-updates-for-unchanged-default-sli.patch` | CPU 调度 / BORE | sched/fair: Avoid redundant updates for unchanged default slices | 默认启用；与基线对比延迟和功耗。 |
| `0159-block-return-early-when-the-elevator-doesn-t-change.patch` | 块设备调度 | block: return early when the elevator doesn't change | 默认启用；与基线对比延迟和功耗。 |
| `0160-sched-fair-do-not-scan-twice-in-detach-tasks.patch` | CPU 调度 / BORE | sched/fair: do not scan twice in detach_tasks() | 默认启用；与基线对比延迟和功耗。 |
| `0161-bore-cachy.patch` | CPU 调度 / BORE | bore-cachy | 默认启用；与基线对比延迟和功耗。 |

## 9.3 mglru 补丁集

| 编号与文件 | 目标子系统 | 解决的问题 / 变更 | 注意事项 |
| --- | --- | --- | --- |
| `0110-mm-mglru-rename-the-generation-offset-in-lru-gen-folio-seq.patch` | 内存管理 / MGLRU | mm/mglru: rename the generation offset in lru_gen_folio_seq() | 默认关闭；先做 MM/zram 压力测试。 |
| `0111-mm-memcontrol-allow-update-of-LRU-statistic-without-holding-.patch` | 内存管理 / MGLRU | mm/memcontrol: allow update of LRU statistic without holding LRU lock | 默认关闭；先做 MM/zram 压力测试。 |
| `0112-mm-memcontrol-avoid-potential-counter-leak-when-reparenting-.patch` | 内存管理 / MGLRU | mm/memcontrol: avoid potential counter leak when reparenting local stats | 默认关闭；先做 MM/zram 压力测试。 |
| `0113-mm-mglru-make-generation-page-counters-atomic.patch` | 内存管理 / MGLRU | mm/mglru: make generation page counters atomic | 默认关闭；先做 MM/zram 压力测试。 |
| `0114-mm-memcg-add-folio-based-lruvec-live-helper.patch` | 内存管理 / MGLRU | mm/memcg: add folio-based lruvec live helper | 默认关闭；先做 MM/zram 压力测试。 |
| `0115-mm-mglru-skip-the-flags-cmpxchg-when-nothing-changes.patch` | 内存管理 / MGLRU | mm/mglru: skip the flags cmpxchg when nothing changes | 默认关闭；先做 MM/zram 压力测试。 |
| `0116-mm-mglru-frequency-guided-workingset-promotion-MGLRU-FG.patch` | 内存管理 / MGLRU | mm/mglru: frequency guided workingset promotion (MGLRU-FG) | 默认关闭；先做 MM/zram 压力测试。 |
| `0117-mm-mglru-make-folio-lru-referenced-times-count-a-generic-API.patch` | 内存管理 / MGLRU | mm/mglru: make folio lru referenced times count a generic API | 默认关闭；先做 MM/zram 压力测试。 |
| `0118-mm-mglru-move-add-del-LRU-size-accounting-out-of-lru-gen-upd.patch` | 内存管理 / MGLRU | mm/mglru: move add/del LRU size accounting out of lru_gen_update_size() | 默认关闭；先做 MM/zram 压力测试。 |
| `0119-mm-mglru-gup-mark-folios-referenced-via-a-fast-helper.patch` | 内存管理 / MGLRU | mm/mglru, gup: mark folios referenced via a fast helper | 默认关闭；先做 MM/zram 压力测试。 |
| `0120-mm-mglru-smaps-convert-to-LRU-refs-based-operations-for-MGLR.patch` | 内存管理 / MGLRU | mm/mglru, smaps: convert to LRU refs based operations for MGLRU | 默认关闭；先做 MM/zram 压力测试。 |
| `0121-mm-damon-convert-to-LRU-refs-based-operations-for-MGLRU.patch` | 内存管理 / MGLRU | mm/damon: convert to LRU refs based operations for MGLRU | 默认关闭；先做 MM/zram 压力测试。 |
| `0122-mm-khugepaged-convert-to-LRU-refs-based-operations-for-MGLRU.patch` | 内存管理 / MGLRU | mm/khugepaged: convert to LRU refs based operations for MGLRU | 默认关闭；先做 MM/zram 压力测试。 |
| `0123-mm-madvise-adapt-for-LRU-refs-based-operations-for-MGLRU.patch` | 内存管理 / MGLRU | mm/madvise: adapt for LRU refs based operations for MGLRU | 默认关闭；先做 MM/zram 压力测试。 |
| `0124-mm-huge-memory-mark-folio-as-accessed-more-accurately-on-spl.patch` | 内存管理 / MGLRU | mm/huge_memory: mark folio as accessed more accurately on split | 默认关闭；先做 MM/zram 压力测试。 |
| `0125-mm-mglru-make-PG-workingset-helpers-work-based-on-folio-LRU-.patch` | 内存管理 / MGLRU | mm/mglru: make PG_workingset helpers work based on folio LRU refs | 默认关闭；先做 MM/zram 压力测试。 |
| `0126-mm-mglru-folio-LRU-refs-based-active-inactive-number-account.patch` | 内存管理 / MGLRU | mm/mglru: folio LRU refs based active/inactive number accounting | 默认关闭；先做 MM/zram 压力测试。 |
| `0127-mm-mglru-make-folio-inc-lru-refs-lruvec-lockless.patch` | 内存管理 / MGLRU | mm/mglru: make folio_inc_lru_refs lruvec lockless | 默认关闭；先做 MM/zram 压力测试。 |
| `0128-zram-prefix-backends-printk-s.patch` | zram / 压缩交换 | zram: prefix backends printk-s | 默认关闭；先做 MM/zram 压力测试。 |
| `0129-zram-remove-debugfs-entry-on-init-failure.patch` | zram / 压缩交换 | zram: remove debugfs entry on init failure | 默认关闭；先做 MM/zram 压力测试。 |
| `0130-zram-reset-writeback-state-in-zram-reset-device.patch` | zram / 压缩交换 | zram: reset writeback state in zram_reset_device() | 默认关闭；先做 MM/zram 压力测试。 |
| `0131-zram-move-mark-slot-accessed-under-existing-slot-lock-sectio.patch` | zram / 压缩交换 | zram: move mark_slot_accessed() under existing slot lock sections | 默认关闭；先做 MM/zram 压力测试。 |
| `0132-zram-remove-stale-WARN-ON-from-zram-read-page.patch` | zram / 压缩交换 | zram: remove stale WARN_ON() from zram_read_page() | 默认关闭；先做 MM/zram 压力测试。 |
| `0133-zram-zstd-do-not-allocate-empty-C-D-dictionaries.patch` | zram / 压缩交换 | zram: zstd: do not allocate empty C/D-dictionaries | 默认关闭；先做 MM/zram 压力测试。 |
| `0134-zram-lz4hc-pre-initialize-dictionary-stream-in-setup-params.patch` | zram / 压缩交换 | zram: lz4hc: pre-initialize dictionary stream in setup_params | 默认关闭；先做 MM/zram 压力测试。 |
| `0135-zram-lz4-use-LZ4-decompress-safe-usingDict.patch` | zram / 压缩交换 | zram: lz4: use LZ4_decompress_safe_usingDict() | 默认关闭；先做 MM/zram 压力测试。 |
| `0136-zram-lz4hc-use-LZ4-decompress-safe-usingDict.patch` | zram / 压缩交换 | zram: lz4hc: use LZ4_decompress_safe_usingDict() | 默认关闭；先做 MM/zram 压力测试。 |
| `0137-zram-zstd-do-not-use-kvzalloc-for-zstd-allocations.patch` | zram / 压缩交换 | zram: zstd: do not use kvzalloc() for zstd allocations | 默认关闭；先做 MM/zram 压力测试。 |
| `0138-zram-split-zcomp-into-separate-R-W-streams.patch` | zram / 压缩交换 | zram: split zcomp into separate R/W streams | 默认关闭；先做 MM/zram 压力测试。 |
| `0139-zram-introduce-shared-decompression-streams.patch` | zram / 压缩交换 | zram: introduce shared decompression streams | 默认关闭；先做 MM/zram 压力测试。 |
| `0140-zram-allocate-bounce-buffer-for-spanning-objects.patch` | zram / 压缩交换 | zram: allocate bounce buffer for spanning objects | 默认关闭；先做 MM/zram 压力测试。 |
| `0141-zram-borrow-idle-decompression-streams-in-exclusive-mode.patch` | zram / 压缩交换 | zram: borrow idle decompression streams in exclusive mode | 默认关闭；先做 MM/zram 压力测试。 |
| `0142-zram-use-a-singleton-compression-context-for-recompression.patch` | zram / 压缩交换 | zram: use a singleton compression context for recompression | 默认关闭；先做 MM/zram 压力测试。 |
