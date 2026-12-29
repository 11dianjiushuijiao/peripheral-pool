# SCOPE P5 独占 NVMe 基线与性能优化完整源码存档（2026-12-29）

本仓库为 **香山南湖-G (50 MHz, VU37P) + SCOPE 独占 NVMe（本机 B3 + 跨机 RDMA 远端 B4）** 的**完整可编译、可复现源码仓库**。
所有核心软件组件（XDMA 内核驱动、Host A QEMU 代理、Host B 远端 RDMA Agent）均已合入最新冻结版代码，并已完成**从零干净构建验证**；拉取后可直接编译使用。

---

## 一、目录结构总览

| 目录 / 文件 | 内容说明 | 构建验证状态 |
|---|---|---|
| `build_all.sh` | 一键编译脚本（支持 `driver` / `agent` / `qemu` / `qemu-trace` / `all`） | 已验证 |
| `xdma-driver/` | 最新冻结版 `driver-map` XDMA 内核驱动源码（含 `scope_session.inc` 防死机 `SR_HOLD` 隔离） | ✅ 干净编出 `xdma.ko`（`srcversion = 6C44FB8D2A7840D82EA0143`） |
| `qemu/` | 完整 QEMU 10.2.50 源码树，已直接合入最新 P5 Host A 代理优化（本机 `L01+L02` + 远端 `R1a+R1b-v2+R1c+R2+R3` + `p5trace`） | ✅ 干净从零 `--enable-rdma` 编出 `qemu-system-x86_64`（1811/1811） |
| `host-b-agent/` | 从 `master15` 同步的最新冻结版远端 RDMA Agent（`R2+R3` 8 路并行 + iWARP `IBV_ACCESS_REMOTE_WRITE` 写修复），附自适应 `Makefile` | ✅ 零警告编出 `semantic` / `semantic-trace` / `shadow` / `shadow-trace` |
| `fpga/` | 完整 FPGA 硬件源码（`farm/hw_plat`、`farm/shell` 含修改后的 `virtual_pcie_switch_proxy.v` & `floorplan.xdc`、`farm/target/nanhu-g` 含香山 `XSTop.v`、`farm/fpga/scripts` 已修正为普通版 `xcvu37p-fsvh2892-2L-e`）、Vivado 时序收敛/迁移脚本与签核报告 | ✅ `WNS = 0.000 ns`，`WHS = +0.006 ns`，`DRC = 0` |
| `scripts/` | 实机启动、安全交接、异常恢复、批量压测与论文画图脚本（`sw/`、`acceptance/`、`figures/`） | 已冻结 |
| `tests/` | 离线单元测试与硬件 SystemVerilog 测试台（`tb_p5min.sv`） | 已冻结 |
| `docs/` | 完整实验记录与签核文档（`112`、`124–131`）、高清论文图表与单页汇报 PPT | 已冻结 |
| `SOURCE_MANIFEST.json` | 原始来源路径及核心文件/比特流 SHA-256 校验清单 | 已生成 |

---

## 二、拉取后快速编译

### 前置依赖（Ubuntu 22.04）
- 驱动编译：`linux-headers-$(uname -r)`、`build-essential`
- Host A（QEMU 代理）与 Host B（远端 Agent）：`librdmacm-dev`、`libibverbs-dev`、`libjson-c-dev`（Host B 无 `json-c` 时会自动回退到 `scope_pool_stub.c`）、`ninja-build`、`pkg-config`、`python3`、`libglib2.0-dev`、`libpixman-1-dev`

### 一键编译命令

```bash
# 1. Host A（插 FPGA 板卡的宿主机）编译 XDMA 驱动 + QEMU 代理（+ 本机也可编 Agent）
./build_all.sh all

# 也可按模块单独编译：
./build_all.sh driver      # -> build/xdma.ko
./build_all.sh agent       # -> build/{semantic,semantic-trace,shadow,shadow-trace}
./build_all.sh qemu        # -> build/qemu-p5
./build_all.sh qemu-trace  # -> build/qemu-p5-trace（带微秒级 p5trace 打点）
```

```bash
# 2. Host B（任意提供远端 NVMe 盘的 Linux 服务器，不限于 15 机器）
cd host-b-agent
make
# 产物：host-b-agent/bin/semantic（及 semantic-trace / shadow / shadow-trace）
```

> **注意**：实机宿主机加载 `xdma.ko` 请严格遵循 `scripts/sw/load_safe.sh` 与 `scripts/sw/handoff_p5.sh` 的安全交接顺序，切勿在未确认 `core_idle=1` 与 `mode=0` 时强行卸载或重绑物理盘。

---

## 三、核心性能优化结果（`fio io_uring, direct=1, Q=1, B=1`）

| 通道与模式 | 4 KiB | 16 KiB | 64 KiB | 256 KiB | 最高提升 | 相对板载直连 |
|---|---:|---:|---:|---:|---:|---:|
| **远端 · 顺序读** (`MiB/s`) | 0.53 → 0.63 | 1.71 → 2.31 | 4.20 → 7.53 | 7.38 → 18.07 | **2.45×** | 90%–92% |
| **远端 · 顺序写** (`MiB/s`) | 0.41 → 0.63 | 1.24 → 2.27 | 3.24 → 7.44 | 5.56 → 17.36 | **3.12×** | 85%–111% |
| **远端 · 随机读** (`IOPS`) | 136 → 158 | 108 → 141 | 70 → 111 | 25 → 76 | **3.02×** | 81%–95% |
| **远端 · 随机写** (`IOPS`) | 106 → 155 | 81 → 145 | 53 → 125 | 22 → 68 | **3.05×** | 85%–116% |
| **本机 · 顺序读** (`MiB/s`) | 0.70 → 0.69 | 2.47 → 2.46 | 8.37 → 8.95 | 19.50 → 20.26 | **1.07×** | 98%–107% |
| **本机 · 顺序写** (`MiB/s`) | 0.55 → 0.86 | 1.89 → 2.84 | 6.75 → 9.37 | 18.79 → 22.96 | **1.56×** | 113%–139% |
| **本机 · 随机读** (`IOPS`) | 176 → 172 | 135 → 160 | 114 → 133 | 73 → 80 | **1.18×** | 97%–102% |
| **本机 · 随机写** (`IOPS`) | 141 → 207 | 108 → 181 | 101 → 150 | 64 → 89 | **1.68×** | 113%–145% |

- 远端高并发 `4K q8b8` 随机读达 **529.8 IOPS**（本机 **94.7%**）；`256K q4b4` 达 **25.32 MiB/s**。
- 本机与远端 256 KiB Write+Flush 均通过 3 端物理盘 `O_DIRECT` SHA-256 比特级一致校验；实机连续运行 **9 小时+** 零死机、零 PCIe AER 错误。

---

## 四、大体积 FPGA 二进制产物说明（建议通过 GitHub Releases 存档）

因 GitHub 单文件推送硬限制为 100 MiB，以下编译好的大型 FPGA 二进制产物未放入 Git 提交历史，完整路径与 SHA-256 记录于 `SOURCE_MANIFEST.json`，建议在 GitHub 仓库的 **Releases** 页面作为附件上传保存（Releases 支持单文件最高 2 GiB）：

- `system.bit`（82 MB，普通版 `xcvu37p`，IDCODE `04b79093`，WNS `0.000 ns`）：
  `SHA-256: 5feb3f1befddf6fa7bd6b5cd0c141f25e5337fdb2a579bba79e09273afdecb0c`
- `route_opt.dcp`（569 MB，普通版 `xcvu37p` 布线后签核检查点）

若无需从 Release 下载，也可直接基于本仓库 `fpga/` 源码在 Vivado 2020.2 中重新生成。
