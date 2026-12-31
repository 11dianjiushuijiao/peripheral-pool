# Peripheral Pool — 面向 FPGA 硅前原型的高可靠高性能外设资源池

本项目面向 **香山南湖-G (50 MHz, VU37P)** FPGA 硅前原型平台，实现了一套**高可靠、高性能的外设访问与资源池化底座**（支持原生 Linux NVMe 驱动免修改访问本机 PCIe NVMe、跨机 RDMA 远端 NVMe 与 TCP 文件后端）。

相比原版原型基线，本仓库完成了 **FPGA 硬件门控与时序收敛、XDMA 驱动级防死机隔离、本机通道微秒级优化，以及跨机 RDMA 三轮数据面重构**——在相同单队列条件（`Q=B=1`）下，将远端 NVMe 吞吐提升 **2.45×–3.12×**、平均延迟降低 **61%–70%**，达到原生板载直连性能的 **85%–116%**，并实现连续 9 小时+ 零宿主机死机、零 PCIe AER 错误与全量读写 Flush 比特级数据一致。

通过 **`remote-tcp`**，远端 `node2` 使用普通 1 GbE 即可接入文件后端，无需 RDMA 硬件或 `sudo`。除逐笔 Flush 外，20 项普通读写与并发测试的吞吐达到 B4 RDMA 的 **93.6%–107.9%**（详见[实机验收报告 133](docs/reports/133_remote-tcp_fpga_node2_20261229.md)）。

---

## 一、核心优化清单与源码映射

所有优化按**硬件 → 驱动 → Host A 代理 → Host B 远端服务端 → 运维脚本**分层落地，可直接按路径定位每一项改动：

### 1. FPGA 硬件门控、时序收敛与器件迁移
| 优化项 | 解决的问题 | 对应文件 | 关键位置 / 效果 |
|---|---|---|---|
| **vSwitch 三态硬件门控与排空观测** | 防止代理未就绪或异常退场时 FPGA 继续发射游离 DMA 包 | `fpga/farm/shell/nm37_vu37p/fpga/sources/hdl/recorder/virtual_pcie_switch_proxy.v` | `mode` (`0x1000548`: CLOSED/ACTIVE/EMPTY_BOOT)、`core_idle` (`0x1000550`)、版本签名 `0x53434d31` (`0x100054c`)；关闭未用的 ECAM shadow 写通路 |
| **整板时序收敛（Setup 违例清零）** | 原版工程存在负 Setup 余量导致上板不稳定 | `fpga/scripts-build/opt.tcl`<br>`fpga/scripts-build/post.sh` | 一轮 `AggressiveFanoutOpt` 将 WNS 从 `-0.378 ns`（457 违例点）收敛至 **`0.000 ns`**（0 违例），WHS `+0.006 ns`，DRC 0 错误 |
| **普通版 `xcvu37p` 器件迁移** | 修复原脚本目标器件为 `xcvu37p_CIV` 导致无法烧录普通版 VU37P 板卡 | `fpga/farm/fpga/scripts/board/nm37_vu37p.tcl`<br>`fpga/scripts-xcvu37p/migrate.tcl` | 器件修正为 `xcvu37p-fsvh2892-2L-e`（IDCODE `04b79093`），完整保留原布局布线与 0 违例签核结果（详见 `fpga/signoff-rpt/`） |

### 2. XDMA 内核驱动安全隔离（防宿主机死机）
| 优化项 | 解决的问题 | 对应文件 | 关键位置 / 效果 |
|---|---|---|---|
| **DMA 接收环生命周期与 `SR_HOLD` 隔离** | 宿主机用户态代理异常崩溃时，若内核立即释放 C2H DMA 内存，FPGA 游离写会踩坏宿主机内核内存引发 Panic | `xdma-driver/include/scope_session.h`<br>`xdma-driver/xdma/scope_session.inc`<br>`xdma-driver/xdma/cdev_sgdma.c`<br>`xdma-driver/xdma/libxdma.c` | `scope_prepare()` / `scope_close()` 托管会话态；异常关闭自动进入 `SR_HOLD` 锁定 DMA 环不还给 OS，须经确认 `core_idle=1` 后再安全释放 |

### 3. Host A 本机独占通道优化（`L01 + L02`）
| 优化项 | 解决的问题 | 对应文件 | 关键位置 / 效果 |
|---|---|---|---|
| **常驻 2 GiB BAR2 映射 + 精确 PRP 改写** | 避免高频重复映射，并把每次 256K 请求固定读写整页 `4096 B` PRP List 缩减至精确有效长度 | `qemu/hw/misc/scope_fpga_vswitch.c` | `scope_patch_prp_list()`：256K PRP 改写耗时 `468 µs → 52.5 µs`（**8.9×** 加速） |
| **C2H1 环顺序指针修复** | 修复完成环扫描指针错位造成的周期性 `>800 µs` 长尾尖刺 | `qemu/hw/misc/scope_fpga_vswitch.c` | ISR `>800 µs` 尾延迟占比 `18–19% → 0.0%` |
| **在途门控自适应轮询 + 关闭冗余调试 BAR0 读** | 空闲时高频空扫烧 CPU；每次中断路径白做 4 次未打印的阻塞式 PCIe 读 | `qemu/hw/misc/scope_fpga_vswitch.c` | 宿主机代理 CPU 占用直降 **57%–70%**，INTx 耗时 `33.0 → 14.2 µs` |

### 4. 跨机远端 RDMA 三轮数据面重构（`R1a + R1b-v2 + R1c + R2 + R3`）
| 轮次与优化项 | 解决的问题 | 对应文件 | 关键位置 / 效果 |
|---|---|---|---|
| **基础兼容与写路径修复** | 远端上报硬编码 NVMe 版本、关机未确认、iWARP `RDMA_READ` 写路径因缺少 MR 权限失败 | `qemu/hw/misc/scope_staged.inc`<br>`host-b-agent/src/scope_remote_agent.c` | `identify_namespace()` 上报真实 `nvme_vs=0x00010200`；支持 `CC.SHN=1` 优雅关机；`staging_mr` 补齐 `IBV_ACCESS_REMOTE_WRITE` |
| **第一轮（`R1a + R2`）：段合并 + 单 RTT 流水** | 128K 被拆成 32 段串行 RDMA 传输，且每次写后多等一轮 ACK 往返 | `qemu/hw/misc/scope_fpga_vswitch.c`<br>`qemu/hw/misc/scope_fpga_vswitch_rdma.c`<br>`host-b-agent/src/scope_remote_agent.c` | 32→1 连续段合并 + RC QP 保序 `RDMA_WRITE` 紧跟 `SEND` 单 RTT + 16 槽 RX/TX 环；256K 远端读 `6.56 → 12.02 MiB/s`（**+83%**） |
| **第二轮（`R1b-v2 + R3`）：64B AVX-512 写 BAR2 + 8 路并行** | 默认 `memcpy` 在 `UC` BAR2 上退化为 1 字节写（`6.2 MiB/s`）；单在途限制多队列并发 | `qemu/hw/misc/scope_fpga_vswitch.c`<br>`qemu/hw/misc/scope_fpga_vswitch_rdma.c`<br>`host-b-agent/src/scope_remote_agent.c` | `scope_uc_mmio_write_avx512()` 64B 宽写（`6.2 → 123 MiB/s`）；`8 × 512 KiB` 多在途槽位 + Host B `agent_worker_fn()` 8 线程并发 `O_DIRECT`；256K 读达 `19.22 MiB/s`，4K `q8b8` 达 **`529.8 IOPS`** |
| **第三轮（`R1c`）：4 核并行 AVX-512 读 BAR2** | 远端写路径单核从 `UC` BAR2 读出被非投递 PCIe 读串行阻塞（`21.8 MiB/s`，占总耗时 72%） | `qemu/hw/misc/scope_fpga_vswitch.c` | `scope_remote_parallel_read_write_payload()`：payload `>= 16 KiB` 时 4 核常驻并行 64B 读 BAR2（`5.73 ms → 1.21 ms`，**4.74×**），远端 256K 写 `10.40 → 17.36 MiB/s`（**+67%**，原论文的 **3.12×**） |

### 5. 安全实机交接、恢复与自动化测试
- `scripts/sw/load_safe.sh`、`scripts/sw/handoff_p5.sh`：严格按硬件状态机顺序完成驱动加载、本机/远端盘交接与释放。
- `scripts/sw/recover_hold.py`、`scripts/sw/recover_remote_hold.py`：异常退场触发 `SR_HOLD` 后的受控硬件排空与恢复工具。
- `scripts/sw/run_batch_aer.py`、`scripts/sw/run_remote_aer.py`：带 PCIe AER 前后核查的自动化实机压测与落盘校验框架。
- `tests/`：离线单元测试与 SystemVerilog 门控仿真测试台（`tb_p5min.sv`）。

---

## 二、核心实测性能对比（`Q=B=1`）

测试环境：香山南湖-G (50 MHz, VU37P)，`fio io_uring, direct=1, Q=1, B=1`（远端跨机千兆 iWARP RDMA）。

### 远端（优化前 → 优化后）
| 模式 | 4 KiB | 16 KiB | 64 KiB | 256 KiB | 最高提升 | 相对板载直连 |
|---|---:|---:|---:|---:|---:|---:|
| 顺序读 (MiB/s) | 0.53 → 0.63 | 1.71 → 2.31 | 4.20 → 7.53 | 7.38 → 18.07 | **2.45×** | 90%–92% |
| 顺序写 (MiB/s) | 0.41 → 0.63 | 1.24 → 2.27 | 3.24 → 7.44 | 5.56 → 17.36 | **3.12×** | 85%–111% |
| 随机读 (IOPS) | 136 → 158 | 108 → 141 | 70 → 111 | 25 → 76 | **3.02×** | 81%–95% |
| 随机写 (IOPS) | 106 → 155 | 81 → 145 | 53 → 125 | 22 → 68 | **3.05×** | 85%–116% |

### 本机（优化前 → 优化后）
| 模式 | 4 KiB | 16 KiB | 64 KiB | 256 KiB | 最高提升 | 相对板载直连 |
|---|---:|---:|---:|---:|---:|---:|
| 顺序读 (MiB/s) | 0.70 → 0.69 | 2.47 → 2.46 | 8.37 → 8.95 | 19.50 → 20.26 | **1.07×** | 98%–107% |
| 顺序写 (MiB/s) | 0.55 → 0.86 | 1.89 → 2.84 | 6.75 → 9.37 | 18.79 → 22.96 | **1.56×** | 113%–139% |
| 随机读 (IOPS) | 176 → 172 | 135 → 160 | 114 → 133 | 73 → 80 | **1.18×** | 97%–102% |
| 随机写 (IOPS) | 141 → 207 | 108 → 181 | 101 → 150 | 64 → 89 | **1.68×** | 113%–145% |

---

## 三、快速上手（拉取即可编译与使用）

### 1. 克隆仓库并安装依赖（Ubuntu 22.04）
```bash
git clone https://github.com/11dianjiushuijiao/peripheral-pool.git
cd peripheral-pool

# Host A（插 FPGA 板卡的宿主机）依赖
sudo apt update && sudo apt install -y \
    build-essential linux-headers-$(uname -r) \
    ninja-build pkg-config python3 python3-venv \
    libglib2.0-dev libpixman-1-dev libfdt-dev \
    librdmacm-dev libibverbs-dev libjson-c-dev

# Host B（RDMA 模式）最小依赖
sudo apt install -y build-essential pkg-config librdmacm-dev libibverbs-dev
```

### 2. 获取预编译 FPGA 比特流（免去数小时综合布线）
预编译的普通版 `xcvu37p` 签核比特流（`WNS = 0.000 ns`，`82 MB`）托管在仓库的 **GitHub Releases (`v1.0-exclusive-nvme`)** 中，可一键下载并核验：

```bash
mkdir -p bitstreams
curl -fL -o bitstreams/system.bit \
    https://github.com/11dianjiushuijiao/peripheral-pool/releases/download/v1.0-exclusive-nvme/system.bit

# 校验完整性（应输出 OK）
echo "5feb3f1befddf6fa7bd6b5cd0c141f25e5337fdb2a579bba79e09273afdecb0c  bitstreams/system.bit" | sha256sum -c -
```

> 如需从 RTL 源码自行重编，完整硬件工程与 Vivado 2020.2 脚本位于 `fpga/` 目录（目标器件已修正为 `xcvu37p-fsvh2892-2L-e`）。

### 3. 一键编译全部软件组件
```bash
# Host A：编译 XDMA 驱动 + Host A QEMU 代理（+ 可选 Agent）
./build_all.sh all
# 产物位于 build/：
#   build/xdma.ko          (安全隔离版 XDMA 驱动)
#   build/qemu-p5          (生产版 Host A 代理)
#   build/semantic         (远端 RDMA Agent)

# 如需微秒级性能打点版本：
./build_all.sh qemu-trace   # -> build/qemu-p5-trace

# Host B（单独编译 RDMA Agent，无 json-c 时自动回退到 stub）：
make -C host-b-agent
# 产物位于 host-b-agent/bin/{semantic,semantic-trace,shadow,shadow-trace}

# Host B（TCP 模式，仅需 Linux C11 工具链和 pthread）
./build_all.sh semantic-tcp  # -> build/semantic-tcp
```

### 4. 上板运行基本流程
1. **烧录比特流并恢复 PCIe 链路**：使用 Vivado Hardware Manager 烧录 `bitstreams/system.bit`，参照 `scripts/acceptance/link_up.sh` 恢复 FPGA PCIe 链路并核查版本寄存器 `0x100054c == 0x53434d31`。
2. **安全加载 XDMA 驱动**：使用 `scripts/sw/load_safe.sh` 仅将 `build/xdma.ko` 绑定到目标 FPGA 设备，切勿强行热卸载或跳过 `core_idle=1` 检查。
3. **启动通道**：
   - **本机模式**：使用 `scripts/sw/handoff_p5.sh` 安全交接本机测试 NVMe 到 `vfio-pci`，由 `build/qemu-p5` 启动本机代理；
   - **远端 RDMA 模式**：在 Host B 启动 `./host-b-agent/bin/semantic` 监听 RDMA 端口并指向目标 NVMe 设备（无需解绑 Host B 驱动），在 Host A 使用 `"transport": "remote-rdma"` + `"rdma-memory-mode": "host-staging"` 配置启动 `build/qemu-p5`；
   - **远端 TCP 模式**：按 [remote-tcp 部署说明](docs/remote-tcp.md) 在 Host B 启动 `build/semantic-tcp`，在 Host A 配置 `"transport": "remote-tcp"`。
4. **安全退场与异常恢复**：正常关机后待 FPGA 回到 `mode=0` 且 `core_idle=1` 再退出代理；若进程异常中断触发驱动 `SR_HOLD`，按 `scripts/sw/recover_hold.py` / `scripts/sw/recover_remote_hold.py` 执行受控恢复。

---

## 四、目录结构
```text
peripheral-pool/
├── build_all.sh          # 一键编译脚本（driver / agent / semantic-tcp / qemu / qemu-trace / all）
├── xdma-driver/          # 安全隔离版 XDMA 内核驱动源码（含 scope_session.inc）
├── qemu/                 # 完整 QEMU 源码树（已合入本机与远端三轮代理优化）
├── host-b-agent/         # 远端 RDMA / TCP 存储服务端（8 路并行 + iWARP 修复 + 自适应 Makefile）
├── fpga/                 # 完整 FPGA RTL（含 vSwitch 门控）、香山 XSTop.v、Vivado 脚本与签核报告
├── scripts/              # 实机安全加载、交接、恢复、压测与画图脚本
├── tests/                # 离线单元测试与 SystemVerilog 门控测试台
├── docs/                 # 实验记录、签核报告、高清性能图表与汇报 PPT
└── SOURCE_MANIFEST.json  # 关键源码与大体积二进制产物 SHA-256 校验清单
```

