# Redmi K40S (`munch`) Debian 13 Docker CE 定制优化子项目

> 专为 **Redmi K40S / POCO F4（骁龙 870，12 GB RAM + 256 GB UFS 3.1，主线 Linux 7.4 / Debian 13 `trixie`）** 定制的 **官方 Docker CE 集成、硬件针对性调优、5G/公共 Wi-Fi 防裸奔隔离与零提权仪表盘监控** 子项目。

---

## 一、目录结构

```text
docker/
├── README.md                              # 架构设计、K40S 针对性优化说明与注入/在线安装指南
├── overlay/                               # 写入 Debian 13 根文件系统的配置与守护脚本
│   ├── etc/
│   │   ├── docker/daemon.json             # UFS 3.1 防写放大、cgroup v2、内存与网段避让调优
│   │   ├── modules-load.d/95-munch-docker.conf # 开机预载 overlay / br_netfilter / nf_conntrack
│   │   ├── NetworkManager/conf.d/90-munch-docker-unmanaged.conf
│   │   ├── sysctl.d/95-munch-docker.conf  # 双栈桥接转发、13 万连接追踪与密钥/inotify 扩充
│   │   └── systemd/system/
│   │       ├── docker.service.d/10-munch-k40s.conf
│   │       └── munch-docker-stats.service # 零提权事件驱动容器快照服务
│   └── usr/local/sbin/
│       ├── munch-docker-stats.py          # 监听 /events 阻塞式导出 /run/munch-docker/containers.json
│       └── munch-install-docker-ce.sh     # 官方 GPG 指纹锁定的 Docker CE 安装脚本（支持国内镜像源）
├── scripts/
│   └── inject_docker.py                   # 宿主机侧 overlay 注入与私有加速源定制工具
└── tests/
    └── test_docker_subproject.py          # 配置不变量、LF 行尾与快照逻辑单元测试
```

---

## 二、针对 K40S 硬件与移动场景的专项优化

1. **256 GB 板载 UFS 3.1 闪存寿命保护与八核并行拉取**
   - **二进制压缩环形日志**：`daemon.json` 默认启用 `"log-driver": "local"`（`max-size=10m`, `max-file=3`），将单容器日志写入封顶在 30 MB 并自动压缩归档，避免 24×7 刷写 `json-file` 损耗板载 UFS 闪存，同时不挤占系统 `journald` 的 100 MB 配额。
   - **八核 `unpigz` 解压加速**：自动安装轻量的 `pigz`，激活 `dockerd` / `containerd` 多核并行层解压，跑满骁龙 870 八核 Kryo 585。
   - **首次开机扩容保护**：`10-munch-k40s.conf` 强制 `After=munch-growfs.service nftables.service`，确保首次启动 `userdata` 扩满 224.8 GiB 且基础防火墙就绪后再初始化 `/var/lib/docker`。
2. **12 GB 内存、CPU 空转抑制与 USB 救砖存活分层**
   - **原生 `systemd` Cgroup v2**：`native.cgroupdriver=systemd` 配合内核 `CFS_BANDWIDTH` 与 `BLK_CGROUP`，完整支持 `--cpus` 限核与块设备 I/O 限速。
   - **零 `docker-proxy` 内存开销**：`"userland-proxy": false` 关闭用户态端口转发进程，改由内核 Netfilter 直接转发，每映射一个端口节省约 15–25 MB 常驻内存。
   - **修复容器高 FD 上限 100% 占核耗电**：将容器默认 `nofile` 锁定为 `65536:65536`，规避 Debian 13 `systemd` 超大 `RLIMIT_NOFILE` 引发旧版 Java / Python / 基础镜像遍历文件描述符导致大核满载发热的问题。
   - **OOM 存活分级与多层沙箱**：`dockerd` 设为 `OOMScoreAdjust=-200` 且开启 `"live-restore": true`——内存极限时优先回收超限容器（`0`），同时保证 `sshd` 与 USB NCM 网卡守护优先级高于 `dockerd`，绝不丢失 `172.16.42.1` 救砖连接；配合 Linux 7.4 内核 `AppArmor + Landlock + Seccomp-BPF` 原生启用 `docker-default` 容器强制访问控制。
   - **内核容器栈深度增强**：Linux 7.4 内核同步关闭 `CMDLINE_FORCE` 以激活 GRUB `cgroup_no_v1=all` 纯净统一层级，内置 `/dev/net/tun` 与 `binfmt_misc`（免竞态运行 `amd64` 跨架构镜像），并补齐内核态 `WireGuard`、Docker 29 `nftables`（`netdev`/`redir`/`fib`）、旁路由容器 `TPROXY`/`Socket`/`IPSet`、套接字 `sock_diag`、`FUSE_PASSTHROUGH` 零拷贝直通、`device-mapper` 及 `CIFS`/`NFSv4`/`exFAT`/`NTFS3`/`Btrfs` 容器挂载支持。
3. **5G SA (`MTU 1400`) 防黑洞、网段避让与 `-p` 端口防裸奔**
   - **子网精准避让**：`docker0` 固定 `172.17.0.1/24`，Compose 地址池设为 `172.28.0.0/14`（按 `/24` 切分，可容纳 1024 个项目网络），彻底避开 K40S USB NCM（`172.16.42.0/24`）、Tailscale（`100.64.0.0/10`）及常见家用局域网。
   - **5G 蜂窝网动态 MSS 钳制**：联动 [`kernel/overlay/etc/nftables.conf`](../kernel/overlay/etc/nftables.conf) 在 `forward` 链按出口路由 MTU 自动钳制 TCP MSS，解决容器经 5G `rmnet_data0`（`MTU 1400`）访问 HTTPS 时的 PMTUD 黑洞卡死问题，同时不影响 Wi-Fi / USB（`MTU 1500`）满速传输。
   - **阻断 `docker run -p` 绕过防火墙暴露至 5G 公网**：`nftables.conf` 仅原子替换 `table inet filter`（重载不冲刷 Docker NAT 表），并将 `forward` 链设为 `policy drop`，默认仅放行容器主动出网以及本机 `lo` / 物理 `usb0` 访问 `-p` 映射端口，杜绝容器端口在 5G IPv6/IPv4 或公共 Wi-Fi 下意外裸奔。
   - **NetworkManager 免打扰**：禁止 NM 扫描 `docker0` / `br-*` / `veth*`，消除容器启停引起的路由抖动与后台唤醒。
4. **零提权、零空转轮询的 `:8090` 仪表盘容器监控**
   - `munch-docker-stats.service`（随 `docker.service` 启停，`PrivateNetwork=yes`）通过 UNIX 套接字订阅 `/events` 容器事件流——无容器变动时内核休眠 **0% CPU、0 定时唤醒**，仅在容器启停时毫秒级原子更新 `/run/munch-docker/containers.json`（`0644`）。
   - `munch-dashboard.py`（非特权 `munch-dash` 用户）直接读取该只读快照，**无需将 Web 进程加入等价 `root` 权限的 `docker` 组**。

---

## 三、使用方式

### 方式 A：构建期注入 Debian 13 Rootfs（推荐）

在宿主机打包内核与根文件系统前，将本子项目配置注入 [`kernel/overlay`](../kernel/overlay)：

```bash
# 1. 标准注入（CI 构建默认从官方 download.docker.com 拉取并校验 GPG 指纹 9DC8...CD88）
python3 docker/scripts/inject_docker.py --inject-overlay kernel/overlay

# 2.（可选）国内本地构建或预设私有镜像加速源（不会污染本公开子项目源码）
python3 docker/scripts/inject_docker.py \
  --inject-overlay kernel/overlay \
  --apt-mirror tuna \
  --registry-mirror https://your-private-mirror.example.com
```

注入后执行 [`kernel/scripts/build_rootfs.sh`](../kernel/scripts/build_rootfs.sh)（或触发 GitHub Actions 云端构建）即会自动预装 Docker CE、Buildx 与 Compose v2。

### 方式 B：在已刷机的 K40S 真机上在线安装（无需重刷 `userdata`）

```bash
# 从电脑通过 USB NCM (172.16.42.1) 将优化配置同步至手机并一键安装 Docker CE（国内网络推荐加 --mirror tuna）
scp -r docker/overlay/* linux@172.16.42.1:/tmp/
ssh linux@172.16.42.1 "sudo cp -a /tmp/etc/. /etc/ && sudo cp -a /tmp/usr/. /usr/ && sudo chmod 0755 /usr/local/sbin/munch-install-docker-ce.sh /usr/local/sbin/munch-docker-stats.py && sudo /usr/local/sbin/munch-install-docker-ce.sh --mirror tuna"
```
