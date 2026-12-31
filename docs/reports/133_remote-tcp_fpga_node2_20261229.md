# 132 香山原型机经 remote-tcp 接入 node2（步骤 2 实机验收报告）

## 验收状态

**2026-12-29，步骤 2A（香山真机枚举、256 KiB 三端数据一致性与 `CC.SHN=1` 安全关机）与步骤 2B（全套 21 项对齐基线 `fio` 实测）全部通过验收，全程零 PCIe AER、零 Guest 内核错误、零非正常释放。**

- **Host A（`10.128.157.132`）**：分支 `feat/tcp-transport` 构建的 `build/qemu-p5`，仅配置 `10.30.19.2:7472` 的 `remote-tcp` 后端（`device=nvme0`，`4 MiB` host-staging，8 路并发）；未交接本机物理 NVMe（`0000:5e:00.0` 全程保持 `live`）。
- **Host B（`node2` / `10.30.19.2:7472`，普通 1 GbE，无 RDMA 硬件）**：常驻用户态 `~/scope-tcp/semantic-tcp`（PID `2460285`，SHA-256 `102c83855eb3a60a679c1a5fa344507940b32e91223825e26c2ba3050ed98cde`），后端为 `/dev/sdd3`（Intel S4610 SATA SSD，`ext4`）上的 100 GiB 预分配镜像文件 `~/tcp_pool.img`（`209,715,200 × 512 B`），未使用 `sudo`。
- **FPGA 硬件与驱动**：`xdma` `srcversion=6C44FB8D2A7840D82EA0143`，签名 `0x53434d31`，加载固件 `RV_BOOT_fio.bin`（SHA-256 `5ccd5a8fbe3f86baa5d1e1a977162831eb1273ae939af593ab0c557eaba54f3d`），每轮前后均校验 `0000:3a:00.0` 与 `0000:3b:00.0` 的 `UESta/CESta/DevSta` 全零及 `SR_EMPTY`。

---

## 实机排障与修复记录

在进入统一正式回归前，实机暴露并根治了三类问题（旧轮原始产物完整保留于 `build/tcp-fpga/_archive_mdts7/`）：

1. **2A 首轮 `dd | tr` 管道停顿（`verify-20261229-165217`）**：Guest 侧生成 256 KiB 测试样本时 BusyBox 管道停顿超过 40 s，触发 `SCOPE HOLD` 保护且零 AER。改用直接文件操作生成带标记测试模式，经 `recover_remote_hold.py --recover` 恢复 `SR_EMPTY` 后闭环通过。
2. **并发 256 KiB 触发段数上限报错（核心协议边界修复，`MDTS=7 → MDTS=5`）**：原 `scope_remote_agent_tcp.c` 合成 Identify Controller 时将 `MDTS` 设为 `7`（512 KiB）。执行 `256k_q4b4` 并发顺序读时，Guest Linux 块层将相邻两笔 256 KiB 合并为单笔 512 KiB（`phys_seg 121` 个非连续 4 KiB 页），超出协议上限 `SCOPE_REMOTE_MAX_SEGMENTS=64`，导致 QEMU 报 `prp-entry-range-or-limit entry=63` 并引发 Guest `I/O error`（详见 `_archive_mdts7/qread-20261229-173401/proxy.log`）。将 `scope_remote_agent_tcp.c` 中 `MDTS` 修正为 `5`（128 KiB = 32 页，即使非 4 KiB 对齐最坏仅 33 段 ≤ 64，且与 `132`/`master15` 物理 Intel NVMe SSD 的 `max_hw_sectors_kb=128` 完全同口径），通过离线全量回环测试（`./tests/run_tcp_transport.sh`）并更新部署至 `node2` 后，`qread` 与 `qwrite` 全部一次性打通。
3. **Guest 预检命令管道卡顿与长写批次拆分**：将 `scripts/sw/tcp_fpga.py` 中 `dmesg | tail -n 25` 替换为无管道 `dmesg >/tmp/dm && tail -n 25 /tmp/dm`，并将 8 项写测试拆分为 `writes_seq`（4 项）、`writes_rnd_a`（2 项）、`writes_rnd_b`（2 项），全部基于同一 `MDTS=5` 服务端进程（PID `2460285`）统一重跑。

---

## 步骤 2A 实机闭环验收（`verify-20261229-174650`）

| 验收项 | 实测结果 |
|---|---|
| 枚举与驱动 | Guest Linux 原生 `nvme` 驱动枚举 `0000:03:00.0`，`/dev/nvme0n1` 状态 `live`，容量 `209,715,200 × 512 B` |
| 协议与传输日志 | `transport=remote-tcp`、`VS=0x10200`、`CC=0x460001`、`max_io=524288`、`max_inflight=8` |
| 256 KiB 三端数据一致性 | Guest 源文件、写后 `drop_caches` 读回、`node2` 侧 `dd iflag=direct` 直读三端 SHA-256 完全一致：`9475242e6545b88115a16cf47dd84babbcc8434cbc98071fb03dfa971e505920` |
| 安全关机与释放 | `poweroff -f` 触发 `CC.SHN=1`、`shutdown Flush completed=1`，`clean_release=True`、`CLOSED / idle=1 / refcnt=0 / 0 AER` |
| Host B 进程连续性 | 全程保持 PID `2460285` 未重启，无异常日志 |

---

## 步骤 2B 全套 21 项对比基线

以下全部 `node2 TCP` 实测数据来自修复 `MDTS=5` 后的 6 组完整 `PASS` 批次（`reads-20261229-174743`、`writes_seq-20261229-175003`、`writes_rnd_a-20261229-175136`、`writes_rnd_b-20261229-175440`、`qread-20261229-175834`、`qwrite-20261229-180359`），均满足 `clean_release=True`、`guest_poweroff_confirmed=True`、零 AER、零内核错误。

每格为 **吞吐 MiB/s / 平均端到端延迟 ms**（按 fio `bw_bytes` 与 `lat_ns.mean` 计算，多次历史基线取算术平均；横线表示无同条件历史实测）。

| 测试 | N | 板载直连 | 132 本机 B3 | 15 RDMA B4 | node2 TCP | TCP / B4 |
|---|---:|---:|---:|---:|---:|---:|
| read_4k | 200 | 0.702 / 4.899 | 0.692 / 5.013 | 0.634 / 5.648 | 0.624 / 5.726 | 98.4% |
| read_16k | 150 | 2.502 / 5.768 | 2.462 / 5.797 | 2.311 / 6.238 | 2.258 / 6.473 | 97.7% |
| read_64k | 100 | 8.351 / 6.891 | 8.954 / 6.354 | 7.530 / 7.742 | 7.110 / 8.183 | 94.4% |
| read_256k | 80 | 20.080 / 11.743 | 20.263 / 11.723 | 18.067 / 13.148 | 18.692 / 12.710 | 103.5% |
| randread_4k | 200 | 0.696 / 4.906 | 0.671 / 4.970 | 0.615 / 5.770 | 0.605 / 5.854 | 98.4% |
| randread_16k | 150 | 2.437 / 5.928 | 2.493 / 5.674 | 2.207 / 6.472 | 2.232 / 6.410 | 101.1% |
| randread_64k | 100 | 8.601 / 6.710 | 8.322 / 6.886 | 6.921 / 8.293 | 6.898 / 8.182 | 99.7% |
| randread_256k | 80 | 20.028 / 11.743 | 20.040 / 11.758 | 19.048 / 12.320 | 18.282 / 13.062 | 96.0% |
| write_4k | 200 | 0.643 / 5.378 | 0.858 / 3.841 | 0.632 / 5.528 | 0.622 / 5.697 | 98.4% |
| write_16k | 60 | 2.046 / 7.089 | 2.837 / 4.753 | 2.270 / 6.144 | 2.270 / 6.161 | 100.0% |
| write_64k | 50 | 7.250 / 7.778 | 9.370 / 6.024 | 7.440 / 7.591 | 7.716 / 7.307 | 103.7% |
| write_256k | 40 | 20.410 / 11.532 | 22.962 / 9.956 | 17.361 / 13.436 | 17.422 / 13.463 | 100.4% |
| randwrite_4k | 120 | 0.632 / 5.539 | 0.810 / 4.101 | 0.605 / 5.674 | 0.593 / 5.616 | 98.0% |
| randwrite_16k | 80 | 1.948 / 7.445 | 2.827 / 4.776 | 2.264 / 5.998 | 2.277 / 5.875 | 100.6% |
| randwrite_64k | 60 | 6.884 / 8.233 | 9.356 / 5.946 | 7.829 / 7.048 | 7.411 / 7.521 | 94.7% |
| randwrite_256k | 40 | 19.849 / 11.965 | 22.346 / 10.248 | 16.920 / 13.941 | 16.393 / 13.983 | 96.9% |
| 4k_q8b8 | 240 | — | 2.185 / 12.186 | 2.070 / 12.740 | 2.020 / 13.261 | 97.6% |
| 256k_q4b4 | 40 | — | 24.800 / 39.053 | 25.316 / 38.345 | 24.213 / 39.976 | 95.6% |
| flush_4k_psync | 50 | — | 0.628 / 4.904 | 0.585 / 5.501 | 0.350 / 5.495 | 59.8% |
| 4k_w_q8b8 | 160 | — | 1.947 / 13.545 | 1.623 / 16.752 | 1.751 / 15.032 | 107.9% |
| 256k_w_q4b4 | 40 | — | 24.876 / 36.682 | 19.493 / 47.875 | 18.248 / 51.269 | 93.6% |

### 关键结论与开销分析

1. **普通读写与并发场景下，千兆 TCP 基本追平 RDMA**：除 `flush_4k_psync` 外的全部 20 项测试中，普通 1 GbE `remote-tcp` 吞吐达到 15 机硬件 iWARP RDMA（B4）的 **93.6%–107.9%**，其中 16 项 `Q=B=1` 读写达到板载直连 NVMe 的 **80.2%–116.9%**，并发大块读 `256k_q4b4` 达 **24.213 MiB/s**（`4k_q8b8` 达 **517.24 IOPS**）。原因在于 50 MHz 香山侧驱动与 BAR2 搬运主导端到端延迟（约 4–13 ms），而步骤 1 跨机软件裸测已证明 `132 ↔ node2` TCP 通道具备 `111.11 MiB/s`、4K `0.63–0.81 ms` 能力，在当前原型机速率下尚未成为瓶颈。
2. **逐笔持久化（`flush_4k_psync`）的吞吐差距主要来自 `VWC=0` 与 `VWC=1` 的持久化语义差异**。TCP 吞吐为 `0.350 MiB/s`（89.6 IOPS），为 RDMA B4（`0.585 MiB/s`）的 **59.8%**。写请求本身的平均延迟接近（B3 `4.904 ms`、B4 `5.501 ms`、TCP `5.495 ms`），差距集中在 fio 单独统计的 49 次 `sync`。

   - **B3/B4（`VWC=0`）**。`132`（`0000:5e:00.0`）与 `master15`（`nvme0n1`）均使用带掉电保护电容的企业级 `INTEL SSDPE2KX010T8`。两机 Linux sysfs 的 `/sys/block/nvme*/queue/write_cache` 均为 `write through`（NVMe Identify Controller `VWC=0`），`max_hw_sectors_kb=128`。B4 原始日志（相对仓库父目录的 `next/scope-baselines/P5-min-20261226/runs/remote-batch-20261227-230907/proxy.log`）中，整批共 212 条 `qid=1` 提交，含 50 笔 `flush_4k_psync` 写和 160 笔 `4k_w_q8b8` 写，**`bytes=0`（NVMe Flush）为 0 条**。Guest Linux 块层因 `VWC=0` 省去了设备侧 Flush，fio 的 `sync` 平均耗时（B3 `0.425 ms`、B4 `0.380 ms`）仅反映 Guest 系统调用和内核空转开销。
   - **node2 TCP（`VWC=1`）**。对 `ext4` 上的可写文件 `~/tcp_pool.img`，[服务端](../../host-b-agent/src/scope_remote_agent_tcp.c#L208) 通过 `w->buf[525] = !b->ro` 上报 `VWC=1`。仓库内 `build/tcp-fpga/qwrite-20261229-180359/proxy.log` 记录了 51 条 `qid=1` 零字节完成。其中 `request=11..107` 的奇数号对应 `flush_4k_psync` 实际下发的 **49 条 NVMe Flush**，另外两条 `request=269`、`350` 分别来自后续 `4k_w_q8b8`、`256k_w_q4b4` 的 `end_fsync=1`，不计入本项。
   - **延迟拆解**。TCP 的 fio `sync` 平均耗时为 **`4.274 ms`**（P50 `3.916 ms`、P99 `11.076 ms`）。这 49 条 Flush 的 [Proxy 计时区间](../../qemu/hw/misc/scope_fpga_vswitch.c#L6721)（`SUBMIT → COMPLETE`）涵盖 Host A 代理转发、TCP 往返、`node2` 的 `fdatasync(fd)` 及完成发布，平均 **`0.572 ms`（13.4%）**，中位数 `0.569 ms`，范围 `0.529–0.640 ms`。按均值相减，区间外约 **`3.702 ms`（86.6%）**，主要来自 50 MHz 香山 Guest 多执行一条完整 NVMe Flush 的系统调用、块层与驱动处理以及 Doorbell/CQE/INTx 往返。

   因此，同样写入 50 笔，TCP 的设备侧命令总数接近翻倍（**99 vs 50**，即 50 写加 49 条 Flush 对比 B4 的 50 写）。仅凭 fio 的 `sync` 差距不能推断 SATA `fdatasync` 慢一个数量级。该持久化语义与延迟分层差异直接支撑后续异构池调配与响应时序控制。

3. **双端代理 CPU 开销低**：21 项实测中，Host A（`132` QEMU `remote-tcp` 代理）窗口单核 CPU 占用为 **10.68%–33.84%**（大块写因 BAR2 C2H 搬运偏高，读与小块在 10.7%–21.0%），Host B（`node2` `semantic-tcp`）单核 CPU 占用仅 **0.27%–1.41%**。

### 数据来源与限制

- [逐次测试摘要](133_fio_summary.csv) 共记录 114 条结构化样本（板载 48 条 + B3 + B4 + TCP 21 条），保留原始文件名、批次状态、样本数、运行时间、带宽、IOPS、平均/P50/P99 延迟、sync 次数及 TCP 两侧 CPU 采样。`scripts/sw/tcp_compare.py` 直接由 `132` 本地归档与本次 `build/tcp-fpga/*/PASS` 重建，未修改任何历史归档。
- 板载取 `fio-provenance.csv` 对应的 48 份 60 秒原始 JSON（无同条件并发及逐笔 Flush 测量）。B3 和 B4 沿用 130、131 归档的固定次数批次（B4 的 16/64/256 KiB 顺序写来自 R1c trace 轮）。
- `133_fio_summary.csv` 中 4 条 `batch=failed` 样本沿用[报告 131](131_SCOPE_P5完整4档读写曲线与写Flush闭环_B3B4冻结验收_20261227.md) 的取样口径。B4 `write_4k` 来自 `remote-batch-20261227-223914`、`remote-batch-20261227-224116`、`remote-batch-20261227-224319`，B3 `256k_q4b4` 来自 `batch-20261227-212818`（另有 `ok` 批次 `batch-20261227-213635`）。各批次均因后续用例触发香山 60 s `fio_timeout`，导致 `result.json` 将整批标为 `failed`。上述子用例均已完成预定 I/O（B4 各 200 笔、B3 40 笔），`job.error=0`，且 B4 三次吞吐高度一致（`0.6331 / 0.6336 / 0.6305 MiB/s`），故保留这 4 条样本并在 CSV 中照录原批次状态。
- Q1 读写采用 `io_uring`、`direct=1`、`offset=1G`、`size=32G`、`numjobs=1`；并发点采用 `iodepth=batch_submit=batch_complete`；普通写启用 `end_fsync=1`；`flush_4k_psync` 采用 `psync` + `fsync=1`（50 笔写产生 49 个独立 `sync` 样本；对比表延迟栏为写延迟 `write.lat_ns.mean`，不含单独统计的 `sync.lat_ns.mean`）。
- 两侧 CPU 百分比按进程累计 CPU 秒数差除以对应墙钟窗口（100% = 1 个逻辑核），窗口包含 Guest 命令回显与状态确认，Host B 另含 SSH 采样边界开销，供工程量级参考。

---

## 最终现场状态

- **Host A（`10.128.157.132`）**：`CLOSED`、`idle=1`、`intx=0`、`route_err=0`、`xdma refcnt=0`、`SR_EMPTY`、`3a/3b` AER 全零、本机 NVMe `0000:5e:00.0` 状态 `live`。
- **Host B（`node2` / `10.30.19.2:7472`）**：`semantic-tcp` PID `2460285` 常驻监听（1 线程，0 已建立连接，空闲 CPU `0.0%`，日志仅 1 行启动记录无异常）。
