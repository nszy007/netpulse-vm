# NetPulse VM — 无 Root 手机上的最小 Linux 诊断虚拟机

给无 Root 的 Android 手机提供一个**精简、高版本内核**的 Linux 环境：QEMU TCG（无需 KVM）运行
arm64 Linux，rootfs 内置常用网络运维命令，通过 SSH 接受宿主机 App 下发的命令；物理 USB 网卡
可以通过 QMP `add-fd` + `usb-host` 直通进虚拟机（见下文），让原本需要 `su` 的操作在 guest 内以
uid=0 直接执行。

本仓库由 GitHub Actions **在线编译**：`kernel/build-kernel.sh` 从 kernel.org 拉取 Linux 7.3.x
源码，交叉编译精简 arm64 内核（USB 网卡驱动全部内建），`build.py` 组装 Alpine aarch64 工具链
initramfs，随后在 QEMU 中跑自检（`SELFTEST RESULT PASS`），最后发布 Release 资产。

## 产物（Release 资产）

每次 `workflow_dispatch` 或推送 tag 会发布 `vm-<kernelrelease>` Release，包含：

| 文件 | 说明 |
| --- | --- |
| `Image` | 精简 arm64 内核（~7.3.11，virtio + USB 网卡驱动内建） |
| `rootfs.cpio.gz` | initramfs：busybox + 网络运维工具链 + 内核模块（如有） |
| `qemu-system-aarch64` | Android arm64 可用的 QEMU 二进制（依赖仅 libslirp.so + 系统库；App 侧重命名为 jniLibs 的 `libqemu.so`） |
| `libslirp.so` | QEMU user-mode 网络（`-netdev user,hostfwd=...`）依赖库 |
| `vm-info.json` | 构建清单（内核版本、包列表、模块、大小） |
| `SHA256SUMS` | 校验和 |
| `netpulse-vm-<ver>.tar.gz` | 以上文件 + `run-qemu.sh` 的打包 |
| `run-qemu.sh` | 启动脚本（Linux / Termux） |

下载地址（示例）：

```
https://github.com/nszy007/netpulse-vm/releases/latest/download/Image
https://github.com/nszy007/netpulse-vm/releases/latest/download/rootfs.cpio.gz
```

> 仓库已公开，Release 资产可直接匿名下载，无需 Token（App 可直接按上述 URL 下载）。

## 快速开始

### 本地构建（无需编译内核）

```bash
python3 build.py            # 默认使用 Alpine linux-lts 7.3.11 预编译内核 + 模块
# 产物: out/Image, out/rootfs.cpio.gz, out/test_key, out/vm-info.json
```

### 本地构建（使用 CI 编译的精简内核）

```bash
bash kernel/build-kernel.sh 7.3.11
python3 build.py --kernel-image build/kernel/Image --kver "$(cat build/kernel/kernelrelease)"
```

### 运行

```bash
./run-qemu.sh                 # SSH: 127.0.0.1:2222 -> guest :22
./run-qemu.sh --selftest      # 启动自检并自动关机
./run-qemu.sh --share ./data  # 9p 导出目录到 guest /mnt/host
# 登录
ssh -p 2222 root@127.0.0.1    # 密码 netpulse（本地构建还可用 out/test_key）
```

Windows 下：`.\run-qemu.ps1`（自动查找 `C:\msys64\ucrt64\bin\qemu-system-aarch64.exe`）。

## Guest 规格

- 内核：Linux 7.3.11 arm64（`-M virt -cpu max,sve=off`，2 vCPU / 512MB 起，可调）
- 网卡：`eth0` = virtio-net（QEMU user-net，`10.0.2.15/24`，网关 `10.0.2.2`，DNS `10.0.2.3`）
- SSH：Dropbear，`root` / `netpulse`（本地构建的 `out/test_key` 也已写入 `authorized_keys`）
- 内核驱动：`virtio_pci/net/blk/console/rng`、`9pnet_virtio`、`xhci-pci`、`usbnet` 及
  `r8152`、`ax88179_178a`、`asix`、`cdc_ether`、`cdc_ncm`、`cdc_eem`、`lan78xx`、`smsc95xx`、
  `rndis_host`、`mcs7830`、`plusb`、`dm9601`、`sr9700`、`smsc75xx`、`usbip-*`
- 命令：`ip` `ss` `tc` `bridge` `nstat` `tcpdump` `ethtool` `arp-scan` `lldpcli` `ping` `arping`
  `tracepath` `traceroute` `mtr` `nmap` `dig` `host` `nslookup` `curl` `openssl` `iperf3` `nc`
  `socat` `udhcpc` `dhcpcd` `dnsmasq` `dropbear` `modprobe` `insmod` `lsmod` 等（busybox applets 齐全）

## 与 Android App 集成

> 已在 `nszy007/nettools` 中落地：`GuestVmManager` / `QmpClient` / `GuestSshClient` / `UsbGuestPassthrough` / `GuestVmService`，
> `RootToolchain` 双后端（本地 su / guest SSH），`app/build.gradle.kts` 的 `fetchGuestVmAssets` 任务自动下载本仓库 Release 资产。

1. App 内置（或首次解压）`qemu-system-aarch64` 二进制（放 `jniLibs` 以绕过 Android 10+ W^X），
   以及 Release 里的 `Image` + `rootfs.cpio.gz`（约 40–60MB，按需下载/内置）。
2. 启动参数与 `run-qemu.sh` 一致，关键点：
   - `-netdev user,id=net0,hostfwd=tcp:127.0.0.1:<port>-:22`
   - `-device qemu-xhci,id=usbhc0,p2=8,p3=8`
   - `-qmp unix:<app私有目录>/qmp.sock,server=on,wait=off`
3. 命令执行：App 通过 SSH 连 `127.0.0.1:<port>`（`root`/`netpulse`），把原本的 `su -c "..."` 换成
   guest 内命令；`ip link`、`ip addr add`、`tcpdump -i eth1`、`ethtool`、`ping -I eth1` 等都在
   guest 内天然以 root 执行。
4. USB 网卡直通（QMP，参考 strykerapp 的做法）：
   - 宿主 `UsbManager.openDevice(device)` → `claimInterface(iface, force=true)`（会 detach Android
     内核驱动，期间手机有线网络暂停）→ `ParcelFileDescriptor.fromFd(conn.fd)`
   - 通过 QMP LocalSocket 发送 `add-fd`（SCM_RIGHTS 携带 fd），拿到 `fdset-id`
   - `device_add {"driver":"usb-host","id":"np_usb_<id>","bus":"usbhc0.0","hostdevice":"/dev/fdset/<fdset-id>"}`
   - guest 内即出现新的 `eth1`（或 `eth0` 以外接口），用 `ip -o link` / `ip -j addr` 查询
   - 拔出/停止时 `device_del` + `remove-fd` + 关闭 fd，Android 侧重新绑定系统驱动
5. 仪表盘状态采集改为从 guest 查询（`ip -j addr`、`cat /sys/class/net/<if>/speed` 等），
   因为直通期间 Android 的 `ConnectivityManager` 以太网回调会消失。

## 仓库结构

```
build.py                       # 跨平台构建脚本（Alpine 包解析 + initramfs 组装 + 内核解包）
rootfs/init                    # guest /init（挂载、驱动、网络、dropbear、串口 shell）
rootfs/etc/*                   # passwd/group/shadow/profile/udhcpc 钩子
rootfs/usr/local/bin/selftest.sh
kernel/netpulse.fragment.config# 精简内核配置片段（叠加在 arm64 defconfig 上）
kernel/build-kernel.sh         # kernel.org 源码交叉编译脚本
.github/workflows/build.yml    # CI：编译内核 → 组装 rootfs → QEMU 自检 → 发布 Release
run-qemu.sh / run-qemu.ps1     # 启动脚本
```

## 许可与注意

- QEMU 为 GPLv2，若随 App 分发二进制需履行 GPL 义务；Alpine 软件包各自遵循其许可。
- 当前 Release 中的 `qemu-system-aarch64` / `libslirp.so` 取自 `zalexdev/strykerapp` 的 rootless 资产（QEMU 11.1.4，GPLv2；项目 GPLv3），
  仅作开发阶段镜像；后续可改为在本仓库 CI 中从 QEMU 源码交叉编译 Android arm64 版本。
- 架构参考了 `zalexdev/strykerapp`（GPLv3）的 rootless QEMU + QMP USB 直通思路，未复用其 Java 代码。
