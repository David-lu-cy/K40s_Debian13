# K40S USB NCM 管理网与网络共享

一根数据线提供固定的 `172.16.42.1/24` 管理地址。默认 `routerless` 只给电脑分配同网段地址，电脑继续走原有 Wi-Fi 网关和 DNS。需要使用手机的 5G 或 Wi-Fi 时，在 K40S 上运行 `sudo munch-usb-ctl tethering on`。两种模式使用同一个 `usb0`、MAC 和管理地址。

## 数据路径与运行文件

| 组件 | 职责 |
| --- | --- |
| [Gadget 脚本](overlay/usr/local/sbin/munch-usb-gadget.sh) | 初始化 ConfigFS、NCM、MAC 与 Windows 描述符，按 Type-C 角色绑定或释放 UDC |
| [控制器](overlay/usr/local/bin/munch-usb-ctl) | 读取状态、调优队列、应用独立 NAT 表并持久化模式 |
| [守护进程](overlay/usr/local/sbin/munch-usb-daemon.py) | 每 0.4 秒检查链路、修复地址、管理 DHCP 子进程，缺少 dnsmasq 时直接提供 DHCPv4 |
| [udev 规则](overlay/etc/udev/rules.d/90-munch-usb-gadget.rules) | 在控制器出现或角色变化时异步启动 Gadget 单元，让 NetworkManager 忽略 `usb0` |
| [Gadget 单元](overlay/etc/systemd/system/munch-usb-gadget.service) | 开机执行一次，后续允许 udev 再次触发 |
| [DHCP 单元](overlay/etc/systemd/system/munch-usb-dhcp.service) | 长期运行监控和 DHCP，单独重跑 Gadget 不会停止监控 |

`/var/lib/munch-usb/state.json` 保存共享偏好。文件缺失或内容无效时使用直连模式。`/run/munch-usb/` 存放 `dnsmasq.conf`、租约、重载通知 `dhcp.reload` 和状态快照 `status.json`。控制器与守护进程共用模式锁。root 查询状态时通过同目录临时文件原子替换快照，权限为 `0644`。

## Windows 11 枚举与固定 MAC

1. 脚本加载高通 VBUS、Type-C、TCPM、libcomposite 和 NCM 模块，挂载 ConfigFS，在 `/sys/kernel/config/usb_gadget/g1` 创建 `functions/ncm.usb0` 和 `configs/c.1`。
2. 首次配置使用 `/etc/munch-usb/mac.env` 中合法、互异的单播地址。按字段读取，不执行文件中的命令。缺省字段从 `/etc/machine-id` 的 SHA-256 摘要派生，回退到 `/proc/device-tree/serial-number`。首字节固定为 `02`，设备端与电脑端末字节分别为 `01`、`02`。两种标识都缺失时使用统一的备用种子，多机部署应显式设置独立地址。
3. 保留 VID/PID `1d6b:0104` 和序列号 `munch-linux`。支持 Microsoft OS Descriptors 的内核会设置 `use=1`、`b_vendor_code=0xcd`、`qw_sign=MSFT100`，将配置链接到 `os_desc/c.1`，并在 `os_desc/interface.ncm/compatible_id` 写入 `WINNCM`，供 Windows 11 匹配内置 NCM 驱动。可选节点缺失时仍尝试标准 CDC NCM 枚举，可用 `status` 核对实际的 `os_desc` 和 `compatible_id`。
4. 设备模式优先沿用已绑定的有效控制器。重复运行只拉起接口、替换同一地址并执行 `tune`，不会清空 UDC。未绑定时若角色为 `none`，请求切换到 `device`。明确进入 OTG `host` 且外设链路已离线时释放 UDC，支持 U 盘、显示扩展坞等。角色通知先到而原链路仍在线时推迟释放。

可选的 `/etc/munch-usb/mac.env` 示例为

```ini
DEV_ADDR=02:40:50:00:00:01
HOST_ADDR=02:40:50:00:00:02
```

`munch-usb-ctl mac` 可预览下次配置使用的地址。修改文件不会改动现有连接。重启后重新创建 Gadget 时生效。`sudo /usr/local/sbin/munch-usb-gadget.sh --force-rebind` 会中断 USB 并重新枚举，只能在有独立管理通道的维护窗口使用。

## 骁龙 870 调优与热插拔

- 设置 `txqueuelen 2000`。安装了 `ethtool` 时尝试开启 GRO、GSO。用 `tc qdisc replace dev usb0 root fq` 做流间公平排队，已有根 `fq` 时保留现有队列。
- 将所有 RX 队列的 RPS、TX 队列的 XPS 和可写的 `dwc3*` 中断亲和性指向 CPU 4–6，十六进制掩码为 `70`。读取 `/sys/devices/system/cpu/online` 后只选在线大核。例如 CPU 5 离线时写入 `50`。三颗都离线时保留内核设置。驱动不提供的节点会跳过，可用 `diag` 核查。
- 守护进程每 0.4 秒观察 `carrier`、`operstate`、ifindex 和 UDC 状态，通过 ioctl 检查 IPv4 地址和掩码。重连、接口未拉起或管理地址丢失时，执行 `ip link set usb0 up`、`ip addr replace 172.16.42.1/24 dev usb0`、调优并刷新快照。控制器已出现而绑定缺失时，补跑普通 Gadget 脚本。
- **<1s 是设备侧发现并发起修复的目标**。线缆物理断开期间不能传输数据。Windows 重新枚举、驱动加载和 DHCP 续租另需时间，离线测试无法证明端到端时延或实际丢包率。

## 直连与 5G 随身网卡

| 项目 | 默认 `routerless` | `tethering` |
| --- | --- | --- |
| 地址池 | `172.16.42.10–50/24` | `172.16.42.10–50/24` |
| 租期 | 12 小时 | 1 小时 |
| Option 3 | 空，不下发网关 | `172.16.42.1` |
| Option 6 | 空，不下发 DNS | `223.5.5.5`、`119.29.29.29`、`1.1.1.1` |
| 电脑访问互联网 | 使用电脑原有出口 | 可经 K40S 当前默认出口转发 |

`dnsmasq` 通过 `--conf-file=/run/munch-usb/dnsmasq.conf` 前台运行，关闭 DNS 服务并只管理 `usb0`。直连配置中的 `dhcp-option=3` 和 `dhcp-option=6` 抑制默认网关和 DNS。缺少可执行文件或子进程退出时，内置 DHCPv4 服务把 UDP 67 绑定到 `usb0`，处理发现、请求、续租和释放，直连响应省略选项 3、6。

`tethering on` 使用 `nft -f -` 在单个事务中替换 `table inet munch_usb_nat`，并启用 IPv4 转发。`forward` 链在 `filter - 5` 优先级按路由 MTU 钳制 TCP MSS，适配蜂窝网络较小的 MTU。`postrouting` 只对从 `usb0` 进入且从其他接口转出的数据包做 masquerade。系统路由决定真实出口。状态优先报告默认路由，无默认路由时再查找在线的 `rmnet_data*` 或 `wl*`。共享前应确认手机自身已有可用的 5G 或 Wi-Fi 出口。

`tethering off` 仅按需删除 `inet munch_usb_nat`，保留 Docker、VPN 等共用的 `ip_forward` 设置。两种操作都不改 `inet filter`、Docker 表或 `usb0` 的链路和地址。总仓防火墙已允许 `usb0` 转发。自定义防火墙若拦截 forward，需要另行核对。共享偏好在重启后保留，守护进程会恢复 NAT。恢复失败时先提供直连 DHCP，每 5 秒重试。

模式切换原子更新 `state.json` 并写入重载通知。收到 SIGHUP 或观察到状态文件变更时，守护进程只重载 DHCP 配置并刷新状态，保留管理链路。**新选项随下一次 DHCP 续租生效**。已持有旧租约的 Windows 客户端可用 `ipconfig /renew "实际 USB 网卡名"` 单独续租，无需禁用网卡或释放所有租约。优先使用 USB 上网还需考虑 Windows 的接口跃点数。

## 运维

在设备的本地终端运行

```bash
sudo munch-usb-ctl status --json
sudo munch-usb-ctl diag --json
sudo munch-usb-ctl tune
sudo munch-usb-ctl tethering on
sudo munch-usb-ctl tethering off
sudo systemctl reload munch-usb-dhcp.service
sudo journalctl -u munch-usb-gadget.service -u munch-usb-dhcp.service -b
```

`status` 显示接口、载波、地址、模式、出口、实际 MAC、描述符、队列、NAT 和 UDC 状态。`diag` 另含链路统计、路由、各队列和中断掩码、卸载特性、转发开关、DHCP 配置与 NAT 规则。`sudo /usr/local/sbin/munch-usb-daemon.py --once` 适合在守护进程停止时做一次检查和修复，不会另起 DHCP 服务。

### Windows 主机

在仓库根目录打开 PowerShell。先用只读模式确认识别结果。`-Apply` 需要以当前用户的管理员权限运行，默认不改 hosts。以下各条按需选择。

```text
.\usb-network\scripts\windows_host_setup.ps1 -CheckOnly
.\usb-network\scripts\windows_host_setup.ps1 -Apply
.\usb-network\scripts\windows_host_setup.ps1 -Apply -AddHosts
.\usb-network\scripts\windows_host_setup.ps1 -Apply -InterfaceMetric 5
```

脚本将 `172.16.42.1`、`k40s.local` 合并到用户级和当前进程的 `NO_PROXY` 及 Windows 当前用户系统代理绕过列表 `ProxyOverride`，保留已有条目。已打开的应用可能需要重启才能读取新值。`-AddHosts` 遇到同名不同地址会停止。只调整具有 `172.16.42.x` 地址、USB 硬件 ID 和 NCM 描述的 IPv4 接口，默认跃点数 `500`，优先保留电脑的 Wi-Fi。需要优先走共享网关时可指定较低的跃点数，如 `5`。切回直连后可重新运行默认 `-Apply`。

## 注入与离线验证

在总仓根目录执行。注入器按白名单写入 6 个文件，规范化为 LF，设置可执行文件 `0755`、其余 `0644`，保留本机 MAC、持久化状态和其他覆盖层文件。Windows 文件系统无法表达完整的 POSIX 执行位，构建 Linux 镜像前可在 Linux 工作树重新运行注入命令。

```bash
python usb-network/scripts/inject_usb_network.py --self-test
python usb-network/scripts/inject_usb_network.py --inject-overlay kernel/overlay
python usb-network/overlay/usr/local/bin/munch-usb-ctl --self-test
python usb-network/overlay/usr/local/sbin/munch-usb-daemon.py --self-test
python -m unittest discover -s usb-network/tests -v
python -m unittest discover -s tests -v
```

目标系统需要 Python 3 标准库、systemd/udev、kmod、util-linux、iproute2、nftables 及内核 USB ConfigFS NCM 支持。推荐安装 `dnsmasq-base` 和 `ethtool`。总仓 rootfs 构建脚本已启用两个同名单元。离线测试使用临时根目录、模拟命令和合成 DHCP 报文，另用 POSIX shell 与 PowerShell 验证脚本分支。
