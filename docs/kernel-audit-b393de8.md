# K40S 内核与启动镜像审计

2026-12-28 · Redmi K40S / POCO F4（munch）· Debian 13 arm64

**先修正升级流程，再做性能实验。** 已确认整刷 `super` 会覆盖预先放在旧 EFI 分区里的模块包。性能方面，最有把握的是修复 CI 缓存和输入设备断开后的重复唤醒。内核参数先保留现值。

本次检查覆盖构建脚本、补丁选择、实际内核配置、模块、两份设备树及相关系统服务。安全部分限于防御配置和更新维护检查，未进行漏洞挖掘、利用测试或逐项 CVE 适用性判定。下列加固缺口不等同于已确认的内核漏洞，也不能据此排除漏洞。未连接、修改或重启手机。

## 一、先确认审计的是哪份镜像

| 对象 | 核对结果 |
|---|---|
| 版本差异 | 审计时聚合仓库 `main` 的 gitlink 是 `7b6915f`，本工作树 `kernel` 分支的 gitlink 是 `b14579a`，实际检出的内核子模块是 [`b393de8`](https://github.com/David-lu-cy/k40s-mainline-linux/commit/b393de8cc9c004ee9f03107b9d804e9c4f471f68)。后者已有 NFS、VLAN、IPVS 和 legacy iptables 构建修正。以下镜像结论只对应后者。 |
| 上游与构建 | [CI 52156854520](https://github.com/David-lu-cy/k40s-mainline-linux/actions/runs/52156854520) 成功。日志确认 `v7.4` 对应 `87b69755cfd30f028f8f8822a7f1ea88036f7d88`，应用 123 个 device、19 个 cachy 补丁，未应用 33 个可选 mglru 补丁。内核自带 MGLRU 已开启。 |
| 产物 | 下载 `k40s-munch-kernel-bundle`，UEFI、EFI super、模块包三项均匹配包内 SHA256 清单。内核为 `7.4.0+`，431 个 `.ko` 的 vermagic 首字段均为 `7.4.0+`。这验证了包内一致性，未验证设备上当前运行版本。 |
| 引导 | 解读 FAT32 镜像和 DTB 属性，GRUB 共 4 个入口。两份 DTB 仅 USB `dr_mode` 属性不同，默认为 `peripheral`，OTG 为 `host`。两者都保留 SLPI `status=fail`，均有 8 个 CPU 节点。UFS、ext4、VFAT、DWC3 QCOM、NCM 均内建。 |
| 本地检查 | Python 3.12 运行 `python -B -X utf8 -m unittest discover -s kernel/tests -v`，9/9 通过。仪表盘、基带守护进程、tqftpserv-v3 三项自测和 11 个 shell 脚本的 `bash -n` 均通过。编译依据为上述 ARM64 CI，本机未重新编译或启动内核。 |

内核 Image 的 SHA256 为 `e49af9d51a7c0fa58922998c35f2ea941a84e54cf962df3f8d53eef4e9e52ebf`。从 Image 内嵌 IKCONFIG 解出的原始配置 SHA256 为 `6879f7df149a9c7ead78a07c73517207fb581403f1b18de9594271911b505f9e`。下文路径相对聚合仓库，行号按 `b393de8`。

## 二、升级与安全加固

### 优先处理升级时的模块配套问题

`kernel/README.md:170–178` 建议先把模块归档放进旧系统的 `/boot/autoinst/`，再刷入新 `super`。`kernel/overlay/etc/fstab:2` 将 MUNCHEFI 挂在 `/boot`。`kernel/scripts/build_uefi_and_efi_super.sh:139–163` 新建该文件系统，实测发布包的 `/autoinst` 为空。`kernel/scripts/build_initramfs.sh:152–176` 会从启动时找到的 MUNCHEFI 取包。按上述顺序整刷会丢掉预放的归档。保留 userdata 时可能沿用旧模块，影响 MSM 显示、无线、ZRAM、OverlayFS 和 Netfilter 等功能。

- **文件级更新**应保留已有 EFI 文件系统，核对实际挂载点，同步同一构建的 Image、两份 DTB、initramfs 和待安装模块包。当前挂载关系下运行系统中的内核路径是 `/boot/boot/Image`，归档目录是 `/boot/autoinst/`。先备份、核验容量及文件哈希，保留回退入口。
- **整镜像更新**应在写入前确认新镜像本身含匹配的模块归档，或确保目标根文件系统已具备同一构建的模块。两条路径分开写进文档。根文件系统与内核一起全新构建时，CI assemble 另有模块注入步骤。
- 当前 `CONFIG_MODVERSIONS` 关闭，多个构建可能共用 `7.4.0+`。仅比较版本字符串不足以证明 ABI 一致。建议把 Image、DTB、initramfs、模块包哈希和构建 ID 绑定在同一份清单中，回滚时成套恢复。[内核模块版本说明](https://docs.kernel.org/kbuild/modules.html#module-versioning)

### 加固顺序

| 优先级 | 证据与建议 |
|---|---|
| 高，设备交付前 | `kernel/scripts/build_rootfs.sh:129–148` 未注入公钥时有共用的首次登录口令、强制改密和源地址限制，管理用户可免密 sudo。`kernel/scripts/build_initramfs.sh:211–216` 在主动救援或找不到根分区时提供免认证 USB 管理终端。建议交付镜像使用设备专属公钥或一次性凭据，将救援授权与明确的本机确认绑定。保留可信设备上的离线恢复办法，先验证无屏救援与密钥丢失时的恢复，避免直接关闭唯一管理入口。[Debian SSH 配置](https://manpages.debian.org/trixie/openssh-server/sshd_config.5.en.html) · [sudoers](https://manpages.debian.org/trixie/sudo/sudoers.5.en.html) |
| 高，校验已声明的策略 | `kernel/scripts/resolve_kernel_source.sh:96–98` 的 LSM 列表包含 7 项。镜像中 AppArmor、Landlock 已编入，Yama、Lockdown、LoadPin、SafeSetID、BPF LSM 未编入。建议按实际需求对齐列表与编译断言，在真机核对 `/sys/kernel/security/lsm` 和 `aa-status`。BPF 系统调用、JIT 和容器网络功能已编入，BPF LSM 是另一项配置。[LSM 启用规则](https://docs.kernel.org/admin-guide/LSM/index.html) · [AppArmor](https://docs.kernel.org/admin-guide/LSM/apparmor.html) |
| 中，分批试编 | 已有 KASLR 编译支持、强栈保护、严格内核及模块 RWX、栈清零、seccomp 过滤和默认限制非特权 BPF。未启用 `FORTIFY_SOURCE`、`HARDENED_USERCOPY`、`SLAB_FREELIST_HARDENED`、`SLAB_FREELIST_RANDOM`。建议按组构建候选镜像，先查编译诊断，再测相机、触控、音频、基带、容器和内存压力。出现驱动告警或性能回退就暂停该组。[v7.4 加固选项](https://github.com/torvalds/linux/blob/v7.4/security/Kconfig.hardening) · [分配器选项](https://github.com/torvalds/linux/blob/v7.4/mm/Kconfig) |
| 中，模块来源 | `CONFIG_MODULE_SIG` 关闭。先建立受控签名和可信公钥流程，验证安装、救援、回滚与额外模块均可加载，再考虑强制签名。不要直接启用强制模式。[内核模块签名](https://docs.kernel.org/admin-guide/module-signing.html) |

审计时 [kernel.org](https://www.kernel.org/) 将 7.4 列为 mainline，核对 stable 镜像标签未见 `v7.4.y` 的后续点版本。当前脚本固定标签与 SHA，不会自动吸收后续修复。按[上游发布规则](https://www.kernel.org/category/releases.html)跟踪维护分支，更新时同步脚本及工作流默认值，重放补丁并执行回归。

## 三、按影响范围安排性能实验

### 1. 首先恢复跨构建缓存

[内核构建日志](https://github.com/David-lu-cy/k40s-mainline-linux/actions/runs/52156854520/job/161280546473) 显示 4,048 次可缓存调用仅命中 15 次（0.37%），ccache 统计已有 0.7 GB，但 Actions 明确报告目标目录不存在，未保存缓存。该次低命中率包含冷启动影响，尚无热构建提速数据。

`kernel/.github/workflows/build-munch-linux.yml:115–150` 缓存 `~/.ccache`。建议让编译步骤在首次调用 ccache 前显式设置 `export CCACHE_DIR="$HOME/.ccache"`，记录 `ccache -p` 和 `ccache -s`。同树、同工具链连续运行两次，对比缓存保存与恢复日志、命中率、编译耗时及产物内容。这一项无需改内核配置。[Ubuntu 24.04 ccache 手册](https://manpages.ubuntu.com/manpages/noble/man1/ccache.1.html)

### 2. 减少无效唤醒与基带查询

在内存中加载当前 Python 方法，用模拟时钟和设备事件对照候选逻辑。下表为调用次数，未将候选写入服务文件，未测手机功耗。

| 场景 | 原逻辑 | 候选逻辑 | 兼容要求 |
|---|---:|---:|---|
| 两个输入设备失效，模拟连续就绪，最多 100 轮 | 100 次误调用 `touch_wake` | 0 次，首轮关闭两个失效描述符后等待 | 有效设备继续监听，支持重插 |
| 正常输入 100 轮 | 100 次 | 100 次 | 45 秒自动熄屏、触摸唤醒与翻转正常 |
| 未注册，模拟 120 秒，每 0.2 秒进入一次事件循环 | 600 次 NAS 查询 | 60 次 | 保留短信、IMS 事件处理和注册恢复 |
| 未注册，每 2 秒进入一次 | 60 次 | 60 次 | 普通搜网节奏不变 |
| 已有 IPv6 承载，以上两种步长 | 各 10 次 | 各 10 次 | 保留 12 秒状态更新周期 |

- `kernel/overlay/usr/local/bin/munch-dashboard.py:141–151,209–238` 读取失败也刷新活跃时间。仅在读到有效事件时唤醒，临时错误跳过，永久失效或 EOF 时移除该描述符。模拟的 5 秒重扫会延迟重插检测，正式实现宜监听设备增删事件并保留定时兜底。[v7.4 evdev](https://github.com/torvalds/linux/blob/v7.4/drivers/input/evdev.c) · [select 就绪语义](https://man7.org/linux/man-pages/man2/select.2.html)
- `kernel/overlay/usr/local/sbin/munch-modem-daemon.py:1138–1155,1211–1229` 在 IPv6 重试到期且尚未注册时，每轮都可能重新查询 NAS。原型仅给未注册状态加 2 秒最小查询间隔。模拟从开机 600 秒起，假设查询瞬时完成。实际请求延迟和事件频率会影响结果，快速注册时可能新增等待，需实测。该服务默认未启用。

### 3. 两个内核候选，先做独立镜像

1. **CPU 掩码大小。** 当前 `CONFIG_NR_CPUS=512`，`CONFIG_CPUMASK_OFFSTACK=y`。仅在 munch 专用构建试验 `NR_CPUS=64`，保留 CPU 热插拔。ARM64 固定大小的 `cpumask_t` 位图从 64 字节降至 8 字节。动态分配、结构体对齐和栈使用也会变化，不能把每个位图的差值直接换算为整机节省。比较 Image、BTF 类型大小、栈使用和调度延迟，核对 8 核上线、IRQ 亲和性、Docker cpuset、休眠恢复与全部模块重编。若没有稳定收益，保留 512。[arm64 Kconfig](https://github.com/torvalds/linux/blob/v7.4/arch/arm64/Kconfig) · [cpumask_t 定义](https://github.com/torvalds/linux/blob/v7.4/include/linux/cpumask_types.h) · [位图操作](https://github.com/torvalds/linux/blob/v7.4/include/linux/cpumask.h)
2. **待机功耗。** `kernel/scripts/build_uefi_and_efi_super.sh:89–104` 已有 Power-Managed Domains Test。它同时去掉 earlycon 和三项 ignore_unused，适合初筛。仅在具备现场回退条件时比较同温、同网络与充电状态下的熄屏功耗、温度和 CPU idle 驻留，再逐项隔离变量。测试覆盖 UFS、NCM、OTG、触控唤醒、充电、Wi-Fi、5G、音频和显示，保留原默认启动项。[启动参数说明](https://docs.kernel.org/admin-guide/kernel-parameters.html)

### 4. 验收与防回退

- 保留 BORE、500 Hz、NO_HZ_IDLE、schedutil、MGLRU、ZRAM、BBR、FQ、CAKE、BTF、看门狗和现有热管理。镜像支持 Zstd/LZ4，系统服务目标为 4 GiB Zstd。THP 编译默认值为 always，标准 GRUB 和 tmpfiles 设为 madvise，现场以 sysfs 为准。
- 在 `olddefconfig` 后归档最终配置与 kernelrelease。259 条启用、模块、禁用指令中有两条未找到同名输出。`resolve_kernel_source.sh:148,180` 的 `NFS_V4_1` 和 `NFNETLINK` 应核对 [NFS_V4](https://github.com/torvalds/linux/blob/v7.4/fs/nfs/Kconfig) 和 [NETFILTER_NETLINK](https://github.com/torvalds/linux/blob/v7.4/net/netfilter/Kconfig)，镜像分别为 `m` 和 `y`。不能因此判断 NFSv4.1 或 Netlink 功能缺失。
- 对启动依赖断言 `=y`，对可加载功能按实际需要允许 `=m`，按补丁组检查 BORE。每次只改变一组变量，用同一根文件系统、固件和负载交替测量，至少三轮。记录空闲功耗、温度、内存压力、容器启动和交互延迟 P95。若收益落在波动范围内，或启动、网络、显示、远程桌面、短信与救援出现回退，保留原方案。
