# P5 远端 RDMA `semantic` 基线实测、双端微秒拆解与架构路线评估

2026-12-27 · [进度总表](112_SCOPE研究进度与计划变更.md) · [本机 opt1 报告](128_SCOPE_P5本机L01_L02软件优化与QD扩展验收_20261227.md) · [多 QD 与复制审查](117_SCOPE多QD与远端复制审查_20261226.md)

## 1 实验拓扑、工程准备与安全边界

- **Host A（`debian-qdma-dev`, `10.128.157.132`）**：FPGA `0000:3b:00.0`（`P5-xcvu37p`，`system.bit` SHA-256 `5feb3f1b...`），XDMA 驱动 `6C44FB8D2A7840D82EA0143`，Proxy 为已冻结的 `opt1 (L01+L02)`（仅新增 `proxy/scope_staged.inc` 一行远端正常关机 `CC.SHN=1` 放行，离线 `tests/shutdown.py` 15/15、`stop_release.py` 13/13、`ecam_bounds.py` 全部通过；**全程未解绑本机 `0000:5e:00.0` SSD**）。
- **Host B（`master15`, `10.30.19.15`）**：Intel P4510 931.5 GiB（`/dev/nvme0n1`，序列号 `BTLJ910006931P0FGN`，固件 `VDV10131`，未挂载、与系统盘 `sda/sdb` 隔离），部署强制 `--readonly`（`O_RDONLY | O_DIRECT` + 拒绝 Write/Flush opcode）的 `semantic` / `semantic-trace`，两端 `scope_remote_proto.h` 逐字节一致（`e51bf8abc4...`）。
- **网络与硬件核查**：两端均通过 `eno3` / Intel X722 iWARP `iwo3/1`（**1000 Mb/s 1 GbE**，经网关 `10.128.157.254` 一跳路由，ping RTT `0.39–0.56 ms`；两台机器的 10 GbE 口 `eno1/eno2` 均为 `Link detected: no`）。Host A 内核配置为 `CONFIG_PCI_P2PDMA=n`、`CONFIG_DMABUF_MOVE_NOTIFY=n`，`dmesg` 明确打印 `xdma: peer export disabled: CONFIG_PCI_P2PDMA=n`。
- **打通过程中定位并修复的两个工程阻塞点**：
  1. `agent/scope_remote_agent.c` 原先硬编码 `AGENT_DEFAULT_VS = 0x00010400`（NVMe 1.4），导致 Guest Linux 对真实 NVMe 1.2 的 Intel P4510 下发 `CNS=0x03`（Identify Namespace Descriptors）失败（`0x4002`）而拒绝创建 `/dev/nvme0n1`；改为从物理控制器 Identify Controller 字节 `80..83` 读取真实 `VER`（`0x00010200`）后，Guest 正常枚举 `/dev/nvme0n1` 且 1 GiB 处 4 KiB SHA-256（`e3c69ed27f7d1f6fedfddcf1e484083974001ce1ec87afca7a3c7e918086db5e`）逐字节一致。
  2. `proxy/scope_staged.inc` 原先对远端后端仅检查 `!NVME_CC_EN(guest_cc)`，忽略了 Linux 正常 `nvme_shutdown()` 会置 `CC.SHN=1` 同时保持 `CC.EN=1`（`0x464001`），导致正常关机误报 `SCOPE HOLD`；放行 `CC.SHN=1` 且全队列排空后，远端运行均以 `clean_staged_release` 干净释放。
- **全过程安全审计**：全部远端与本机运行期间，Host A `3a:00.0 / 3b:00.0` 双端 AER 全程保持 `UESta=0, CESta=0`，本机 `5e:00.0` 全程未触碰，Host B `/dev/nvme0n1` 累计 `writes_delta = 0`。

---

## 2 本机 `opt1` vs 远端 `semantic` 基线实测总表（全只读，非插桩）

### 2.1 单深度基线（`M01` 4 KiB 随机读 n=400；`M02` 256 KiB 顺序读 n=200）

| 负载 | 本机 `opt1`（128） | 远端 `semantic` 基线 | 远端 / 本机 | 远端 `lat P50` / `clat P50` | 远端归档 run_dir |
|---|---:|---:|---:|---:|---|
| `M01` 4K `psync` | `192.63 IOPS` (`0.752 MiB/s`) | **`160.65 ± 0.28 IOPS`** (`0.628 MiB/s`, n=2, CV `0.17%`) | `83.4%` (`-16.6%`) | `5.37 ms` / `5.24 ms` | `remote-batch-20261227-181625`, `182033` |
| `M01` 4K `io_uring` | `173.96 IOPS` (`0.680 MiB/s`) | **`151.33 ± 0.50 IOPS`** (`0.591 MiB/s`, n=4) | `87.0%` (`-13.0%`) | `5.28 ms` / `2.41 ms` | `remote-batch-20261227-183627` |
| `M02` 256K `psync` | `20.66 MiB/s` (`82.6 IOPS`) | **`6.559 ± 0.038 MiB/s`** (`26.24 IOPS`, n=2, CV `0.58%`) | **`31.7%` (`-68.3%`)** | **`37.22 ms`** / `37.22 ms` | `remote-batch-20261227-181625`, `182033` |
| `M02` 256K `io_uring` | `20.49 MiB/s` (`82.0 IOPS`) | **`6.323 MiB/s`** (`25.29 IOPS`) | **`30.9%` (`-69.1%`)** | **`38.54 ms`** / `31.59 ms` | `remote-batch-20261227-183627` |

### 2.2 批量队列深度扩展（`io_uring`, `batch_submit = batch_complete = QD`）

| 负载 | 本机 `opt1` (`batch-20261227-180341` / `128`) | 远端 `semantic` 基线 (`183747` / `185730` / `184844`) | 远端 / 本机 | 关键观察 |
|---|---:|---:|---:|---|
| `4K q1b1` | `169.30 IOPS` (`clat P50 = 0.14 ms`) | `148.0 ± 1.1 IOPS` (`clat P50 = 1.55–2.38 ms`) | `87.4%` | 4K 单发远端仅差 13% |
| `4K q2b2` | `197.11 IOPS` (`clat P50 = 0.15 ms`) | `182.3 ± 1.9 IOPS` (`clat P50 = 1.47–2.15 ms`) | `92.5%` | 批量分摊 Guest CPU 后接近 |
| `4K q4b4` | `413.22 IOPS` (`clat P50 = 1.12 ms`) | `119.1 IOPS`（含单次 `1.01–1.02 s` iWARP RTO 毛刺；`lat P50 = 11.47 ms`, `clat P50 = 6.78–7.11 ms`） | 受单次 1s RTO 拖累 | 两次均在约第 73–75 秒出现一次 1.01–1.02s 延迟尖峰（i40iw TCP RTO 特征） |
| `4K q8b8` | **`559.44 IOPS`** (`clat P50 = 0.19 ms`) | **`377.1 ± 3.8 IOPS`** (`clat P50 = 9.11–9.37 ms`) | **`67.4%`** | **`max_inflight=1` 强行把 8 条请求逐条串行**，`clat P50` 为本机的 **49 倍** |
| `256K q1b1` | `19.49 MiB/s` (`lat P50 = 11.54 ms`, n=2, 同 `B=Q, n=40`) | **`6.37 MiB/s`** (`lat P50 = 37.49 ms`, `184844`) | `32.7%` | 每次 128 KiB 发送 32 个串行 RDMA 段（同口径补测见 `212818/213142`） |
| `256K q2b2` | **`23.05 MiB/s`** (`lat P50 = 18.35 ms`, n=2, 同 `B=Q, n=40`) | **`6.97 MiB/s`** (`lat P50 = 69.73 ms`, `184844`) | **`30.2%`** | 无法并发重叠网络传输，吞吐不到本机 1/3、延迟高达本机 **3.8×** |

> 注：`256K q4b4` 在 3 次尝试中均在完成精确 8 的倍数条 128 KiB 读请求（`48 / 64 / 80` 条，即连续 8×16 ms = 128 ms 密集 BAR2 回填 + `intx_level=1` 期间）发生 Guest 卡住（0 AER、0 错误、已提交请求全部 `status=0x0000` 完成）。

---

## 3 A/B 双端微秒级 Trace 拆解（`remote-batch-20261227-184708`）

- Host A `proxy_trace.csv`：`saved=5513, dropped=0`；Host B `agent_trace.csv`：`saved=1930, dropped=0`。两主机独立单调时钟，严格按 `request_id` 匹配区间相减（不跨机减绝对时间戳）。

| 阶段（µs，取中位数 P50 / 均值） | `4K psync` (n=100, seg=1) | `4K q8b8` (n=120, seg=1) | `256K q2b2` (128K×80, seg=31.8) | `256K psync` (128K×80, seg=28.0) | 根因定位 |
|---|---:|---:|---:|---:|---|
| `A: sqe → post`（PRP+入队+post） | `1.5 / 1.7` | `1.3 / 1.7` | `1.6 / 1.9` | `1.3 / 1.8` | 极低，不是瓶颈 |
| `B: rx → pread_enter` | `0.2 / 0.5` | `0.1 / 0.2` | `0.2 / 0.2` | `0.2 / 0.2` | 极低 |
| **`B: pread`（P4510 `O_DIRECT`）** | **`83.3 / 89.3`** | **`74.4 / 82.8`** | **`86.4 / 179.1`** | **`75.9 / 167.8`** | **Host B 内核块层+SSD 本身仅 ~80 µs！** |
| **`B: RDMA WRITE + seg WCs`** | **`403.5 / 404.7`** | **`377.1 / 396.8`** | **`12,834 / 12,779`** | **`12,716 / 11,418`** | **#1 罪魁：4K 浪费 1 整轮 RTT；128K 被迫串行等 32 次 RDMA WC！** |
| `Wire + poll residual (A−B)` | `427.9 / 427.6` | `425.3 / 423.6` | `434.1 / 430.4` | `433.6 / 432.7` | 1 轮 iWARP RTT + B/A 轮询 `usleep(20)` |
| **`A: complete → payload_back`** | **`40.4 / 38.8`** | **`23.2 / 24.6`** | **`2,143 / 2,165`** | **`14,793 / 10,149` (P95 `20,188`)** | **#2 隐藏悬崖：BAR2 为 `UC`，`>4 KiB` 段触发 glibc `rep movsb` 退化为 1 字节 PCIe 写！** |
| `A: payload_back → CQE pub` | `80.3 / 77.6` | `61.8 / 62.6` | `52.8 / 56.1` | `52.7 / 54.4` | CQE 读回冲刷 BAR2 posted 写队列 |
| **A 端单请求总耗时 (`sqe → rel`)** | **`1,041`** | **`994`** | **`15,574`** | **`25,436` (P95 `30,628`)** | 128K 单次耗时达 15.6–30.6 ms |
| `Gap: prev rel → next sqe` | `4,936 / 5,172` | **`P50 = 10.1`** | **`P50 = 27.4`** | **`P50 = 39.1`** | **#3 并发阻塞：批量/256K 后续请求已就绪，仅被 `max_inflight=1` 卡死** |

### 关键系统级发现：`UC` BAR2 + glibc 2.35 ERMS `rep movsb` 10× 性能悬崖（实测交叉验证）

- Host A CPU 为 Intel Xeon Gold 6248R（含 `erms` / `avx2` / `avx512f`），Ubuntu glibc 2.35 默认在 `memcpy` 长度 `> 4096 B` 时切换到 `rep movsb`。
- `xdma` 驱动 `bridge_mmap()` 将 BAR2（实际为 64-bit prefetchable）以 `pgprot_noncached`（`UC`）映射；`rep movsb` 落在 `UC` MMIO 上会退化为**逐字节 PCIe MMIO 写**，导致吞吐暴跌 ~8–10 倍：
  - `01-psync-r1` / `02-psync-r2` 中 400/400 次 128 KiB 恰好全为 `segments=32`（每段 4096 B，未过阈值）：`latency_us P50 = 15,823–15,867 µs`（`payload_back ≈ 2.14 ms`）；
  - `06-dual-trace` 中 60 次 128 KiB 因相邻页合并变成 `segments=24` 或 `31`（出现 `>= 8 KiB` 段）：**RDMA 段数少了、但总延迟反而暴涨 `+11.8 ms`（P50 `27,532 µs`），其中 `payload_back` 单独从 `2.14 ms` 飙升至 `14.8–20.2 ms`！**

---

## 4 架构路线定量对比：原路径重构 vs 替代架构

| 路线 | 核心做法 | 可行性 | 定量收益评估（基于第 3 节实测微秒数） | 结论 |
|---|---|---|---|---|
| **方案 A：重构 `semantic` 数据面与并发层（推荐）** | ① 线上合并连续 staging 段（32→1）；② 替换 `UC` BAR2 `memcpy` 为显式 64-bit/AVX2 写（并评估 `WC` BAR2）；③ 利用 RC QP 保序实现单 RTT 流水（`RDMA_WRITE` unsignaled + `SEND`，4K 可直接 Inline 进 `SEND`）并去掉 B 端 `usleep(20)`；④ 解除 `max_inflight=1`（多槽位独立 staging 切片 + B 端异步 `io_uring`/多请求并发） | **100% 现网可行**，纯软件改动、零内核/FPGA/硬件风险 | • **256K QD1**：`6.5 → ~15–19 MiB/s`（**2.3×–3.0×**）<br>• **256K QD2**：`7.0 → ~20–24 MiB/s`（**3.0×–3.4×**，逼近本机 `25.0 MiB/s`）<br>• **4K QD1**：远端 `1041 → ~530 µs`，`161 → ~178 IOPS`<br>• **4K q8b8**：`377 → ~490–530 IOPS`（**+30%–40%**，逼近本机 `559 IOPS`） | **首选主力路线**：Trace 证明 90% 损耗在协议/数据面实现而非 `semantic` 架构本身 |
| **方案 B：切换现有 `shadow-queue`** | Host B 解绑 `nvme` 驱动，VFIO 直驱物理 P4510，经 RDMA 透传 BAR 读写 | 需在 `master15` 解绑盘改绑 `vfio-pci` | B 端 `pread` 仅占 `74–86 µs`，VFIO 最多省 `15–20 µs`，但现有 `shadow-queue` 每条 I/O 多发 1 轮 `BAR_WRITE`+`BAR_RESP`（`+425 µs`），且同样有 32 段串行 WC、`max_inflight=1` 和 A 端 `UC` BAR2 拷贝——**直接切换反而更慢** | **不作为主路线**（方案 A 收口后可按需补一组对照，证实用数据选型） |
| **方案 C：`peer-dmabuf` 零拷贝** | Host B RNIC 直接 RDMA WRITE 到 Host A FPGA BAR2 | **当前不可行**：132 内核 `CONFIG_PCI_P2PDMA=n`、`DMABUF_MOVE_NOTIFY=n`，且 X722 `iwo3` 未验证 dmabuf MR | 4K 回填仅 `23–40 µs`（`<0.7%`）；256K 修复 `rep movsb` + `WC` 后可压至 `~0.8–2.1 ms`，远小于重构方案 A 的收益 | **放弃现网实施**，论文中作为硬件/内核约束与 `WC`/向量写替代方案的定量分析 |
| **方案 D：换普通 TCP 或换 10GbE 物理直连** | 改传输层或机房新接 10GbE 光纤 | D1 重写量大；D2 需机房物理插线 | 不做方案 A 的话，即使换 10GbE，256K 仍会被 `UC` BAR2 `rep movsb` 与 32 次串行等待卡死 | **软件必须先做方案 A** |
