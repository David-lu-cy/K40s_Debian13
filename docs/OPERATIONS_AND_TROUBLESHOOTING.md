# 运维、调优与救砖排障大全

本文给出可复核的操作顺序。示例命令供管理员在自己的构建机或测试设备上执行；先核对设备、分区、文件和备份，再执行任何写入操作。架构与服务依赖见 [ARCHITECTURE.md](./ARCHITECTURE.md)，产物和精确脚本参数见 [`kernel/README.md`](../kernel/README.md)，当前设备的脱敏实测见 [LIVE_ACCEPTANCE_REPORT.md](./LIVE_ACCEPTANCE_REPORT.md)。

## 1. 首次开机与 SSH 硬化

### 1.1 构建期注入公钥（推荐）

在 Linux 构建机设置 `SSH_AUTHORIZED_KEY` 为一行 SSH 公钥，再运行 rootfs 构建。构建脚本会创建 `/home/linux/.ssh/authorized_keys`（0600），锁定 `linux` 密码，并保持 root 禁止登录。不要把私钥写进 overlay、CI 日志或 Git。

### 1.2 无预置公钥的首次登录

1. 使用物理 USB 线连接，等待电脑出现 NCM 网卡，手机地址为 `172.16.42.1/24`。
2. 客户端从 DHCP 获得 `172.16.42.10–172.16.42.50` 后连接：

   ```bash
   ip addr
   ping -c 2 172.16.42.1
   ssh linux@172.16.42.1
   ```

3. 未注入公钥时，初始用户和密码都是 `linux`，系统强制立即改密；密码登录只额外开放给 USB 网段与回环地址。
4. 安装个人公钥，再用第二个终端验证密钥登录成功后关闭密码认证：

   ```bash
   ssh-copy-id -i ~/.ssh/id_ed25519.pub linux@172.16.42.1
   ssh linux@172.16.42.1
   ```

   在设备上写入 `/etc/ssh/sshd_config.d/20-hardening.conf`：

   ```ini
   PermitRootLogin no
   PasswordAuthentication no
   KbdInteractiveAuthentication no
   ```

   然后运行 `sudo sshd -t && sudo systemctl reload ssh`。默认 `linux` 具有免密 sudo，拿到 SSH 私钥就具有整机管理能力，应同时保护私钥并设置私钥口令。

### 1.3 主机身份与服务检查

```bash
ssh-keygen -F 172.16.42.1
systemctl --failed
systemctl status munch-usb-gadget munch-usb-dhcp ssh nftables
journalctl -b -p warning
ls -l /etc/ssh/ssh_host_*
cat /etc/machine-id
```

每个镜像在构建时清理主机密钥和 machine-id，首启重新生成。如果两台设备主机指纹或 machine-id 相同，停止复制该镜像并重新生成身份。

## 2. 本机签名固件提取与合成

仓库不分发专有固件。先在自己设备原 Android/Recovery 中备份 `/vendor/firmware_mnt/image`、`/vendor/firmware` 和 Tutu ACDB，保存原始归档、SHA256 与设备信息。

```bash
python3 kernel/scripts/pack_local_firmware.py \
  munch-signed-firmware.tar.gz \
  munch-local-firmware-ready.tar.gz \
  --acdb-dir acdbdata/Tutu
```

`pack_local_firmware.py` 的处理规则：

- `.mdt` 必须是 ELF32 小端或 ELF64 小端；读取 program header，将 `.b00` 至 `.bNN` 按 `p_offset` 合并为连续 PIL `.mbn`。
- `.b00` 缺省时使用 `.mdt` 本身；其他非空 segment 必须存在。特定 hash segment 可从 MDT 尾部提取。
- ADSP、CDSP、Venus 和可选 SLPI 分别处理；主线 DTB 禁用 SLPI，所以缺 SLPI 可以启动。
- 同时收集 DSP `.jsn`、Adreno 650 zap/GMU/SQE、TFA98xx、QCA6390 固件。
- 两份 Tutu ACDB 同时存在时，从 `DPROPLUT`、`GPROPLUT`、`AFEILUT0`、`AFEICDFT`、`AFEICDOT` 和 `DATAPOOL` 合成 `speakers.bin`。
- 输出 tar 只包含 `usr/lib/firmware/...` 普通文件，不沿用输入 tar 的路径、权限或链接。
- 空匹配、缺必要 ADSP/Venus/zap/TFA 输出、畸形 ELF、截断 program header 都应视为失败，不能用“生成了 tar”代替验证。

安装前查看归档内容，确认没有绝对路径、`..` 和符号链接，再在设备上解包、同步并重启。ADSP/GPU/Wi-Fi 问题先看 `dmesg` 中的 firmware load/remoteproc 错误；基带固件则直接来自只读挂载的 `modem_a`，与这个合成包不是同一条路径。

## 3. 5G SA 运维与调优

### 3.1 启停与状态

Modem 服务默认不自动启用，避免无 SIM 设备反复启动。确认本机固件与 SIM 后再启用：

```bash
sudo systemctl enable --now munch-modem.service
sudo systemctl status \
  munch-tqftpserv-v3 munch-sdx55-boot \
  munch-modem-daemon munch-modem
cat /run/munch-modem/status.json
ip -br addr show mhi_hwip0 rmnet_data0 rmnet_ims0 rmnet_ims1
ip route show table main
resolvectl status
journalctl -u munch-sdx55-boot -u munch-modem-daemon -u munch-modem -b
```

无 SIM、缺 `modem_a` 或缺指定基带镜像以退出码 2 表示“不可继续但不应重启风暴”。`munch-modem-poweroff.service` 在主机关机时发送 QMI shutting down，避免基带进入 RAM dump。

### 3.2 APN、SIM 与 MTU

`/etc/munch-modem.conf` 是 shell 键值配置，主要字段：

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `APN` | `auto` | 根据 PLMN 选择 `cmnet` / `3gnet` / `ctnet` / `cbnet`；企业卡可显式覆盖 |
| `MTU` | `1400` | 有效范围 1280–1500；非法值回退 1400 |
| `MUX_ID` | `8` | 主数据 mux；IMS 固定使用 10/11，不要冲突 |
| `SIM_SLOT` | `auto` | 自动选择可用物理 SIM；必要时显式指定 |
| `FALLBACK_DNS` | 空 | 仅在运营商 DNS 不可靠时设置；优先由 systemd-resolved 按接口管理 |
| `PCIE_RUNTIME_PM` | `on` | 在线后是否允许 PCIe runtime PM；排障时可固定 `on`，稳定性确认后再评估 `auto` |
| `SMS_WEBHOOK_URL` | 空 | 可选 HTTP(S) webhook；短信正文会离开本机，公网应只用 HTTPS |
| `MUNCH_WEBHOOK_FORMAT` | `auto` | `auto` / `generic` / `bark` / `wecom` / `gotify` / `telegram`；显式值覆盖 URL 自动识别 |
| `MUNCH_WEBHOOK_CHAT_ID` | 空 | Telegram 接收方；也可由 URL 的 `chat_id` 查询参数提供 |

修改后重启 `munch-modem` 与 `munch-modem-daemon`。同时抓状态、QMI 和网络配置，不要只看“接口存在”判断业务正常。默认路由 metric 400，DNS 写入 per-link resolved 配置，避免覆盖 Wi-Fi。

### 3.3 CAKE、MTU 与 MSS

udev 在 `rmnet_data0` 出现时执行：

```bash
tc qdisc replace dev rmnet_data0 root cake besteffort nat ack-filter
```

默认不限速。要控制 bufferbloat，用多次空闲/满载实测的较低上行速率，先设为约 85%–90%，例如实测稳定 45 Mbit/s 时：

```bash
sudo tc qdisc change dev rmnet_data0 root cake \
  bandwidth 40Mbit besteffort nat ack-filter
tc -s qdisc show dev rmnet_data0
```

TC 命令重启或接口重建后需重新应用。不要把蜂窝峰值当持续带宽。排查 TLS 卡顿按顺序检查：接口 MTU、路由 MTU、`nftables.conf` 的 forward MSS 规则、路径 ICMP/ICMPv6，再调整 CAKE。MSS 钳制只作用于 forwarded TCP SYN，本机直连连接仍依赖路由与 PMTUD。

### 3.4 短信抽屉与 Bark / 企业微信 / Telegram 推送

本机 Kiosk 直接读取完整快照；远端浏览器打开“短信 / 扩展”后需输入 Dashboard Bearer token。公开 `/api/stats` 返回空 `sms` 是预期隐私边界，不是收件箱丢失。短信最多持久保留 30 条，API 最多返回 5 条；不要把 `/var/lib/munch-modem/inbox.json` 的内容复制到 issue、CI 或验收报告。

`munch-modem-daemon.service` 通过 `EnvironmentFile=-/etc/munch-modem.conf` 读取推送配置。真实 URL 内含 Bark key、企业微信 key 或 Telegram Bot token，只允许保存在设备上：用 `sudoedit /etc/munch-modem.conf` 编辑，执行 `sudo chmod 600 /etc/munch-modem.conf`，不要把配置、终端转储或 `systemctl show -p Environment` 的输出发到仓库和报告。公网 URL 必须使用 HTTPS；HTTP 仅用于回环 mock。以下占位符必须替换，示例本身不是可用凭据。

**Bark**：在 Bark App 中复制自己的推送 URL，填写 key 路径：

```ini
SMS_WEBHOOK_URL="https://api.day.app/REPLACE_WITH_BARK_KEY"
MUNCH_WEBHOOK_FORMAT="bark"
MUNCH_WEBHOOK_CHAT_ID=""
```

**企业微信群机器人**：在目标群添加群机器人并复制 webhook，保留 `key` 查询参数。`wecom` 发送企业微信要求的 `msgtype=text` JSON：

```ini
SMS_WEBHOOK_URL="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=REPLACE_WITH_WECOM_KEY"
MUNCH_WEBHOOK_FORMAT="wecom"
MUNCH_WEBHOOK_CHAT_ID=""
```

**Telegram Bot**：通过 BotFather 创建 Bot，让接收用户或群先与 Bot 建立会话，再配置 Bot API 端点和接收方 ID：

```ini
SMS_WEBHOOK_URL="https://api.telegram.org/botREPLACE_WITH_BOT_TOKEN/sendMessage"
MUNCH_WEBHOOK_FORMAT="telegram"
MUNCH_WEBHOOK_CHAT_ID="REPLACE_WITH_CHAT_ID"
```

`MUNCH_WEBHOOK_CHAT_ID` 可填数字 ID 或 `@channel`；也可把它放到 URL 末尾的 `?chat_id=...`，URL 参数优先。三者在 `auto` 下也可按官方 URL 自动识别，但显式格式更便于排障，自托管或兼容端点必须显式选择格式。

保存后重启并检查：

```bash
sudo systemctl restart munch-modem-daemon.service
systemctl is-active munch-modem-daemon.service
journalctl -u munch-modem-daemon.service -b --grep 'SMS webhook'
```

配置不支持热加载，修改后必须重启该服务。校验会拒绝非 HTTP(S)、缺主机或端口非法的 URL、未知格式、缺 `key` 的企业微信 URL，以及缺 `chat_id` 或端点路径错误的 Telegram 自动识别配置。错误只禁用 webhook，不中断 modem、收件箱或数据面；日志为脱敏的 `SMS webhook disabled: <原因>`。

**本地闭环自测**：在 kernel 仓运行以下命令。测试用虚构短信「【测试】您的验证码为 123456」和回环 HTTP 接收端，实际经过 `_record_sms`、异步线程、企业微信 JSON 编码及 HTTP POST，并模拟 500→429→200；不需要真实凭据或公网。

```bash
python3 -m unittest tests.test_pipeline.WebhookTests -v
python3 overlay/usr/local/sbin/munch-modem-daemon.py --self-test
```

**排障顺序**：

- 推送依赖设备主动访问公网。若 `ip -s link show dev rmnet_data0` 的 RX 恒为 0，且没有其他可用 Wi-Fi/路由出口，Bark、企业微信和 Telegram 都会失败；先按 3.5 节恢复数据面，再检查路由和 `resolvectl status`。能收短信不代表能访问公网 HTTP。
- 首次请求后最多重试 3 次，间隔 1、2、4 秒，仅网络错误、429 和 5xx 重试。400/401/403/404 等其他 4xx 通常表示 URL、令牌、群机器人或接收方配置错误，应修复配置而不是增加重试。
- 日志只应出现 `SMS webhook delivered`、通用失败和短信字符数，不应出现号码、正文、完整 Webhook URL 或响应内容。不要在生产启用 `--debug-pdu`，也不要用会打印完整 URL 的命令排障。
- 重试任务仅存在内存中，没有持久队列；重启守护进程可能丢失在途通知。短信先写本地收件箱再异步推送，推送失败不回滚本地短信。
- 若收件箱也没有新短信，再检查 `/var/lib/munch-modem/inbox.json` 权限、WMS indication 和 300 秒补偿轮询；这与 webhook 网络故障是两条不同链路。验收使用虚构测试载荷和接收端，不发送真实验证码。

### 3.5 公网 IP、IPv6 入站边界与 5G 数据面假死排查

- **公网可达性**：国内运营商 5G 默认分配 CGNAT 内网 IPv4（`10.0.0.0/8`，无公网 IPv4 入站），同时分配 `2408:`（联通）等运营商全球单播 IPv6。本机 `nftables` `input` 链默认 `drop`，只对 `usb0`、`tailscale0`、`wg*` 放行 `22`/`5900`/`8090`；即使拿到公网 IPv6，5G 公网侧也默认无法连入。异地访问优先连 Wi-Fi 并运行 `sudo munch-install-tailscale.sh` 走 Tailscale，不要把 SSH/VNC 默认端口直接暴露到 `rmnet_data0`。确需临时放行 IPv6 高位端口时，同步配置 DDNS，且运营商可能按前缀下发 RA 导致前缀变化。
- **重拨 IPv6 堆积**　旧版在每次重拨后用 `ip -6 addr replace` 写入新前缀地址，旧地址不会自动清除。当前版本在写入新 WDS IPv6 前先执行 `ip -6 addr flush dev <ifname> scope global`。用 `ip -o -6 addr show dev rmnet_data0 scope global | wc -l` 确认当前承载只有一个全球地址。

#### 5G 已注册且短信正常，数据接口 RX 为零

先查主机与 SDX55M 的帧格式。2027-01-02 真机上，IMS 或 IPv6 抢先建链后，IPv4 拨号工具的 WDA SET 虽然返回成功，实际端点仍禁用 QMAP。此时 `DataStallDetector` 观察到持续发包至少 90 秒却没有回包，约每两分钟重拨 WDS，换地址也无法恢复。详见[验收报告 7.2 节](LIVE_ACCEPTANCE_REPORT.md)。

**只读检查**　用 USB SSH 操作。以下命令使用运行中的 QRTR 节点，默认数据 mux 为 8，PCIe 接口号为 4。仅在本机查看原始输出，分享前隐去地址和用户信息。

```bash
node=$(sudo /usr/local/sbin/sdx55-qmi lookup 26 | awk 'NR==1 {print $4}')
sudo qmicli -p -d "qrtr://${node:?WDA unavailable}" --wda-get-data-format=ep-type=pcie,ep-iface-number=4
sudo qmicli -p -d "qrtr://$node" --wds-get-default-profile-number=3gpp
sudo qmicli -p -d "qrtr://$node" --wds-get-lte-attach-pdn-list
ip -s link show dev mhi_hwip0
ip -s -d link show dev rmnet_data0
ip -4 rule
ip -6 rule
ip -4 route show default
ip -6 route show default
journalctl -b -o short-monotonic -u munch-modem-daemon -u munch-modem --grep='WDA |data stall|WDS UP|DPM open port'
```

WDA 应显示 `raw-ip`，上行、下行聚合协议均为 `qmap`。确认子接口挂在 `mhi_hwip0`，显示 `mux_id 8` 与 `INGRESS_DEAGGREGATION`，双栈路由的 MTU 与承载一致。裸跑 `qmicli --wds-get-current-settings` 可能得到 `OutOfCall`。核实当前承载时，应在同一个 QRTR 客户端上绑定 PCIe 4、当前 mux，选择 IPv4 或 IPv6 后再读状态和设置。新建的未绑定客户端显示 `disconnected` 不能证明数据承载已断开。

**修复与复测**　若双向协议为 `disabled`，一起更新 `munch-modem-daemon.py` 和 `munch-modem-daemon.service`。从 USB 管理通道执行 `sudo systemctl daemon-reload`，再执行一次 `sudo systemctl restart munch-modem.service`。这会短暂中断数据和 IMS。`PartOf` 让两个服务一起重建，`ExecStartPre` 在 IMS、IPv6 和 IPv4 建链前运行 `--prepare-qmap`。已就绪时只读，未就绪时最多设置三次，每次回读确认。超时或不匹配会记录警告并继续启动，以保留短信服务。检查日志中是否出现 `WDA PCIe 4: raw-ip UL/DL QMAP verified`，再验证收包。

```bash
cat /sys/class/net/rmnet_data0/statistics/rx_packets
for family in 4 6; do
  ping -"$family" -n -I rmnet_data0 -c 3 -W 2 dns.alidns.com
  curl -q -"$family" --noproxy '*' --interface 'if!rmnet_data0' --connect-timeout 5 --max-time 8 \
    -sS -o /dev/null -w 'HTTP %{http_code}\n' 'https://dns.alidns.com/resolve?name=example.com&type=A'
done
cat /sys/class/net/rmnet_data0/statistics/rx_packets
```

若域名解析失败，用已知的公网 IP 和 `resolvectl status rmnet_data0` 列出的运营商 DNS 地址分别 ping，HTTPS 可用 `curl --resolve` 固定目标地址并保留证书校验。若 QMAP、绑定后的 WDS、路由、源地址都正常，仍无下行，再向运营商核对数据业务、欠费或流量封顶、保号卡限制及指定 APN。不要反复重启基带或试改 SIM 配置。

## 4. Kiosk、DPMS 与无头桌面

### 4.1 物理屏 Kiosk

`munch-kiosk-launch.sh` 在 `seatd`/`cage` 中优先以原生 Wayland 模式运行 `chromium`（自动检测 `/dev/dri/renderD128` 启用 Adreno 650 GPU 硬件加速，缺失时回退 `--disable-gpu` 或 `cog`），默认锁定 60 Hz 并旋转 90°；支持切到 270°。脚本对 DPMS 亮灭与旋转切换施加 2 秒防抖窗口，后端 `ScreenGuard` 在息屏后 1.5 秒内屏蔽假触控唤醒，配合前端合成层隔离与整数像素微移消除 AMOLED 频闪。Dashboard 采样与网页服务独立于 Kiosk，所以熄屏不停止 5G、Docker 或 HTTP 数据缓存。

```bash
systemctl status munch-dashboard munch-kiosk seatd
journalctl -u munch-dashboard -u munch-kiosk -b
cat /run/munch-dashboard/state
wlr-randr
```

DPMS 由 `/run/munch-dashboard/state` 驱动，优先 `wlopm`，再回退 `wlr-randr --off/--on`。排查“黑屏但 SSH 正常”时先区分网页服务、Wayland、面板背光三种故障。OLED 防烧屏像素微移不能代替超时熄屏。

### 4.2 labwc + wayvnc + waybar 无头桌面

`munch-desktop.service` 以 `linux` 用户运行 labwc，使用 `WLR_BACKENDS=headless` 和 pixman，默认 1920x1080@60Hz 并优先启用 `zh_CN.UTF-8` 中文环境。`/run/munch-desktop` 独立于物理 Kiosk，labwc、wayvnc 与 waybar 同属一个服务控制组。Waybar 顶栏提供快捷启动坞及 CPU、内存、温度、5G/USB 地址、电池和旁路状态；桌面菜单与快捷键可一键启动 `munch-browser`（Chromium 中文包装器）、PCManFM、Mousepad、Foot、Fuzzel、btop、本机 Dashboard 或热切换四档分辨率。

日常管理和连接：

```bash
munch-desktop-ctl status
munch-desktop-ctl status --json
munch-desktop-ctl mode
munch-desktop-ctl mode 1600x900@60Hz
sudo munch-desktop-ctl password rotate
sudo munch-desktop-ctl password show   # 仅在受信本机终端查看，勿复制进报告
sudo munch-desktop-ctl restart
journalctl -u munch-desktop -b

ssh -L 5900:127.0.0.1:5900 linux@172.16.42.1
# 支持 wayvnc TLS/RSA 认证的客户端连接 127.0.0.1:5900
```

`status --json` 的 `mode` 是实际模式，`configured_mode` 是保存值；`password_ready`、`rsa_ready`、`tls_ready` 仅表示文件非空可读，不代表已完成客户端登录验收。修改模式只作用于 HEADLESS/NOOP 输出，不改变物理屏 60 Hz。

可用 `/etc/default/munch-desktop` 设置 `MUNCH_DESKTOP_MODE`、`MUNCH_DESKTOP_ADDRESS`、`MUNCH_DESKTOP_PORT`、`MUNCH_DESKTOP_USER`、`MUNCH_DESKTOP_AUTH`。独立安装默认仅监听回环；K40S 镜像可监听所有地址，但 nftables 只放行 USB 和可信隧道。无认证模式强制限制回环，不应把 `5900` 暴露到 5G 或不可信 Wi-Fi。

### 4.3 60% 停充与 VSYS 旁路运维

`munch-charge-guard` 默认 60% 停充、45% 且温度不高于 39°C 复充，达到 42°C 也会停充。它写入 `pm8150b-charger/status`，不设置 `USBIN_SUSPEND`，因此停充时输入仍可向 VSYS 供电，USB NCM 保持连接。SMB5 温度区变化可能覆盖状态，所以停充期间每 30 秒重新断言。

```bash
systemctl status munch-charge-guard
cat /run/munch-power/charge_guard.json
cat /sys/class/power_supply/bq27z561-0/capacity
cat /sys/class/power_supply/bq27z561-0/temp
cat /sys/class/power_supply/pm8150b-charger/online
cat /sys/class/power_supply/pm8150b-charger/status
journalctl -u munch-charge-guard -b
```

`/etc/default/munch-charge-guard` 可设置 `CHARGE_STOP_PCT`、`CHARGE_RESUME_PCT`、`CHARGE_MAX_TEMP_C`、`CHARGE_POLL_SEC`。必须满足 `0 <= 复充 < 停充 <= 100`，轮询秒数为正。`mode=bypass` 与 `bypass_active=true` 要求停充且输入在线；未插充电器时显示 `discharging` 属于正常。排障时先确认 sysfs 节点和快照 `updated_ts` 在更新，不要用挂起 USB 输入或拔电池的方式验证。

### 4.4 USB NCM 高速链路与 5G 随身共享运维

`munch-usb-gadget.sh` 派生固定单播 MAC 并启用 `WINNCM` 描述符，已绑定 UDC 时默认拒绝在线重绑以保护 SSH 会话；`munch-usb-daemon.py`（`munch-usb-dhcp.service`）以 0.4 秒周期守护 `172.16.42.1/24` 与 DHCP。默认 `routerless` 模式不下发默认网关，电脑保持原有 Wi-Fi 出口；需要通过手机 5G/Wi-Fi 上网时可切换 `tethering` 模式：

```bash
sudo munch-usb-ctl status --json
sudo munch-usb-ctl diag --json
sudo munch-usb-ctl tune
sudo munch-usb-ctl tethering on
sudo munch-usb-ctl tethering off
```

也可通过 Dashboard 控制中心“USB 5G 共享”磁贴切换。Windows 宿主机可在仓库根目录运行 `.\usb-network\scripts\windows_host_setup.ps1 -CheckOnly`（或管理员 `-Apply`）自动配置 `172.16.42.1` 免代理绕过与接口跃点数；模式切换后客户端可通过 `ipconfig /renew` 立即获取新网关选项。

## 5. UFS 3.1、ZRAM 与写放大控制

Rootfs 是 4 KiB block ext4，256 MiB journal，启用 `fast_commit`，挂载参数 `noatime,errors=remount-ro`。不在 fstab 使用连续 `discard`，而用 `fstrim.timer` 批量回收。

```bash
findmnt -o SOURCE,FSTYPE,OPTIONS /
cat /sys/fs/ext4/*/mb_stats 2>/dev/null
systemctl status fstrim.timer
sudo fstrim -av
sudo e2fsck -fn /dev/disk/by-label/LINUX_ROOT  # 仅离线或确认只读检查环境
swapon --show
zramctl
journalctl --disk-usage
```

Docker 使用 `local` 日志驱动，`max-size=10m`、`max-file=3`，降低 JSON file 日志写放大。journald 也有独立大小限制。容器数据库、备份和频繁临时写入应评估独立卷与定期快照，不要把 ring log 当审计归档。

升级前使用 `lsblk -f`、`df -h`、`du -xhd1 /var/lib/docker` 判断空间。不要对挂载中的根文件系统做可写 `e2fsck`。若 ext4 因错误 remount-ro，先保存日志和数据，再离线检查，不要直接反复强制挂载。

## 6. 内核、模块与 EFI 的两种升级路径

### 6.1 配对原则与真实路径

一次升级需要同一次构建产生的 Image、peripheral/host DTB、initramfs、`/usr/lib/modules/<kver>` 和 GRUB 配置。当前 `CONFIG_MODVERSIONS=n`，多个构建都可能显示 `7.4.0+`，不能只比较版本字符串；必须记录 CI run、提交和整组 SHA256。只替换 Image 可能导致 USB、Wi-Fi、GPU、overlay2 或 Modem 失效。

当前设备 `/dev/sda29`（`MUNCHEFI`）挂载在 `/boot`，运行内核实际为 `/boot/boot/Image`，GRUB/EFI 文件在 `/boot/EFI/BOOT/`，initramfs 的模块安装输入目录为 `/boot/autoinst/`。先以 `findmnt /boot` 和实际镜像目录为准，不要套用旧文档的 `/boot/Image`。

### 6.2 路径 A：文件级更新 `/boot` + 解压模块到 `/`（保留 userdata）

此路径保留现有 EFI FAT32，不重写 `super`，适合保留 userdata 的原位升级：

1. 在另一工作树构建并运行测试，校验 bundle 中 `kernel-modules-munch.tar.zst`、`munch-efi-super.img.zst`、`uefi-munch-boot.img` 的 SHA256。文件级路径不需要写 `uefi-munch-boot.img`。
2. 备份 `/boot/EFI/BOOT/`、`/boot/boot/` 和 `/usr/lib/modules/<kver>`，确认 rootfs、`/boot` 容量与挂载读写状态。
3. 检查模块 tar 没有绝对路径、`..` 或危险链接，先把同构建模块解压到 `/usr/lib/modules/`，从归档取得实际 `KVER` 并运行 `sudo depmod -a "$KVER"`。这样重启前 rootfs 已具备新模块。
4. 将 `munch-efi-super.img.zst` 解压后只读 loop 挂载，核对其中 `grub.cfg` 的 `root=LABEL=LINUX_ROOT`、`cgroup_no_v1=all` 和 `systemd.unified_cgroup_hierarchy=1`。
5. 在 `/boot` 同一文件系统内暂存并替换 `/boot/EFI/BOOT/*` 与 `/boot/boot/*`，包括 Image、双 DTB、initramfs 和 GRUB EFI；核对源/目标哈希后 `sync`、卸载临时镜像，再重启。
6. 启动后核对 `uname -a`、`/proc/cmdline`、`/sys/fs/cgroup/cgroup.controllers`、`modinfo overlay`、GPU、USB NCM、5G 和关键服务，失败时成套恢复旧 EFI 与模块。

`/boot/autoinst/` 在此路径不会被清空，可以保留救援归档，但直接安装到 `/` 的模块不依赖它再次安装。跨 rootfs 与 EFI 两个挂载点的更新不具备事务性，暂存、`sync` 和成套回滚不可省略。

### 6.3 路径 B：Fastboot 整刷 `super`（会清空旧 `/boot/autoinst/`）

`build_uefi_and_efi_super.sh` 创建的是全新 FAT32，发布镜像中的 `/autoinst` 可以为空。因此以下旧顺序是错误的：先把模块归档放到旧 `/boot/autoinst/`，再 `fastboot flash super`。整刷会连同归档所在文件系统一起替换，预放归档必然丢失。

整刷前必须二选一：

- 新 `super` 镜像本身已包含与 Image 完全匹配的 `/autoinst` 模块归档，initramfs 首启安装、执行 `depmod` 并清理输入；
- 目标 rootfs 已在 CI assemble 或文件级步骤中注入同一构建的 `/usr/lib/modules/<kver>`，首启不依赖旧归档。

整刷 `super` 不等于必须刷 `userdata`。保留数据时禁止执行 `fastboot flash userdata` 或格式化 `LINUX_ROOT`；需要完整全新系统时才走独立的全量恢复流程。无论选择哪条路径，都不得写 `vendor_boot`、`dtbo`、`vbmeta`、`modem_a/b`、`persist`、`fsg`、`fsc`、`mdm1m9kefs*`、`modemst*`、`xbl`、`abl`、`tz`、`hyp`。

### 6.4 审计后的构建维护

- 固定上游 tag 与 SHA 不会自动吸收 stable 点版本；升级时同步工作流默认值、重放补丁并跑完整构建。
- `NFS_V4_1` 和 `NFNETLINK` 在配置脚本中没有同名最终输出，应分别通过 `NFS_V4` 与 `NETFILTER_NETLINK` 验证实际能力，不能误判功能缺失。
- ccache 低命中与缓存目录未保存属于构建效率问题；先统一 `CCACHE_DIR` 并验证两次连续构建，不借缓存实验改变内核参数。
- LSM、额外内核加固、模块签名、`NR_CPUS=64` 和功耗启动参数都是后续独立候选。每次只改一组，保留同一 rootfs、固件和负载做至少三轮对照，出现显示、Modem、容器或远程桌面回退就停止。

## 7. 仪表盘与 Docker 排障

Dashboard 对 POST 要求 `application/json`，限制请求体大小并拒绝非法 `Content-Length`、负长度、超大负载和畸形 JSON。`/api/custom` 必须 Bearer token；`/api/screen` 还允许受信本机 Kiosk。静态文件使用白名单 MIME 和文件名，路径穿越返回 404。

```bash
curl -i http://172.16.42.1:8090/api/stats
curl -s http://172.16.42.1:8090/api/gtasks
sudo cat /etc/munch-dashboard/token
cat /run/munch-docker/containers.json
systemctl status munch-docker-stats
sudo munch-health-doctor check --json
```

Google Tasks 面板与月历联动由 `/api/gtasks` 提供，离线乐观变更与 OAuth 令牌脱敏保存在 `/var/lib/munch-dashboard/gtasks_*.json`（权限 `0600`，`GET /api/gtasks` 永远不回显 `client_secret`、`refresh_token` 或 `access_token`）；若设备无直连 Google 出口，可在宿主机运行 `python kernel/scripts/sync_google_tasks.py --host 172.16.42.1` 完成代理同步。日常全栈热更新与远程体检推荐在宿主机使用 `python ops/scripts/munch_deploy.py status --json` 或 `deploy-all`，设备端可通过 `sudo munch-health-doctor scene dorm` 一键恢复 60% 桌面停充与免抢网关直连模式，或运行 `sudo munch-install-tailscale.sh --dry-run` 校验 5G 异地组网前置条件。

Docker 快照为空不一定是 Docker 停止：检查 socket 是否存在、daemon 是否运行、cgroup 路径和导出器日志。导出器会重连事件流；如果网页拿到半份 JSON，检查是否绕过原子快照直接写目标文件。不要把 `munch-dash` 加入 `docker` 组作为修复手段。

`net_io` 为 `↓/↑` 时来自容器 init 网络命名空间的累计接口字节，不是采样间隔速率；显示 `R/W` 表示进程网络不可读而回退到了块设备 `io.stat`。容器重启后必须重新 inspect PID 并核对 `/proc/<pid>` inode，不能沿用旧 PID。没有容器时空快照 `[]` 属正常，不能据此验收实时网络流量。

`docker run -p` 的 NAT 规则由 Docker 动态维护，主机 `inet filter forward` 仍是边界。验证公网暴露应从独立外部网络实测；本机 `ss -lntup` 只能证明监听，不能证明防火墙放行。

## 8. GRUB 救援与 Fastboot 恢复

### 8.1 启动前救援

开机选择 `Redmi K40S USB Rescue Shell (172.16.42.1:23)`，电脑通过 USB 连接后使用 Telnet 23。救援 initramfs 不依赖完整 rootfs 中的 SSH，可以检查 `LINUX_ROOT`、`MUNCHEFI`、模块归档和启动日志。Telnet 无加密，只允许物理 USB 临时使用，完成后立即退出救援。

可处理的典型故障：GRUB root label 错误、DTB 角色选错、模块归档未安装、rootfs 需要离线 fsck、误改 ssh/nftables 导致失联。救援中挂载普通 ext4/vfat 前先确认设备 mapper 与分区标签，不使用仓库文档里可能随设备变化的 `/dev/sdaNN` 作为盲写目标。

### 8.2 全量恢复 Linux

完整产物对应：

| 产物 | 目标 |
| --- | --- |
| `uefi-munch-boot.img` | `boot_a` / `boot_b` |
| 解压后的 `munch-efi-super.img` | `super` |
| 解压后的 `munch-rootfs-userdata*.simg` | `userdata` |

先校验文件 SHA256 和 Fastboot 设备序列号，确认是 `munch`。`fastboot flash userdata` 会清空手机数据。不要写 `vendor_boot`、`dtbo`、`vbmeta`、`modem_a/b`、`persist`、`fsg`、`fsc`、`mdm1m9kefs*`、`modemst*`、`xbl`、`abl`、`tz`、`hyp`。完整命令保持 [`kernel/README.md`](../kernel/README.md) 第五节为准。

### 8.3 回退 MIUI / HyperOS

1. 备份 Linux rootfs、SSH/VNC 密钥、Docker 卷和本机固件。
2. 下载与设备型号、地区、原 bootloader 解锁状态匹配的官方 Fastboot ROM，核对发布来源和压缩包校验。
3. 进入 Fastboot，使用官方 `flash_all` 脚本；不要使用会重新锁定 bootloader 的 `flash_all_lock`。
4. 原厂包恢复 boot、super 并格式化 userdata。首次启动完成 Android 自检后，再决定是否恢复个人资料。

如果设备无法进入 Fastboot，优先检查线缆、按键、USB 驱动和供电。EDL、售后授权或跨型号 ROM 不属于本项目的可逆救援流程，不要用它们试验。

## 9. 最小故障定位表

| 现象 | 先检查 | 不要做 |
| --- | --- | --- |
| 电脑没有 `172.16.42.1` | peripheral DTB、DWC3/NCM、usb0/dnsmasq、USB 线 | 切 host DTB 后仍期待 NCM |
| GRUB 有菜单但 root 不挂载 | `LINUX_ROOT`、UFS、initramfs、模块 | 随手改 GPT 分区序号 |
| 5G 无服务 | Sahara 镜像映射、SIM、QRTR、NAS、APN | 挂载 EFS 为可写 |
| 短信重复或缺失 | WMS route、去重状态、NV slot、300 秒轮询日志 | 在 journal 输出完整 PDU/验证码 |
| Docker 页面无数据 | dockerd、socket、导出器、cgroup | 把 Web 用户加入 docker 组 |
| 远程桌面黑屏 | `munch-desktop-ctl status --json`、headless output、wayvnc 认证、labwc 日志 | 与物理 Kiosk 共用 XDG runtime，或把密码贴进报告 |
| 到 60% 仍显示充电 | charger `online/status`、温度、快照时间、守护日志 | 挂起 USB 输入，导致 VSYS/NCM 一起断开 |
| Docker `net_io` 变成 `R/W` | 容器 init PID、网络 namespace、proc 权限 | 把块 I/O 回退值当网络流量 |
| 5G 下大文件/TLS 卡顿 | MTU/MSS/PMTUD、CAKE、信号质量 | 全局关闭所有 ICMP/ICMPv6 |
| 内核升级后大量模块失败 | `uname -r` 与 `/usr/lib/modules` 配对 | 从不同构建复制单个 `.ko` |
