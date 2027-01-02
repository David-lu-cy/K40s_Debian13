# K40S Debian 13 宿舍运维套件

适用于骁龙 870、12 GB 内存的 Redmi K40S（munch）。宿主机用 Python 3.10+ 和 OpenSSH，设备端用 Debian 13 自带的 Python 3、systemd 和网络工具。运维脚本与单测只用 Python 标准库。运行 Shell 自测需要 Bash 和 awk，Windows 可用 Git for Windows。

| 入口 | 用途 |
| --- | --- |
| [munch_deploy.py](scripts/munch_deploy.py) | 从宿主机采集状态、备份设备固件与用户数据、发布前端与服务 |
| [inject_ops.py](scripts/inject_ops.py) | 将运维工具与单元写进离线 rootfs overlay |
| [munch-health-doctor](overlay/usr/local/bin/munch-health-doctor) | 在设备上检查、有限自愈、切换充电和能效场景 |
| [munch-install-tailscale.sh](overlay/usr/local/sbin/munch-install-tailscale.sh) | 安装 Tailscale，按需把 USB 子网发布到个人网络 |
| [docker-compose.dorm.yml](templates/docker-compose.dorm.yml) | 低写入的自托管示例，默认只发布到本机 |

## 宿主机工作流

以下宿主机命令从总仓根目录执行。`--self-test` 完全离线。其余 `munch_deploy.py` 子命令会连接指定设备。先通过可信渠道确认设备 SSH 主机指纹并配置公钥登录和 known_hosts。默认连接 `linux@172.16.42.1`，要求 `sudo -n` 可用，不提示输入密码，不自动接受未知主机密钥。所有设备子命令都接受 `--host [用户@]地址` 和 `--ssh-key 文件`，也可以用已登记的 Tailscale 名称。

### 1. 检查设备、备份固件与用户数据

```bash
python ops/scripts/munch_deploy.py status
python ops/scripts/munch_deploy.py status --host 172.16.42.1 --ssh-key ~/.ssh/id_ed25519 --json
python ops/scripts/munch_deploy.py backup-firmware --out "G:\K40S-Firmware-Backup\munch-device-firmware-backup.tar.gz"
python ops/scripts/munch_deploy.py backup-user
python ops/scripts/munch_deploy.py backup-user --exclude-docker-volumes
```

`status` 通过标准输入发送只读探针，首次安装前也能用。输出包含运行内核、内核命令行给出的 A/B 槽、boot 与 modem 双槽分区存在性、根分区与 EFI 挂载源、内存、最高热区温度以及六项健康检查。内核未披露当前槽时返回 `unknown`。服务矩阵区分 active、failed、inactive、not-found 和 unknown。不会抓取短信、控制台令牌或进程的完整命令行到报告。

Windows 备份默认使用上例路径，其他系统默认写入 `~/K40S-Firmware-Backup/`。归档只能写在仓库外，内容限于以下目录。

- `/usr/lib/firmware/qcom/sm8250/xiaomi/munch`
- `/usr/lib/firmware/ath11k`

设备端 GNU tar 跟随固件目录里的链接，打包实际文件。宿主机写同目录临时文件，校验 gzip CRC、tar 结束块、成员类型与路径，并要求两个目录各含非空文件。验证成功后替换目标并打印 SHA256，失败保留原备份。建议每次用带日期的不同文件名，另存校验值。备份包含设备专有固件，请私有保存。它不包含 Android 原始分区、EFS、用户数据、密钥或 Docker 卷。

`backup-user` 默认在仓库外写入 `G:\K40S-Backups\<时间戳>\`（非 Windows 为 `~/K40S-Backups/<时间戳>/`），打包 `/var/lib/munch-dashboard`、`/var/lib/munch-modem/inbox.json`、`/home/linux` 与 `/etc`（排除缓存、journal 与 `/var/lib/docker` 主目录），默认一并枚举并归档 Docker 命名卷 `_data`，输出 `user-data.tar.gz`、按需 `docker-volumes.json` 与 `docker-volumes.tar.gz`、`RESTORE.md` 及 `SHA256SUMS`。参阅[总仓运维手册](../docs/OPERATIONS_AND_TROUBLESHOOTING.md)。

### 2. 选择更新范围

```bash
python ops/scripts/munch_deploy.py deploy-ui
python ops/scripts/munch_deploy.py deploy-ui --wallpaper ./wallpaper.png
python ops/scripts/munch_deploy.py deploy-ui --we-pkg ./scene.pkg
python ops/scripts/munch_deploy.py deploy-services
python ops/scripts/munch_deploy.py deploy-all --wallpaper ./wallpaper.png
python ops/scripts/munch_deploy.py status --json
```

- `deploy-ui` 调用 [Dashboard 构建器](../dashboard/scripts/build_dashboard.py)，只写临时构建目录，发布到 `/usr/share/munch-dashboard/`。默认程序化星空，两种自定义壁纸选项互斥。二进制图片保持原字节，HTML 最后替换。刷新浏览器即可查看，无服务重启。
- `deploy-services` 按 `kernel → docker → remote-desktop → usb-network（存在时）→ ops` 合并 overlay，后者覆盖同名文件，保留线上前端。`deploy-all` 同时构建前端，接受相同的壁纸参数。不指定壁纸时会恢复默认前端。
- 服务部署覆盖 overlay 内的系统配置，包括 fstab、防火墙、SSH 配置片段、APN 和 Docker 配置。部署前保存本机定制项并审阅差异。不会刷写分区、安装内核或删除已撤下的旧资源，也不会自动安装 Docker、Tailscale 或启用定时器。

**传输与回滚范围**　内存中构建普通文件 tar，文本使用 LF，脚本 0755，配置 0644。设备端加排他锁并核对 SHA256，拒绝路径穿越、链接和非法成员。先在目标文件系统暂存所有文件，再逐文件原子替换。替换出错时按逆序恢复旧文件。跨文件系统没有整体原子切换保证，断电或服务重载失败后需检查状态并按需重新发布已知可用版本。

**受保护文件**　在打包和接收两端均排除以下路径。若已存在的桌面凭据或令牌为空，或 TLS 密钥与证书缺一，部署会在重载前中止，防止旧服务初始化逻辑重新生成它们。

```text
/etc/munch-desktop/vnc-password
/etc/munch-desktop/rsa_key.pem
/etc/munch-desktop/tls_key.pem
/etc/munch-desktop/tls_cert.pem
/etc/munch-dashboard/token
/var/lib/munch-dashboard/gtasks_auth.json
/var/lib/munch-dashboard/gtasks_cache.json
/etc/munch-usb/mac.env
```

**保持 USB 管理链路**　服务更新执行 daemon-reload，在工具可用时运行 `/usr/local/bin/munch-usb-ctl tune`，只对 control-helper、dashboard、kiosk、desktop 和 usb-dhcp 的已活动实例执行 `try-reload-or-restart`。gadget 未活动时跳过依赖它的 DHCP。不会解绑 ConfigFS UDC、关闭 usb0、重启 SSH、蜂窝或防火墙。桌面重载会中断 VNC 会话。

只有 `deploy-services` 和 `deploy-all` 支持显式 `--reboot`。在安装前和实际重启前各检查一次 `/boot/EFI/BOOT/grub.cfg`、`/boot/boot/Image` 和 `/usr/lib/modules/$(uname -r)/modules.dep` 是否均为非空普通文件。检查只能排除文件缺失，无法保证引导成功。重启会中断所有连接。

## 设备端巡检和场景

```bash
sudo munch-health-doctor check
sudo munch-health-doctor check --json
sudo munch-health-doctor heal --dry-run
sudo munch-health-doctor heal
sudo munch-health-doctor scene dorm
sudo munch-health-doctor scene travel
sudo systemctl enable --now munch-health-doctor.timer
sudo journalctl -u munch-health-doctor.service -n 40
```

每组按通过的检查比例计分，六组等权平均得到 0–100 分。JSON 的 `checks` 每组含 `ok`、`percent`、`metrics` 和 `advice`。分数用于定位问题，未接 USB、未插 SIM、关闭桌面等合理场景也会产生提示。`check` 成功采样时返回 0，可按 JSON 指标自行告警。

| 分组 | 采样与判定 |
| --- | --- |
| power | 检查守护快照新鲜度、PMIC 与电量计。桌面 60% 停充、45% 复充，出行 100%/95%。电池不超过 42°C，到达温保点或电量上限且接电时应已停充。 |
| usb | 读取 NCM 配置链接、carrier、UDC SuperSpeed、fq、txqueuelen ≥1000 和运行中 dnsmasq 的 DHCP 选项。 |
| mobile | 核对基带注册、5G SA、rmnet_data0 全局地址、MTU 1400 与在线 nftables TCP MSS 钳制。仅有 `5G NR` 时 SA 为 null，提示进一步核对。 |
| storage | UFS 根分区至少留 10% 空间，核对 ext4 fast_commit、ZRAM 启用状态及原始字节/压缩字节。空闲时压缩比为空。 |
| display | 确认物理屏 Kiosk、Dashboard 8090、无头桌面 5900 的服务和本机 TCP 监听。未做实际 VNC 登录。 |
| services | 展示 systemd 核心矩阵与失败项，检查 SSH、nftables、充电守护和控制助手是否活动，并在 `tailscaled` 已启动时校验 Tailscale 登录接入状态（`Running` / `NeedsLogin`）。 |

定时器开机约 3 分钟后开始，每 15 分钟只读巡检。`heal` 只对状态为 failed 的 `munch-charge-guard`、`munch-control-helper`、`munch-dashboard`、`munch-kiosk`、`munch-desktop` 执行 start。不会启动主动关闭的服务，也不操作 SSH、USB、基带、Docker 引擎或防火墙。

场景通过 `/run/munch-control/control.sock` 发送一行 JSON。`dorm` 选择 `desk60 + balanced`。识别到 dnsmasq 正在发布 USB 默认网关且 gadget 与 DHCP 均在运行时，写入本次启动有效的 DHCP 覆盖项，只重启用户态 DHCP，客户端续租后生效。设备不改全局转发或 NAT。若返回 `unknown`，需核实实际 DHCP 实现。`travel` 选择 `travel100 + powersave` 并保留当前 USB 设置。温度保护始终由充电守护控制。

若控制套接字缺失或拒绝连接，写入 `/var/lib/munch-power/charge_mode.json` 和 `/run/munch-control/state.json`。充电守护下轮读取设置，CPU 需要恢复助手后再执行一次场景命令。助手明确拒绝、响应格式错误或超时会直接报错。

## Tailscale 通过 5G 回到宿舍

先确认蜂窝数据可用，检查 `/etc/nftables.conf` 和线上 inet filter 的 input 链含 `policy drop` 及下列规则。安装器校验这两处，不会改写 input 或清空规则集。

```nft
iifname "tailscale0" tcp dport { 22, 5900, 8090 } accept
```

```bash
sudo munch-install-tailscale.sh --dry-run
sudo munch-install-tailscale.sh
sudo munch-install-tailscale.sh --status
tailscale ip -4
```

安装器从 `https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg` 下载二进制公钥，检查唯一主密钥指纹 `2596A99EAAB33821893C0A79458CA832957F5868`。使用 `/usr/share/keyrings/tailscale-archive-keyring.gpg` 和独立 `signed-by` APT 源。遇到密钥轮换须先独立确认新指纹。按 `tailscale up` 的提示在浏览器登录，将可信客户端加入同一 tailnet，限制访问策略到自己的设备。只连接手机本机时无需子网路由。使用其 Tailscale 地址或 DNS 名访问 SSH 22、WayVNC 5900、OLED 控制台 8090，保留各服务原有认证。

### 可选 USB 子网路由

```bash
sudo munch-install-tailscale.sh --dry-run --enable-subnet-router
sudo munch-install-tailscale.sh --enable-subnet-router
```

5G 是手机上行。路由功能只向 tailnet 发布 usb0 下的 `172.16.42.0/24`，用于访问宿舍接在 USB 上的电脑。启用前检查异地客户端无同网段冲突，且没有需保留的其他发布路由，`tailscale set --advertise-routes` 会替换发布列表。保持 Tailscale 子网 SNAT 开启，在管理控制台批准该网段并按最小范围设置访问授权。Linux 客户端按需启用 `tailscale set --accept-routes=true`。

`munch-tailscale-router.service` 随开机打开 IPv4 转发，保留 forward 默认丢弃，仅追加 tailscale0 到 usb0 指定子网的规则。支持时为 rmnet_data0 和 usb0 开启 `rx-udp-gro-forwarding`。手动 reload nftables 后运行 `sudo systemctl restart munch-tailscale-router.service` 补回运行时规则。撤销时清空发布列表、取消后台批准，执行 `sudo systemctl disable --now munch-tailscale-router.service`，再按维护计划重载 nftables 或重启以清除运行时规则。Docker 与其他共享功能也可能需要 IP 转发，停用路由不会强制关闭全局转发。

## 轻量容器模板

将 [Compose 文件](templates/docker-compose.dorm.yml) 单独放到已安装 Docker Compose 的设备目录。默认启动 IT-Tools（8081）和 Uptime Kuma（3001），可选 `storage` 配置启用 Alist（5244）。所有服务指定 ARM64 与 CPU、内存限制，json-file 每份日志 5 MiB、最多两份。临时写入使用 tmpfs，监控和网盘数据使用独立命名卷。建议降低高频探测和历史保留天数，定期备份卷，上线前审核并固定镜像摘要。

```bash
docker compose -f docker-compose.dorm.yml config
docker compose -f docker-compose.dorm.yml up -d
docker compose -f docker-compose.dorm.yml --profile storage up -d
```

默认 `MUNCH_BIND=127.0.0.1`。先经 SSH 本地转发完成初始化并设置自己的管理员凭据，不要把口令写进模板。需要 USB 直连时可在命令前设置 `MUNCH_BIND=172.16.42.1`。绑定 tailscale0 时使用 `MUNCH_BIND="$(tailscale ip -4)"`，先确认地址已分配。Docker 发布端口受 NAT 和 forward 链影响，现有规则不会自动向 tailnet 放行这些容器端口。优先保留回环绑定并用 SSH 隧道，不要为此全局开放转发。

## 离线注入与验证

```bash
python ops/scripts/inject_ops.py --inject-overlay ./staging/overlay
python ops/scripts/inject_ops.py --self-test
python ops/scripts/munch_deploy.py --self-test
python ops/overlay/usr/local/bin/munch-health-doctor --self-test
bash ops/overlay/usr/local/sbin/munch-install-tailscale.sh --self-test
python -m unittest discover -s ops/tests -v
```

选择独立暂存目录，注入器只复制 `ops/overlay`，不自动启用服务。相同内容二次注入为零更新。Compose 模板保留在宿主机供手工审阅。上述自测不连接设备、不安装软件、不切换实际硬件状态。
