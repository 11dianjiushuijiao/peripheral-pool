#!/usr/bin/env python3
"""Generate ONE clean PPT-ready before-vs-after summary figure (Q=1, B=1, Throughput + Latency)."""
import csv
import json
import shutil
import statistics
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
import matplotlib.patheffects as pe
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

ROOT = Path("/home/maxiangyu/projects/next/scope-baselines/P5-min-20261226")
PAPER_ROOT = Path("/home/maxiangyu/workspace_tmp/paper-experiment-reproduction-20261124")
OUT_DIR = ROOT / "figures"
DOC_FIG_DIR = Path("/home/maxiangyu/projects/Communication Document/figures_b3b4_20261228")
OUT_DIR.mkdir(parents=True, exist_ok=True)
DOC_FIG_DIR.mkdir(parents=True, exist_ok=True)

for fpath in [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]:
    if Path(fpath).is_file():
        fm.fontManager.addfont(fpath)

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Noto Sans CJK SC", "Noto Sans CJK JP", "DejaVu Sans"],
    "axes.unicode_minus": False,
    "font.size": 10.5,
    "axes.titlesize": 12.2,
    "axes.titleweight": "bold",
    "axes.labelsize": 11,
    "xtick.labelsize": 10.5,
    "ytick.labelsize": 9.8,
    "legend.fontsize": 10.2,
    "axes.linewidth": 0.9,
    "axes.edgecolor": "#475569",
    "xtick.color": "#1E293B",
    "ytick.color": "#334155",
    "text.color": "#0F172A",
    "pdf.fonttype": 3,
    "ps.fonttype": 3,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
})


def read_fio_json(path: Path, wl: str = None) -> dict:
    d = json.loads(path.read_text())
    j = d["jobs"][0]
    if wl is None:
        rw = j.get("job options", {}).get("rw") or d.get("global options", {}).get("rw", "read")
    else:
        rw = wl
    sec = j["write"] if rw in ("write", "randwrite") else j["read"]
    return {
        "bw": sec["bw_bytes"] / 1048576.0,
        "iops": sec["iops"],
        "lat_mean": sec["lat_ns"]["mean"] / 1e6,
    }


def load_paper() -> dict:
    groups = {}
    with open(PAPER_ROOT / "fio-provenance.csv") as f:
        for r in csv.DictReader(f):
            pl, wl, bs = r["placement"], r["workload"], int(r["bs_bytes"]) // 1024
            p = Path(r["raw_json"])
            if not p.is_file():
                p = PAPER_ROOT / r["raw_package_path"]
            m = read_fio_json(p, wl=wl)
            groups.setdefault((pl, wl, bs), []).append(m)
    out = {}
    for k, xs in groups.items():
        out[k] = {f: statistics.mean(x[f] for x in xs) for f in ("bw", "iops", "lat_mean")}
    return out


def load_ours():
    base = ROOT / "runs/b3b4-complete-20261227"

    def load_audit(rel):
        a = json.loads((base / rel / "attempts.json").read_text())
        rd = None
        for x in reversed(a):
            if x.get("status") == "ok" and x.get("run_dir"):
                rd = Path(x["run_dir"])
                break
        if rd is None:
            rd = Path(a[0]["run_dir"])
        res = {}
        for jf in sorted(rd.glob("*.json")):
            if jf.name in ("result.json", "phase-a.json", "proxy_argv.json", "uart_argv.json"):
                continue
            res[jf.stem] = read_fio_json(jf)
        return res

    loc = {}
    for s in ("local/01-read-seq", "local/02-read-rnd", "local/03-write-seq", "local/04-write-rnd"):
        loc.update(load_audit(s))

    rem = {}
    w4 = []
    for x in json.loads((base / "remote/03-write-seq/attempts.json").read_text()):
        p = Path(x["run_dir"]) / "write_4k.json"
        if p.is_file():
            w4.append(read_fio_json(p))
    rem["write_4k"] = {k: statistics.mean(x[k] for x in w4) for k in ("bw", "iops", "lat_mean")}
    for s in (
        "remote/01-read-seq",
        "remote/02-read-rnd",
        "remote/03c-write-seq-r1c-trace",
        "remote/04a-write-rnd-4-16",
        "remote/04b-write-rnd-64-256",
    ):
        rem.update(load_audit(s))
    return loc, rem


paper = load_paper()
ours_loc, ours_rem = load_ours()

C_REM_PRE = "#FCA5A5"
C_REM_PRE_EDGE = "#DC2626"
C_REM_POST = "#059669"
C_LOC_PRE = "#BFDBFE"
C_LOC_PRE_EDGE = "#2563EB"
C_LOC_POST = "#1D4ED8"
C_OB = "#334155"

workloads = [
    ("read", "顺序读"),
    ("write", "顺序写"),
    ("randread", "随机读"),
    ("randwrite", "随机写"),
]

fig, axes = plt.subplots(2, 2, figsize=(15.4, 8.9), dpi=300)
fig.subplots_adjust(left=0.062, right=0.985, top=0.785, bottom=0.075, wspace=0.14, hspace=0.37)

halo = [pe.withStroke(linewidth=3.0, foreground="white")]


def draw_panel(ax, bs_kb: int, metric: str, title: str, ylabel: str, is_lat: bool):
    x = np.arange(len(workloads))
    w = 0.175
    offsets = [-0.295, -0.105, 0.105, 0.295]

    rem_pre = [paper[("Host-remote", wl, bs_kb)][metric] for wl, _ in workloads]
    rem_post = [ours_rem[f"{wl}_{bs_kb}k"][metric] for wl, _ in workloads]
    loc_pre = [paper[("Host-local", wl, bs_kb)][metric] for wl, _ in workloads]
    loc_post = [ours_loc[f"{wl}_{bs_kb}k"][metric] for wl, _ in workloads]
    ob_vals = [paper[("On-board", wl, bs_kb)][metric] for wl, _ in workloads]

    all_vals = rem_pre + rem_post + loc_pre + loc_post + ob_vals
    ymax = max(all_vals)
    ax.set_ylim(0, ymax * 1.34)

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", color="#E2E8F0", linewidth=0.8, linestyle="-")
    ax.set_axisbelow(True)

    for i in range(len(workloads)):
        if i % 2 == 1:
            ax.axvspan(i - 0.45, i + 0.45, color="#F8FAFC", zorder=0)

    b1 = ax.bar(x + offsets[0], rem_pre, width=w, color=C_REM_PRE, edgecolor=C_REM_PRE_EDGE,
                linewidth=1.0, hatch="///", zorder=3)
    b2 = ax.bar(x + offsets[1], rem_post, width=w, color=C_REM_POST, edgecolor="#065F46",
                linewidth=0.9, zorder=3)
    b3 = ax.bar(x + offsets[2], loc_pre, width=w, color=C_LOC_PRE, edgecolor=C_LOC_PRE_EDGE,
                linewidth=1.0, hatch="///", zorder=3)
    b4 = ax.bar(x + offsets[3], loc_post, width=w, color=C_LOC_POST, edgecolor="#1E3A8A",
                linewidth=0.9, zorder=3)

    for i, obv in enumerate(ob_vals):
        ax.plot([i - 0.41, i + 0.41], [obv, obv], color=C_OB, linestyle="--",
                linewidth=1.45, alpha=0.85, zorder=4)

    def fmt(v):
        if metric == "iops":
            return f"{v:.0f}"
        return f"{v:.1f}"

    for bars, col, weight in [
        (b1, "#991B1B", "normal"),
        (b2, "#065F46", "bold"),
        (b3, "#1E40AF", "normal"),
        (b4, "#1E3A8A", "bold"),
    ]:
        for idx, bar in enumerate(bars):
            h = bar.get_height()
            obv = ob_vals[idx]
            y_txt = h + ymax * 0.016
            if abs((y_txt + ymax * 0.022) - obv) < ymax * 0.032 and h <= obv + ymax * 0.015:
                y_txt = max(y_txt, obv + ymax * 0.016)
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                y_txt,
                fmt(h),
                ha="center", va="bottom",
                fontsize=8.3, color=col, fontweight=weight,
                path_effects=halo, zorder=8,
            )

    for i in range(len(workloads)):
        v0, v1 = rem_pre[i], rem_post[i]
        if is_lat:
            pct = (v1 - v0) / v0 * 100.0
            badge = f"远端 {pct:.0f}%"
        else:
            ratio = v1 / v0
            badge = f"远端 {ratio:.2f}×" if ratio >= 1.8 else f"远端 +{(ratio - 1)*100:.0f}%"
        y_top_rem = max(v0, v1, ob_vals[i])
        ax.text(
            x[i] - 0.20,
            y_top_rem + ymax * 0.135,
            badge,
            ha="center", va="bottom",
            fontsize=8.5, fontweight="bold", color="#065F46",
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#ECFDF5", edgecolor="#10B981", linewidth=0.9),
            zorder=9,
        )

        l0, l1 = loc_pre[i], loc_post[i]
        if is_lat:
            lpct = (l1 - l0) / l0 * 100.0
            if lpct <= -8.0:
                y_top_loc = max(l0, l1, ob_vals[i])
                ax.text(
                    x[i] + 0.20,
                    y_top_loc + ymax * 0.135,
                    f"本机 {lpct:.0f}%",
                    ha="center", va="bottom",
                    fontsize=8.2, fontweight="bold", color="#1E40AF",
                    bbox=dict(boxstyle="round,pad=0.20", facecolor="#EFF6FF", edgecolor="#60A5FA", linewidth=0.85),
                    zorder=9,
                )
        else:
            lpct = (l1 - l0) / l0 * 100.0
            if lpct >= 8.0:
                y_top_loc = max(l0, l1, ob_vals[i])
                ax.text(
                    x[i] + 0.20,
                    y_top_loc + ymax * 0.135,
                    f"本机 +{lpct:.0f}%",
                    ha="center", va="bottom",
                    fontsize=8.2, fontweight="bold", color="#1E40AF",
                    bbox=dict(boxstyle="round,pad=0.20", facecolor="#EFF6FF", edgecolor="#60A5FA", linewidth=0.85),
                    zorder=9,
                )

    ax.set_xticks(x)
    ax.set_xticklabels([label for _, label in workloads], fontweight="bold")
    ax.set_ylabel(ylabel, fontweight="bold")
    ax.set_title(title, pad=10, loc="left")
    ax.set_xlim(-0.48, len(workloads) - 0.52)


draw_panel(axes[0, 0], 256, "bw",       "(a) 大块 256 KiB：吞吐对比（越高越好 ↑）",     "吞吐 (MiB/s)", is_lat=False)
draw_panel(axes[0, 1], 256, "lat_mean", "(b) 大块 256 KiB：平均延迟对比（越低越好 ↓）", "平均延迟 (ms)", is_lat=True)
draw_panel(axes[1, 0], 4,   "iops",     "(c) 小块 4 KiB：吞吐对比（越高越好 ↑）",       "吞吐 (IOPS)",  is_lat=False)
draw_panel(axes[1, 1], 4,   "lat_mean", "(d) 小块 4 KiB：平均延迟对比（越低越好 ↓）",   "平均延迟 (ms)", is_lat=True)

fig.suptitle(
    "SCOPE 独占 NVMe 优化前后性能对比（吞吐 + 延迟）",
    fontsize=16.5, fontweight="bold", y=0.970, color="#0F172A",
)
fig.text(
    0.5, 0.916,
    "统一测试条件：香山南湖-G (50 MHz, VU37P)  |  fio io_uring，direct=1，Q=1，B=1（单队列单提交）  |  优化前 = 原论文同条件基线",
    ha="center", va="center", fontsize=10.8, color="#334155",
    bbox=dict(boxstyle="round,pad=0.36", facecolor="#F1F5F9", edgecolor="#CBD5E1", linewidth=0.9),
)

handles = [
    Patch(facecolor=C_REM_PRE, edgecolor=C_REM_PRE_EDGE, hatch="///", linewidth=1.0, label="远端·优化前（原论文）"),
    Patch(facecolor=C_REM_POST, edgecolor="#065F46", linewidth=0.9, label="远端·优化后（本文）"),
    Patch(facecolor=C_LOC_PRE, edgecolor=C_LOC_PRE_EDGE, hatch="///", linewidth=1.0, label="本机·优化前（原论文）"),
    Patch(facecolor=C_LOC_POST, edgecolor="#1E3A8A", linewidth=0.9, label="本机·优化后（本文）"),
    Line2D([0], [0], color=C_OB, linestyle="--", linewidth=1.7, label="板载直连（参考基准）"),
]
fig.legend(
    handles=handles, loc="upper center", bbox_to_anchor=(0.5, 0.876),
    ncol=5, frameon=False, handlelength=2.0, columnspacing=1.5,
)

fig.text(
    0.062, 0.016,
    "注：所有数据均来自相同 Q=1、B=1、direct=1 实测 JSON（优化前为原论文 3 轮均值，优化后为本文全量读写实测；虚线为板载直连参考上限）。",
    ha="left", va="center", fontsize=9.0, color="#64748B",
)

for name in ("fig_summary_before_after_qb1_zh",):
    for ext in ("png", "pdf"):
        out_p = OUT_DIR / f"{name}.{ext}"
        fig.savefig(out_p, dpi=300)
        shutil.copy2(out_p, DOC_FIG_DIR / f"{name}.{ext}")
print("SAVED OK:", DOC_FIG_DIR / "fig_summary_before_after_qb1_zh.png")
