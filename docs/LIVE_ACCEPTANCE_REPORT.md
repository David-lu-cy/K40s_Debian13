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
  "labwc": true,
  "wayvnc": true,
  "waybar": true
}
```

`ss` 确认 wayvnc 监听 `*:5900`，Dashboard Python 进程监听 `*:8090`。远程桌面连接地址为 `172.16.42.1:5900`，推荐通过 SSH 隧道或可信 Tailscale/WireGuard 访问。VNC 密码、RSA/TLS 私钥及运行时认证配置没有写入本报告；本次未发起完整 VNC 登录和图像交互，只验证服务、输出模式、认证就绪与监听状态。

## 7. 验收结论与边界

| 范围 | 结论 |
| --- | --- |
| Linux 7.4、cgroup v2、rootfs 与 EFI 挂载 | 通过只读实测 |
| Dashboard、Kiosk、充电守护、Docker、快照、无头桌面、nftables 服务 | 7/7 `active` |
| Docker CE / Compose / Buildx 与 overlay2、local、cgroup v2、Live Restore | 通过只读实测 |
| Dashboard 首页、遥测 API、公开短信隔离 | 通过只读实测 |
| VNC 端口、认证文件就绪、1920x1080@60Hz、labwc/wayvnc/waybar 进程 | 通过只读实测 |
| 物理 AMOLED 实际画面、完整 VNC 客户端登录、真实容器网络流量、充放电阈值切换 | 本轮未触发或未目视验收 |
| 公开文档隐私防泄漏 | 本报告不含明文密码、Bearer token、SSH 私钥、SIM 隐私号码或短信正文 |

本报告只记录采样时刻的状态。后续升级应重新执行相同的只读巡检，并单独核对 CI 提交、内核 Image、DTB、initramfs 和模块包的构建一致性。
