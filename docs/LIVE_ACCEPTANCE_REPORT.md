# K40S 真机只读全栈验收报告（脱敏）

- 日期：2026-12-28
- 设备：Redmi K40S / POCO F4（`munch`），Debian 13 arm64
- 管理通道：USB NCM `172.16.42.1`
- 构建：[`b393de8`](https://github.com/David-lu-cy/k40s-mainline-linux/commit/b393de8cc9c004ee9f03107b9d804e9c4f471f68) · [GitHub Actions Run 52156854520](https://github.com/David-lu-cy/k40s-mainline-linux/actions/runs/52156854520)
- 巡检方式：并行流水线完成部署后，仅通过只读 SSH 命令和未携带鉴权信息的 HTTP GET 采样；本报告阶段没有写设备文件、安装软件、刷写分区或重启。

## 1. 内核、启动参数与存储

| 检查项 | 实测结果 | 判定 |
| --- | --- | --- |
| 内核 | `Linux k40s-linux 7.4.0+ #1 SMP PREEMPT_DYNAMIC 1970-01-01 00:00:00 UTC aarch64 GNU/Linux` | 通过 |
| 根文件系统 | `/dev/sda34`，ext4，`rw,noatime,errors=remount-ro` | 通过 |
| EFI 挂载 | `/dev/sda29` 挂载 `/boot`，vfat，可读写 | 通过 |
| cgroup v2 控制器 | `cpuset cpu io memory hugetlb pids` | 通过 |
| 根分区标签 | 命令行使用 `root=LABEL=LINUX_ROOT rootwait rw` | 通过 |

实际 `/proc/cmdline`：

```text
BOOT_IMAGE=/boot/Image console=tty0 earlycon clk_ignore_unused pd_ignore_unused regulator_ignore_unused irqchip.gicv3_pseudo_nmi=1 cgroup_no_v1=all systemd.unified_cgroup_hierarchy=1 transparent_hugepage=madvise root=LABEL=LINUX_ROOT rootwait rw
```

`BOOT_IMAGE=/boot/Image` 是 GRUB 在 EFI 卷内使用的路径；已挂载 Linux rootfs 后，对应文件为 `/boot/boot/Image`。本次只读巡检没有格式化 `userdata`、没有写 `super`，也没有触碰 Modem、EFS、校准或底层引导分区。

## 2. systemd 服务状态

| 服务 | 职责 | `systemctl is-active` |
| --- | --- | --- |
| `munch-dashboard.service` | macOS 毛玻璃 Dashboard `:8090` | `active` |
| `munch-kiosk.service` | 物理屏 cage + cog Kiosk | `active` |
| `munch-charge-guard.service` | 60% 停充、45% 复充、温度保护与 VSYS 旁路状态 | `active` |
| `docker.service` | Docker CE daemon | `active` |
| `munch-docker-stats.service` | 零提权容器事件与资源快照 | `active` |
| `munch-desktop.service` | labwc + wayvnc + waybar 无头桌面 | `active` |
| `nftables.service` | 主机与容器公网边界 | `active` |

七项被请求的核心服务全部处于 `active`。服务状态证明进程在运行，不单独证明物理屏画面、VNC 图像或外部 5G 防火墙穿透结果。

## 3. Docker CE 与快照

| 项目 | 实测结果 |
| --- | --- |
| Docker CE | `29.10.2`，build `57d3ebd` |
| Docker Compose | `v5.8.1` |
| Docker Buildx | `v0.39.1`，`334b63fe2bb0f0e89a8fd067704a0d113f57ec25` |
| Storage Driver | `overlay2` |
| Logging Driver | `local` |
| Cgroup Driver / Version | `systemd` / `2` |
| Live Restore | `true` |
| 快照文件 | `/run/munch-docker/containers.json`，权限 `0644` |

采样时快照为 `[]`，Dashboard API 中容器总数和运行数均为 0，与当前无容器状态一致。最新导出器的 `net_io` 实现已核源码：按容器 init PID 的网络命名空间读取 `/proc/<pid>/net/dev`，并以 `/proc/<pid>` inode 防止 PID 复用；本次没有运行容器，因此未把空列表描述为实时 `net_io` 流量验收。

## 4. Dashboard 与短信隐私边界

宿主机使用绕过代理的 HTTP GET 访问：

| 请求 | 结果 |
| --- | --- |
| `GET /` | HTTP `200`，响应 `160134` 字节 |
| `GET /api/stats` | HTTP 成功，JSON 可解析 |
| 遥测字段 | 包含 `cpu`、`gpu`、`mem`、`disk`、`net`、`net_details`、`bat`、`docker`、`screen`、`sms` 等 |
| 公开短信字段 | `sms == []` |
| Docker 字段 | 数组可解析，采样时为空 |

未发送 Bearer token，公开响应不返回短信，符合预期。报告没有采集或保存 SIM 号码、发件人、短信正文、验证码、Webhook URL、chat ID 或访问令牌。毛玻璃抽屉的鉴权解锁与验证码复制功能未使用真实短信验收。

## 5. 充电旁路状态

采样时 `/run/munch-power/charge_guard.json`：

```json
{
  "enabled": true,
  "bypass_active": false,
  "mode": "charging",
  "stop_pct": 60,
  "resume_pct": 45,
  "cycle_count": 1296,
  "health_pct": 82.4
}
```

Dashboard 同时报告电量 57%、`mode=charging`、`bypass_active=false`、上限 60% 和复充点 45%，与守护快照一致。当前电量低于停充阈值，所以未处于旁路是预期状态。没有为了测试而改阈值、写 PMIC sysfs 或强制达到 60%；60% 停充、45% 复充、42°C 温度保护和 VSYS 直供属于代码与自测覆盖范围，本次只读采样未触发真实阈值切换。

### 5.1 Run 52238954575（补丁 `0177`）高电量物理真停充与控制中心复测

在合入 `0177-power-supply-qcom-smbx-support-SMB5-charging-disable-bypass.patch`、`munch-control-helper` 与桌面伴侣 Hub（内核构建 Run `52238954575`，`Image` SHA256 `ce49060776cde8a67d5486c368dd72205091b4877bd8da3686b831be567bc52a`）并原位升级重启后，于 `89%` 电量（`> 60%` 阈值）实测确认硬件级真停充与 VSYS 旁路直供闭环：

- SPMI `0-02` 寄存器：`0x1051 (CHGR_CFG2) = 0x2c`（软件寄存器控制），`0x1042 (CHARGING_ENABLE_CMD) = 0x00`（充电使能位已物理清零），`0x1006 (BATTERY_CHARGER_STATUS_1) = 0x47`（低 3 位为 `7 = SMB5_DISABLE_CHARGE`），`0x110b (POWER_PATH_STATUS) = 0x95`（`USBIN_SUSPEND` 为 `0`，USB 输入持续向 VSYS 旁路供电，USB NCM `172.16.42.1` 全程在线）。
- 电源与电量计 sysfs：`pm8150b-charger/online=1`、`pm8150b-charger/status=Not charging`，`bq27z561-0/capacity=89`、`status=Discharging`、`current_now=-1000`（`-1 mA`，零浮充灌流）、`temp=273`（`27.3 °C`），`charge_guard.json` 上报 `bypass_active=true, mode="bypass", charge_mode="desk60"`。
- 控制中心与伴侣接口：未授权 `POST /api/control` 与 `POST /api/hub` 均返回 `401`；授权切换 `perf_mode="powersave"` 时 `policy7/scaling_max_freq` 实测降至 `1401600` kHz、`policy4` 降至 `1958400` kHz，切回 `"balanced"` 立即恢复 `3187200` / `2419200` kHz；宿主机 `push_host_companion.py` 推送宿主机遥测与实时 LRC 歌词并在 `/api/hub` 完成局部合并，8 项核心 systemd 服务（含新增 `munch-control-helper`）全部 `active`。

## 6. 无头 Wayland 远程桌面

`munch-desktop-ctl status --json` 的脱敏结果：

```json
{
  "service": "active",
  "address": "::",
  "port": 5900,
  "listening": true,
  "auth": true,
  "mode": "1920x1080@60Hz",
  "configured_mode": "1920x1080@60Hz",
  "password_ready": true,
  "rsa_ready": true,
  "tls_ready": true,
  "apps": {
    "browser": "chromium",
    "files": "pcmanfm",
    "editor": "mousepad",
    "monitor": "btop"
  },
  "labwc": true,
  "wayvnc": true,
  "waybar": true
}
```

`ss` 确认 wayvnc 监听 `*:5900`，Dashboard Python 进程监听 `*:8090`。远程桌面连接地址为 `172.16.42.1:5900`，推荐通过 SSH 隧道或可信 Tailscale/WireGuard 访问。VNC 密码、RSA/TLS 私钥及运行时认证配置没有写入本报告；`zh_CN.UTF-8` 与 `en_US.UTF-8` locale、`Noto Sans CJK SC` 中文字体及 `munch-browser`（Chromium 156 原生 Wayland 中文包装器）、PCManFM、Mousepad、Foot、Fuzzel、btop、`swaybg` 已全部安装并验证就绪。

### 6.1 五路合流全栈热部署、防频闪、Google Tasks、USB 5G 共享与无人值守重启实测（2027-01-01）

在合入 `dashboard`（`ae1b39c`）、`kernel`（`3194311` + 五路统一 overlay）、`remote-desktop`（`9eaca41`）、`usb-network`（`f6a99c2`）与 `ops`（`1bb2a66`）后，使用 `ops/scripts/munch_deploy.py deploy-all` 将全部最新 overlay 与宿主机临时打包的壁纸前端原子同步至真机（既有 5 项 VNC/TLS/Dashboard 凭据文件 SHA256 前后逐字节一致，仓库工作区零私有资源写入），并完成以下五项实机闭环验收：

1. **Chromium Kiosk 防频闪管线实测**：`munch-kiosk.service` 自动切换至 `cage` + 原生 Wayland `chromium`（`156.0.8078.79-1~deb13u1`），启用 Adreno 650 `/dev/dri/renderD128` 硬件加速（`--type=gpu-process --gpu-recent-crash-count=0 --enable-gpu-rasterization --enable-zero-copy`）。以 0.5 秒间隔连续采样 13 次（6.6 秒），背光节点 `ae94000.dsi.0` 全程保持 `bl_power=0`、`brightness=716`、`/run/munch-dashboard/state=[1 0 1]`、Kiosk `MainPID` 恒定不变，0 闪烁、0 崩溃重启、0 DPMS 抖动。
2. **中文 Wayland 工作站实测**：重启 `munch-desktop.service` 后，`labwc`、`wayvnc`、`waybar`、`swaybg` 同组活跃，`munch-desktop-ctl status --json` 报告 `1920x1080@60Hz` 与 `apps={"browser":"chromium","files":"pcmanfm","editor":"mousepad","monitor":"btop"}`，`fc-match 'sans-serif:lang=zh'` 解析为 `NotoSansCJK-Regular.ttc`（`Noto Sans CJK SC`）。
3. **Google Tasks `/api/gtasks` 端到端 HTTP 闭环**：未携带凭证的非授信 `Origin` `POST /api/gtasks` 返回 `401`；携带本机 Bearer token 依次执行 `add_task`（截止日期 `2027-01-02`）、`toggle_task`（`completed=true`）、`GET /api/gtasks`（确认乐观队列写入 `/var/lib/munch-dashboard/gtasks_cache.json`，权限 `0600`，且响应不含 `client_secret`/`refresh_token`/`access_token`）、`delete_task` 清理恢复，全程 HTTP `200`；宿主机 `sync_google_tasks.py --self-test` 通过。
4. **USB NCM 与 5G 随身共享 `/api/control` 热切换**：通过 `POST /api/control` 切换 `{"usb_tethering": true}`，实测 `munch-control-helper` 调用 `munch-usb-ctl` 原子创建独立 `table inet munch_usb_nat`（含 `masquerade` 与 MSS 钳制），`/run/munch-usb/dnsmasq.conf` 切换为 `dhcp-option=3,172.16.42.1`，`/api/stats` 上报 `usb_net.mode="tethering"` 且 `usb0` 卡片角色变为 `USB 5G 共享 NAT`；随即切换 `{"usb_tethering": false}`，`inet munch_usb_nat` 表立即移除，DHCP 恢复空 Option 3/6 免抢网关模式，`172.16.42.1` 全程不断连且 Windows 宿主机默认路由网关未被劫持。
5. **整机无人值守 `sudo reboot` 终极大考**：通过 `/boot` 启动链文件、内核模块 `vermagic`（`7.4.0+ SMP preempt mod_unload aarch64`）与 9 项核心单元 `enabled` 三重校验后执行无人值守重启，`boot_id` 由 `adf82ed1-e3ba-4558-8761-72bfec96346c` 切换为 `5507e6a2-756d-48b1-a0d0-5e646f16339f`，约 50 秒后自动枚举重连 `172.16.42.1:22`。重启后 `munch-usb-ctl status --json` 确认派生固定单播 MAC（`02:9e:3a:94:98:01` / `02:9e:3a:94:98:02`）、`os_desc=true`、`compatible_id="WINNCM"`、`txqueuelen=2000`、`qdisc="fq"`、`rps_cpus="70"`、`mode="routerless"` 全部生效；公开 `GET /api/stats` 返回 `sms == []` 与 `WINNCM · 免抢网关`；`ssh`、`nftables`、`munch-usb-dhcp`、`munch-charge-guard`、`munch-control-helper`、`munch-dashboard`、`munch-kiosk`、`munch-desktop`、`docker`、`munch-docker-stats`、`munch-health-doctor.timer` 全部开机自启 `active`；93% 电量下 PMIC 保持 `Not charging` 与 `bypass_active=true`（温度 `32.2 °C`）。`munch_deploy.py status --json` 综合体检 76/100（物理 USB 2.0 High-Speed 接口、基带 `5G NR` 未单独披露 SA 布尔位及当前内核构建 `zram.ko` 未加载均已如实披露于建议项）。

## 7. 验收结论与边界

| 范围 | 结论 |
| --- | --- |
| Linux 7.4、cgroup v2、rootfs 与 EFI 挂载及无人值守重启自动重连 | 通过实机重启实测 |
| SSH、nftables、USB NCM 守护、充电守护、控制助手、Dashboard、Chromium Kiosk、中文桌面、Docker、快照与健康巡检定时器 | 11/11 常驻/定时单元 `active`（`munch-usb-gadget` oneshot 按设计完成退出） |
| Docker CE / Compose / Buildx 与 overlay2、local、cgroup v2、Live Restore | 通过只读实测 |
| Dashboard 首页、遥测 API、Google Tasks `/api/gtasks` 离线 CRUD、USB 5G 共享 `/api/control` 热切换、公开短信隔离 | 通过端到端 HTTP 实测 |
| USB `WINNCM` 描述符、派生固定 MAC、`fq` + `txqueuelen 2000`、大核 RPS `0x70`、免抢网关 DHCP | 通过冷重启枚举实测 |
| VNC 端口、认证文件保留、1920x1080@60Hz、`zh_CN.UTF-8`、Chromium/PCManFM/Mousepad/btop 就绪 | 通过实测 |
| 公开文档隐私防泄漏 | 本报告不含明文密码、Bearer token、OAuth 密钥、SSH 私钥、SIM 隐私号码或短信正文 |

### 7.1 公网 IP 核查、5G 数据面零回包与重拨 IPv6 堆积修复（2027-01-02）

2027-01-02 07:00–07:03（开机约 2 小时 50 分，`load average 0.03`）真机只读巡检及单点热修复结果：

- **公网地址与入站边界**：`rmnet_data0` 分配 CGNAT IPv4（`10.x.x.x/30`）与 `2408:.../64` 全球 IPv6，无公网 IPv4；`nftables` `input` 默认 `drop`，仅 `usb0` 与 `tailscale*`/`wg*` 放行 `22`/`5900`/`8090`，5G 公网入站默认全部拦截。
- **首次采样**时 NAS 注册 `5G NR`，IMS 承载 `rmnet_ims1` 在线，但 `rmnet_data0` 自启动以来 `RX packets = 0`、`TX packets > 10000`，公网和运营商 DNS 的 ping 全部丢包。`DataStallDetector` 每约 2 分钟触发一次 `data stall ... redialing WDS`。后续定位和恢复结果见 7.2。
- **发现并修复 IPv6 地址堆积缺陷**：每次断流重拨只执行 `ip -6 addr replace`，导致 `rmnet_data0` 累积了 **90+ 个**失效全球 IPv6 地址。已在 `open_wds_bearer` IPv6 分支写入新地址前先执行 `ip -6 addr flush dev <ifname> scope global`（`kernel` 仓 `munch-modem-daemon.py`），新增单测 `test_ipv6_redial_flushes_stale_global_addrs`（内核单测 **53/53** 通过）。
- **真机热更新验证**：原子替换 `/usr/local/sbin/munch-modem-daemon.py` 并执行 `--self-test`（PASS），清理旧全球 IPv6 后重启 `munch-modem-daemon.service`；服务恢复 `active`，`rmnet_data0` 全球 IPv6 地址数降至 **1**，`rmnet_ims1` IMS 承载自动重建（`IMSD bearer #0 UP`）且 WMS `RP-SMMA` 正常，全程 USB `172.16.42.1` 与 SSH 未中断，92% 电量下 PMIC 保持 `Not charging` 旁路供电。
- **架构决策记录**：不安装飞牛 NAS（fnOS）——手机单 UFS 闪存 + USB 2.0 无高速外置盘扩展、无 `/dev/kvm`（EL1 引导）跑虚拟化低效，且裸机刷飞牛会覆盖定制内核与 PMIC 旁路/基带保护；网盘挂载/影音/远程访问由原生 ARM64 Docker 与 Tailscale 承担。

### 7.2 5G 双栈零回包根因及修复复测（2027-01-02）

**结论**　首个 WDS 承载建立时，PCIe 端点 4 尚未启用 QMAP。主机按 mux 8 收发，基带仍使用无 QMAP 头的 raw IP。在同一张 SIM、同一 APN、相同路由策略与 MTU 下，提前协商双向 QMAP 恢复了公网访问。

| 检查 | 故障时 | 修复后 |
| --- | --- | --- |
| 控制面 | `status.json` 显示已注册 5G NR。绑定 PCIe 4、mux 8 查询，两族 WDS 均已连接，APN `3GNET`、3GPP profile 1、MTU 1400 | 参数不变，IMS mux 11 和 WMS RP-SMMA 恢复 |
| 本地路径 | 两族默认路由均指向 `rmnet_data0`，metric 400。CAKE 无丢包，父接口 RX 已达 119，四个 RMNET 子接口 RX 均为 0 | 父接口收到带 mux 8 的 QMAP 帧，探测期间 `rmnet_data0` RX 从 625 增至 747，全球 IPv6 地址仅 1 个 |
| 帧格式 | WDA 上下行均为 `disabled`。父接口发出的帧有 QMAP 头，重拨时收到的 IPv6 帧直接以 IP 头开头 | WDA 回读 `raw-ip` 且 UL/DL 均为 `qmap`，下行最多 32 包、31744 字节 |
| 指定接口探测 | 公网 IPv4、IPv6 和运营商 IPv4 DNS 各 0/3，跳过本地 DNS 解析的双栈 HTTPS 均连接超时 | 同三组 ping 各 5/5，双栈 HTTPS 查询均为 HTTP 200。恢复域名解析后再测两族各 3/3、HTTP 200 |

在线时发出 WDA SET 即使返回成功，GET 仍显示双向 `disabled`。停止两个承载服务后，以相同参数协商再启动，RX 首次从 0 增至 57。随后部署 [内核仓修复 `7724ced`](https://github.com/David-lu-cy/k40s-mainline-linux/commit/7724cedd33a80b5fd3cdcdff4ab4983579ccb7d7)，在无承载时将运行时格式还原为 `disabled` 复测。服务自行恢复双向 QMAP，单调时钟日志显示 `QMAP verified` 早于 IPv6、IMS 和 IPv4 建链。

服务重建后观察超过 150 秒，未再出现 `data stall`，RX 增至 32299，接收错误和丢弃均为 0。内核仓 57 项单测通过，含 4 项 WDA 回归测试。真机 `--self-test` 与 `systemd-analyze verify` 通过。此次仅验证服务级启动，未重启整机或基带，未改 SIM、EFS、APN 或断流重拨策略。操作步骤见[运维手册 3.5 节](OPERATIONS_AND_TROUBLESHOOTING.md)。

本报告只记录采样时刻的状态。后续升级应重新执行相同的只读巡检，并单独核对 CI 提交、内核 Image、DTB、initramfs 和模块包的构建一致性。
