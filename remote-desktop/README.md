# K40S 无头 Wayland 中文工作站

Debian 13 上的 `munch-desktop.service` 以 `linux` 用户运行。labwc 使用 wlroots 的 headless 后端和 pixman 渲染器创建虚拟屏幕，wayvnc 默认使用 TCP 5900。桌面有独立的 `/run/munch-desktop`（0700）和 Wayland socket，可与手机屏幕上的仪表盘共存，无需切换虚拟终端。

## 部署

**完整安装或升级**　在目标 Debian 13 系统的本子项目目录运行 `sudo sh scripts/setup_remote_desktop.sh`。脚本使用 `linux:linux` 和 `/home/linux`，检查 `nft -c -f /etc/nftables.conf`，安装 overlay 并启用、重启服务。升级会中断现有会话，请先保存工作。首次创建 `/etc/default/munch-desktop` 时仅监听 `127.0.0.1`，已有文件保持不变。脚本不修改或加载防火墙规则。

- 除 labwc、wayvnc 和 Waybar 外，脚本安装 Chromium、PCManFM、Mousepad、Foot、Fuzzel、btop、htop、剪贴板工具、swaybg、Adwaita 图标、Font Awesome 和 Noto CJK 字体。
- 软件源提供时一并安装 `chromium-l10n`、`chromium-sandbox`、`papirus-icon-theme`、`gnome-themes-extra`、Thunar 和 Geany。默认快捷方式使用 PCManFM 和 Mousepad。
- 脚本在 `/etc/locale.gen` 中启用 `zh_CN.UTF-8` 和 `en_US.UTF-8`，保留其他语言，再执行 `locale-gen`。默认中文仅作用于远程会话。

**镜像构建**　在仓库根目录运行 `python remote-desktop/scripts/inject_remote_desktop.py --inject-overlay kernel/overlay`，然后使用内核项目的 `remote-desktop` 或 `dashboard-a` 模式构建。注入器只复制清单内的 16 个文件，统一为 LF，保留已有密码、密钥、证书和防火墙。Linux 下可执行文件为 0755，配置为 0644。Windows 文件系统不记录完整 Unix 权限，构建时应在 Linux 下执行注入，确保 `/usr/local/bin/munch-browser` 可执行。注入只同步文件，基础镜像若缺工作站软件或语言环境，可在目标系统运行上述安装脚本补齐。

## 连接和安全边界

用支持 wayvnc 加密认证的客户端连接。独立安装默认可经可信隧道转发后访问本机 5900。使用 K40S 镜像且没有地址覆盖时，启动器默认绑定 `::`（双栈可用时）或 `0.0.0.0`。镜像的 nftables 输入策略默认丢弃，允许 USB 管理链路及 Tailscale、WireGuard 的 5900 入站。开放直连前须检查实际生效的 IPv4 和 IPv6 规则与可信接口，配置文件语法检查无法证明网络已受保护。不要向公网、蜂窝网络或不可信 Wi-Fi 开放 VNC。

可在 `/etc/default/munch-desktop` 中设置下列变量，修改后重启服务。

| 变量 | 用途 |
| --- | --- |
| `MUNCH_DESKTOP_ADDRESS`、`MUNCH_DESKTOP_PORT` | 监听地址和端口。建议保留回环地址或仅绑定可信管理地址 |
| `MUNCH_DESKTOP_USER` | VNC 登录名，默认 `linux` |
| `MUNCH_DESKTOP_AUTH` | 默认 `1`。设为 `0` 时强制限制在回环地址，本机其他进程也可访问无密码桌面 |
| `MUNCH_DESKTOP_MODE` | 未保存模式时使用，默认 `1920x1080@60Hz` |
| `MUNCH_DESKTOP_LANG` | 覆盖会话语言，例如 `en_US.UTF-8`。未指定时优先使用已生成的 `zh_CN.UTF-8` |

首次启动按需生成 RSA 和 TLS 私钥、自签名证书及 16 位十六进制密码。已有 `/etc/munch-desktop/vnc-password` 和私钥保留，权限为 root:linux 0640。仅缺少 TLS 证书时复用原私钥签发。证书存在但私钥缺失，或凭据文件为空、为符号链接时，初始化会停止，请检查并恢复对应文件。首次连接请通过可信渠道核验证书。运行时的 `wayvnc.conf` 含明文凭据，请勿上传。可以读取凭据的组成员以及能访问桌面的用户都应视为受信任用户。

## 管理

```sh
munch-desktop-ctl status
munch-desktop-ctl status --json
sudo munch-desktop-ctl password show
sudo munch-desktop-ctl password rotate
# 或 sudo munch-desktop-ctl password set '<新密码>'
sudo munch-desktop-ctl restart
munch-desktop-ctl mode
munch-desktop-ctl mode 1600x900@60Hz
```

- `status` 读取 systemd、服务控制组、运行时配置和 TCP 监听表，输出 labwc、wayvnc、waybar 状态、端口、认证、密码及密钥文件就绪情况。就绪表示文件可读且非空。监听检测按端口判断。仅 `password` 或 `password show` 显示密码。
- `apps` 按当前 PATH 探测快捷方式所需命令。`browser`、`files`、`editor`、`monitor` 分别返回 Chromium、PCManFM、Mousepad、btop 的命令名，缺失时 JSON 返回 `null`，文本显示 `-`。监控还要求 Foot 可用。探测不启动应用。
- `rotate` 随机生成新密码，`set` 要求至少 8 个字符且无换行或 NUL。命令行参数可能留在历史记录或进程列表中，建议优先轮换。更新密码后重启服务使新凭据生效，再用 `show` 查看。
- 用会话用户执行 `mode`，支持 `1280x720`、`1920x1080@60Hz` 等格式。选择写入 systemd 管理的 `/var/lib/munch-desktop/mode`，并在独立运行目录中用 `wlr-randr` 热切换 HEADLESS 或 NOOP 输出。找不到输出或切换失败时命令返回错误，保留所选模式供下次启动尝试。无参数时优先显示实际模式，无法探测时回退到配置值。可通过 `status --json` 比较 `mode` 与 `configured_mode`。
- 排障时可运行 `journalctl -u munch-desktop.service -b`。避免公开密码和运行时配置。

## 快捷键、菜单和顶栏

| 操作 | 快捷键 |
| --- | --- |
| 切换窗口 | Alt+Tab |
| 打开 Foot 终端 | Super+Enter |
| 打开 Fuzzel 启动器 | Super+D 或 Alt+F2 |
| 浏览文件 | Super+E |
| 打开 Chromium | Super+B |
| 查看 btop | Super+M |

顶栏左侧可一键启动应用、终端、浏览器、文件管理器、编辑器、系统监控和 K40S 控制台。右键桌面也能启动这些应用，或热切换 1920×1080、1600×900、1280×720、2400×1080 四档 60 Hz 模式。

`munch-browser [URL]` 优先选择 `chromium`，其次选择 `chromium-browser`，最后回退到 `xdg-open`。Chromium 使用中文界面和原生 Wayland，在 pixman 会话或缺少渲染节点时使用软渲染。省略网址时打开 `http://127.0.0.1:8090`。该地址需要本机控制台服务，安装脚本不部署控制台。右键菜单另保留系统默认浏览器入口。`munch-browser --print-cmd [URL]` 只打印启动命令。

Waybar 以圆角、半透明暗色渐变和高光模拟 macOS 风格毛玻璃，pixman 下无需实时背景模糊。默认加载 `/etc/munch-desktop/waybar/config.jsonc` 和 `style.css`。检测到 `~/.config/waybar/config.jsonc` 或 `config` 时使用用户配置。点击主机名可启动 Fuzzel，点击 CPU 或内存分别打开 btop 或 htop，点击网络地址可打开控制台。

- CPU 使用率、内存和时钟由 Waybar 提供。温度取 CPU、SoC、TSENS 或 cluster 热区最高读数。5G 与 USB 地址来自 `ip -j -4 addr show`，5G 标签表示蜂窝接口，不判断实际无线制式。
- 电量优先读取 `/sys/class/power_supply/bq27z561-0/capacity`，其次使用通用电池节点或守护程序上报值。60% 旁路状态读取 `/run/munch-power/charge_guard.json`，支持布尔字段 `bypass_active`、`bypass` 或值为 `bypass`、`bypass_active` 的 `state`、`mode`。缺失或损坏时显示充放电状态、未知或占位符。顶栏只读，电量达到 60% 不代表已启用旁路。

## 个性化与升级

labwc 使用 `Munch-Dark` 窗口主题，autostart 用 swaybg 设置深蓝灰背景。`-S` 与 autostart 协同启动，`--session` 使用文件锁避免重复运行。

启动器同步 `/etc/munch-desktop/labwc/` 中的菜单、快捷键与 autostart 到 `~/.config/labwc/`，并将 `/etc/munch-desktop/skel/` 下的 Fontconfig、GTK 3/4、Foot 和 Fuzzel 预设同步至 `~/.config/` 对应子目录。各目录下的 `.munch-defaults/` 保存上次默认值。旧版 labwc 原始文件即使没有快照也能按 SHA256 升级。用户修改和符号链接予以保留。要恢复某项默认值，请先移走对应的用户文件再重启服务。

## 本地验证

在仓库根目录运行以下命令。使用 Python 3 标准库，Shell 行为测试另需 POSIX sh 或 Git for Windows。自测与单测无需设备，注入命令会更新工作树内的镜像 overlay。

```sh
python remote-desktop/scripts/inject_remote_desktop.py --self-test
python remote-desktop/overlay/usr/local/bin/munch-desktop-ctl --self-test
python remote-desktop/overlay/usr/local/bin/munch-browser --self-test
python remote-desktop/scripts/inject_remote_desktop.py --inject-overlay kernel/overlay
python -m unittest discover -s remote-desktop/tests -v
python -m unittest discover -s tests -v
```
