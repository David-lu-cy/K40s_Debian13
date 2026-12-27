# K40s_Debian13

> 将 **Redmi K40S / POCO F4（`munch`，骁龙 870）** 改造为独占整机的 **主线 Linux 7.4（Debian 13 `trixie` arm64）** 便携服务器与 **20:9 横屏 AMOLED 动态时钟 / 触控监控副屏** 的聚合总项目。

---

## 一、子项目架构

本总仓库聚合以下三个解耦的子项目（`kernel/` 与 `dashboard/` 为 `Git Submodule`，`docker/` 为内置定制优化子项目）：

| 子目录 | 仓库归属 | 职责说明 |
| :--- | :--- | :--- |
| [`kernel/`](./kernel) | [`David-lu-cy/k40s-mainline-linux`](https://github.com/David-lu-cy/k40s-mainline-linux) | 主线 Linux 7.4 内核补丁组（面板、触控、充电、SDX55M 5G SA + IMS 短信、音频、BORE、完整 Docker/Netfilter 模块）、12 GB EDK2 UEFI 启动链、USB NCM/OTG 双设备树、无头 Wayland 远程桌面（`labwc` + `wayvnc`）与 Debian 13 `userdata` 根文件系统镜像构建管线 |
| [`dashboard/`](./dashboard) | [`David-lu-cy/k40s-dashboard`](https://github.com/David-lu-cy/k40s-dashboard) | 专为 K40S `20:9` 横屏定制的 AMOLED 动态月轨时钟与系统监控前端（含 2.76mm 居中挖孔避让走廊、像素微移防烧屏，以及宿主机侧「默认程序化星空 / 自定义私有壁纸」构建器） |
| [`docker/`](./docker) | 本总仓库内置子项目 | 专为 K40S 定制的官方 Docker CE（Engine + Buildx + Compose v2）套件：含 UFS 3.1 压缩环形日志防写放大、八核 `pigz` 解压加速、5G `MTU 1400` 避让与 `-p` 端口防公网裸奔策略，以及零提权事件驱动 `:8090` 容器快照导出器 |

---

## 二、快速克隆与子模块同步

```bash
# 一键克隆总仓库及全部子项目
git clone --recurse-submodules https://github.com/David-lu-cy/K40s_Debian13.git
cd K40s_Debian13

# 若已克隆总仓库但子目录为空，初始化并拉取子模块：
git submodule update --init --recursive

# 拉取各子项目远端最新提交：
git submodule update --remote --merge
```

---

## 三、在宿主机选择「默认主题」或「自定义私有壁纸」注入 Debian 13

为保证公开仓库无第三方版权图片依赖，并**避免在 K40S Debian 13 主机上运行图片转码或占用后端进程常驻内存**，壁纸选择与打包统一在**宿主机写入 Debian 13 Rootfs（`kernel/overlay`）前**执行：

### 1. 默认选项：零图片内存占用的程序化 OLED 月夜星轨主题
```bash
python3 dashboard/scripts/build_dashboard.py \
  --mode default \
  --inject-overlay kernel/overlay
```

### 2. 自定义选项 A：注入宿主机本地图片或 Steam Wallpaper Engine `scene.pkg`
```bash
# 注入本地图片（宿主机自动降采样压缩至 K40S 视网膜横屏最佳分辨率）
python3 dashboard/scripts/build_dashboard.py \
  --wallpaper ./my_wallpaper.jpg \
  --inject-overlay kernel/overlay

# 或直接解包本地 Wallpaper Engine 创意工坊目录 / scene.pkg
python3 dashboard/scripts/build_dashboard.py \
  --we-pkg ./dashboard/materials/wallpaper_engine_2868848122 \
  --inject-overlay kernel/overlay
```

### 3. 自定义选项 B：从私有地址拉取壁纸构建（适合 CI Secrets / 私有存储）
```bash
export WALLPAPER_PRIVATE_URL="https://private.example.com/k40s/wallpaper.jpg"
export WALLPAPER_AUTH_TOKEN="your_private_token"

python3 dashboard/scripts/build_dashboard.py \
  --inject-overlay kernel/overlay
```

> 注入完成后，还可按需注入 Docker CE 优化配置，随后继续按 [`kernel/README.md`](./kernel/README.md) 执行本地或云端镜像构建与 Fastboot 刷入流程即可。

---

## 四、注入 K40S Docker CE 定制优化套件（可选定制源 / 已刷机在线安装）

```bash
# 1. 构建期注入标准官方源配置（默认校验官方 GPG 指纹 9DC8...CD88）
python3 docker/scripts/inject_docker.py --inject-overlay kernel/overlay

# 2.（可选）国内构建环境指定清华 TUNA APT 源并预设私有镜像加速地址
python3 docker/scripts/inject_docker.py \
  --inject-overlay kernel/overlay \
  --apt-mirror tuna \
  --registry-mirror https://your-private-mirror.example.com
```

---

## 五、文档导航

- **内核编译、本机签名固件打包、刷机与救砖指南** ➔ 详见 [`kernel/README.md`](./kernel/README.md)
- **动态时钟与 OLED 仪表盘预览、挖孔避让及数据接口契约** ➔ 详见 [`dashboard/README.md`](./dashboard/README.md)
- **Docker CE 预装、K40S 闪存/5G/防裸奔调优及已刷机在线安装** ➔ 详见 [`docker/README.md`](./docker/README.md)
