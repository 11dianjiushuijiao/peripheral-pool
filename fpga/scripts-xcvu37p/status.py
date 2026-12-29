from pathlib import Path
import sys,datetime
p=next(Path('../../../Communication Document').glob('112_*md'))
a,b=p.read_text().split('## 当前停在哪里\n',1)
title='**P5 最小整板与 S1–S4（用户已确认）**'
if title not in b:
 b='\n### 先前记录（以下 P5b 后续安排暂停）\n'+b+'\n## 2026-12-26 调整为最小整板与软件止血\n\n保留原香山、DDR4 MIG、XDMA、Bypass 和 32 B 协议，只引入 D1 路由流水、seq 非零与 ACK 修复、默认 CLOSED 和无盘模式。首版不接 ILA。暂停 64 槽流控、快照、p4_taps、P5b、owner 和扩展统计。整板布线后报告 WNS/TNS/WHS/THS 和 DRC。并行修复超时、C2H、常驻缓冲和本机/远端测量。上板、驱动和 SSD 操作分别等确认。\n'
else: b=b.split('\n',2)[2]
s=sys.argv[1]
p.write_text(a+'## 当前停在哪里\n\n'+title+'　'+s+' 工作目录 `next/scope-baselines/P5-xcvu37p-20261227`。\n'+b+'\n- '+datetime.datetime.now().strftime('%m-%d %H:%M')+' '+s+'\n')
