# SCOPE remote-tcp

Host B 通过 TCP 提供独占的语义级 NVMe 命名空间。一个进程服务一个后端，每次接入一个客户端，允许 8 笔在途请求。服务端在 CLOSE 或断链后排空已接收的完整请求，回收工作线程后继续 accept。协议使用明文，设备 ID 仅用于匹配。请限制监听地址和网络访问范围，确保后端没有其他写入方。

## 构建与回环

在仓库根目录运行

```sh
./build_all.sh semantic-tcp
./build_all.sh semantic-tcp-trace
./tests/run_tcp_transport.sh
```

服务端独立构建只需 Linux C11 工具链和 pthread。回环脚本还会构建原 RDMA 目标和 qemu-p5，Host A 构建环境沿用仓库的 RDMA 开发库。脚本将真实 QEMU 传输对象链接到测试客户端，使用 /tmp 下的 16 MiB 预分配文件。解析配置时只给 QEMU 传入临时目录内不存在的设备路径。

## node2 部署示例

将 build/semantic-tcp 复制到目标机的用户目录。下面命令只适用于新建文件，目标已存在时第一条命令会跳过分配。启动前核对路径、容量和独占使用情况。文件系统须支持 O_DIRECT 和 512 字节偏移及长度。100 GiB 对应 209715200 个逻辑块。

```sh
test ! -e "$HOME/tcp_pool.img" && fallocate -l 100G "$HOME/tcp_pool.img"
"$HOME/semantic-tcp" --bind 10.30.19.2 --port 7472 --device-id nvme0 --file "$HOME/tcp_pool.img"
```

默认监听 0.0.0.0 端口 7472，设备名 nvme0。可加 --read-only 拒绝写入。--once 在一个连接结束后退出。采集 trace 时使用 semantic-tcp-trace，设置 SCOPE_TRACE_FILE 为不存在的 CSV 路径，配合 --once 正常退出时导出。文件和块设备的容量须是 512 字节的整数倍。

Host A 后端配置示例

```json
{
  "version": 1,
  "devices": [{
    "type": "nvme",
    "transport": "remote-tcp",
    "remote-host": "10.30.19.2",
    "remote-service": "7472",
    "remote-device-id": "nvme0"
  }]
}
```

TCP 固定使用 semantic、NSID 1 和 4 MiB host-staging。连接与已排空的 CLOSE 在生命周期边界等待确认。运行时 submit/poll 使用非阻塞套接字，按 request_id 将返回数据放回原 staging 分段。

## 数据与故障语义

- 协议头 48 字节，payload_len 只计控制结构。带 TCP_INLINE_DATA 的 SUBMIT 后接 data_len 字节，带此标志的 COMPLETE 后接 transferred 字节。发送端一次 sendmsg 提交向量，短写时从中断处续传。每笔读写只有一次请求和一次响应。
- 传输槽位上限 512 KiB；合成 NVMe Identify Controller 上报 `MDTS=5`（128 KiB，最坏 33 个非连续 4 KiB 页），确保 Guest Linux 合并 I/O 永不超出协议 `SCOPE_REMOTE_MAX_SEGMENTS=64` 上限，且与本机/RDMA 物理 Intel NVMe SSD 的 `max_hw_sectors_kb=128` 保持同口径。普通写完成表示 pwrite 成功。FUA 写额外执行 fdatasync，Flush 先等待前序工作完成再执行 fdatasync。控制器正常关机走内部 Flush。
- 未收完整的写请求会丢弃。断链前已收完整且未收到完成响应的写有可能已经执行，重连前需核实结果。客户端上报 FAILED，无自动重放。
- 回环覆盖传输、合成 Admin 和文件 I/O。香山与 node2 已通过步骤 2A（Guest 枚举、BAR2 复制与三端数据一致性、安全关机）和步骤 2B（21 项跨机 fio 实测）的实机验收，详见[报告 133](reports/133_remote-tcp_fpga_node2_20261229.md)。更换宿主机或文件系统时仍需核对 `O_DIRECT` 对齐要求与落盘语义。
