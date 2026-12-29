#!/usr/bin/env python3
"""Generate publication-grade PNG (300 DPI) + vector PDF figures for SCOPE B3/B4 (EN + ZH)."""
import csv
import json
import re
import shutil
import statistics
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
from matplotlib.lines import Line2D

ROOT = Path("/home/maxiangyu/projects/next/scope-baselines/P5-min-20261226")
PAPER_ROOT = Path("/home/maxiangyu/workspace_tmp/paper-experiment-reproduction-20261124")
OUT_DIR = ROOT / "figures"
DOC_FIG_DIR = Path("/home/maxiangyu/projects/Communication Document/figures_b3b4_20261228")
OUT_DIR.mkdir(parents=True, exist_ok=True)
DOC_FIG_DIR.mkdir(parents=True, exist_ok=True)

# Register Noto Sans CJK SC fonts cleanly
for fpath in [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
]:
    if Path(fpath).is_file():
        fm.fontManager.addfont(fpath)

# Palette (colorblind-safe academic)
C_OB = "#4A5568"       # Paper On-board (slate gray)
C_PREM = "#DC2626"     # Paper Remote / Baseline (crimson)
C_OPT1 = "#D97706"     # Intermediate opt1 (amber)
C_LOC = "#2563EB"      # Optimized Local B3 (royal blue)
C_REM = "#059669"      # Optimized Remote B4 (emerald)
C_NET = "#3B82F6"      # Breakdown: RDMA + Host B
C_BAR = "#F59E0B"      # Breakdown: Host A UC BAR2 copy
C_CTL = "#64748B"      # Breakdown: Host A control


def setup_style(lang: str):
    if lang == "zh":
        plt.rcParams.update({
            "font.family": "sans-serif",
            "font.sans-serif": ["Noto Sans CJK SC", "Noto Sans CJK JP", "Droid Sans Fallback", "DejaVu Sans"],
            "axes.unicode_minus": False,
        })
    else:
        plt.rcParams.update({
            "font.family": "serif",
            "font.serif": ["Linux Libertine O", "Liberation Serif", "DejaVu Serif"],
            "axes.unicode_minus": False,
        })
    plt.rcParams.update({
        "font.size": 10.5,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 10.5,
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
        "legend.fontsize": 9.5,
        "axes.linewidth": 0.85,
        "axes.edgecolor": "#334155",
        "xtick.color": "#1E293B",
        "ytick.color": "#1E293B",
        "text.color": "#0F172A",
        "pdf.fonttype": 3 if lang == "zh" else 42,
        "ps.fonttype": 3 if lang == "zh" else 42,
        "svg.fonttype": "none",
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    })


def style_ax(ax, grid_axis="y"):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis=grid_axis, color="#E2E8F0", linewidth=0.75, linestyle="-")
    ax.set_axisbelow(True)


def read_fio_json(path: Path) -> dict:
    d = json.loads(path.read_text())
    j = d["jobs"][0]
    is_w = j["job options"]["rw"] in ("write", "randwrite")
    sec = j["write"] if is_w else j["read"]
    return {
        "iops": sec["iops"],
        "bw": sec["bw_bytes"] / 1048576.0,
        "lat_mean": sec["lat_ns"]["mean"] / 1e6,
        "lat_p50": sec["lat_ns"]["percentile"].get("50.000000", 0.0) / 1e6,
        "lat_p99": sec["lat_ns"]["percentile"].get("99.000000", 0.0) / 1e6,
        "clat_p50": sec["clat_ns"]["percentile"].get("50.000000", 0.0) / 1e6,
    }


def load_paper_16():
    paper = {}
    with open(PAPER_ROOT / "fio-provenance.csv") as f:
        for r in csv.DictReader(f):
            wl, bs, pl = r["workload"], int(r["bs_bytes"]) // 1024, r["placement"]
            d = json.loads((PAPER_ROOT / r["raw_package_path"]).read_text())
            sec = d["jobs"][0]["read" if wl in ("read", "randread") else "write"]
            paper.setdefault((pl, wl, bs), []).append({
                "val": float(r["value"]),
                "lat_p50": sec["lat_ns"]["percentile"].get("50.000000", 0.0) / 1e6,
            })
    out = {}
    for k, xs in paper.items():
        vals = [x["val"] for x in xs]
        out[k] = {
            "mean": statistics.mean(vals),
            "min": min(vals),
            "max": max(vals),
            "lat_p50": statistics.mean(x["lat_p50"] for x in xs),
        }
    return out


def load_b3b4_suites():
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
    for s in ("local/01-read-seq", "local/02-read-rnd", "local/03-write-seq", "local/04-write-rnd", "local/05-write-conc"):
        loc.update(load_audit(s))

    rem = {}
    w4 = []
    for x in json.loads((base / "remote/03-write-seq/attempts.json").read_text()):
        p = Path(x["run_dir"]) / "write_4k.json"
        if p.is_file():
            w4.append(read_fio_json(p))
    rem["write_4k"] = {
        k: statistics.mean(x[k] for x in w4) for k in ("iops", "bw", "lat_mean", "lat_p50", "lat_p99", "clat_p50")
    }
    for s in (
        "remote/01-read-seq",
        "remote/02-read-rnd",
        "remote/03c-write-seq-r1c-trace",
        "remote/04a-write-rnd-4-16",
        "remote/04b-write-rnd-64-256",
        "remote/05a-write-conc-4k",
        "remote/05b-write-conc-256k",
    ):
        rem.update(load_audit(s))

    rem_pre_r1c = load_audit("remote/03b-write-seq-trace")
    return loc, rem, rem_pre_r1c


def load_evolution_and_concurrency():
    def avg_json(paths):
        ms = [read_fio_json(ROOT / p) for p in paths]
        return {k: statistics.mean(x[k] for x in ms) for k in ("iops", "bw", "lat_mean", "lat_p50", "clat_p50")}

    ev = {
        "loc_m02_psync": avg_json(["runs/batch-20261227-173306/M02.json", "runs/batch-20261227-173420/M02.json"]),
        "b2r_m02_psync": avg_json(["runs/remote-batch-20261227-181625/M02_256k_psync.json", "runs/remote-batch-20261227-182033/M02_256k_psync.json"]),
        "opt1_m02_psync": avg_json(["runs/remote-batch-20261227-193838/M02_256k_psync.json", "runs/remote-batch-20261227-193955/M02_256k_psync.json"]),
        "opt2_m02_psync": avg_json(["runs/remote-batch-20261227-200558/M02_256k_psync.json", "runs/remote-batch-20261227-200715/M02_256k_psync.json"]),
    }

    c4 = {
        "loc": [read_fio_json(ROOT / f"runs/batch-20261227-180341/4k_q{q}b{q}.json") for q in (1, 2, 4, 8)],
        "b2r": [avg_json([f"runs/remote-batch-20261227-183747/4k_q{q}b{q}.json", f"runs/remote-batch-20261227-185730/4k_q{q}b{q}.json"]) for q in (1, 2, 4, 8)],
        "opt1": [read_fio_json(ROOT / f"runs/remote-batch-20261227-195148/4k_q{q}b{q}.json") for q in (1, 2, 4, 8)],
        "opt2": [read_fio_json(ROOT / f"runs/remote-batch-20261227-201235/4k_q{q}b{q}.json") for q in (1, 2, 4, 8)],
    }

    c256 = {
        "loc": [
            avg_json(["runs/batch-20261227-212818/256k_q1b1.json", "runs/batch-20261227-213142/256k_q1b1.json"]),
            avg_json(["runs/batch-20261227-212818/256k_q2b2.json", "runs/batch-20261227-213142/256k_q2b2.json"]),
            avg_json(["runs/batch-20261227-212818/256k_q4b4.json", "runs/batch-20261227-213635/256k_q4b4.json"]),
            read_fio_json(ROOT / "runs/batch-20261227-213635/256k_q8b8.json"),
        ],
        "b2r": [
            read_fio_json(ROOT / "runs/remote-batch-20261227-184844/256k_q1b1.json"),
            read_fio_json(ROOT / "runs/remote-batch-20261227-184844/256k_q2b2.json"),
        ],
        "opt1": [read_fio_json(ROOT / f"runs/remote-batch-20261227-195537/256k_q{q}b{q}.json") for q in (1, 2, 4, 8)],
        "opt2": [read_fio_json(ROOT / f"runs/remote-batch-20261227-201546/256k_q{q}b{q}.json") for q in (1, 2, 4, 8)],
    }
    return ev, c4, c256


def load_write_trace_ms():
    def get_128k(rd_name):
        rd = ROOT / "runs" / rd_name
        A = {}
        with open(rd / "proxy_trace.csv") as f:
            for r in csv.DictReader(f):
                A.setdefault(int(r["request_or_seq"]), {})[r["event"]] = int(r["raw_ns"])
        rids = []
        for ln in (rd / "proxy.log").read_text(errors="replace").splitlines():
            m = re.search(r"SUBMIT.*request=(\d+).*qid=1.*bytes=131072", ln)
            if m:
                rid = int(m.group(1))
                if rid in A:
                    rids.append(rid)

        def p50(k1, k2):
            v = [(A[r][k2] - A[r][k1]) / 1e6 for r in rids if k1 in A[r] and k2 in A[r]]
            return statistics.median(v)

        return {
            "bar_read_ms": p50("remote_sqe", "payload_ready"),
            "net_b_ms": p50("post", "complete"),
            "ctl_ms": p50("payload_ready", "post") + p50("complete", "release"),
        }

    return get_128k("remote-batch-20261227-225257"), get_128k("remote-batch-20261227-230056")


def save_both(fig, stem: str):
    for ext in ("png", "pdf"):
        p1 = OUT_DIR / f"{stem}.{ext}"
        fig.savefig(p1, dpi=300, bbox_inches="tight", pad_inches=0.10)
        shutil.copy2(p1, DOC_FIG_DIR / f"{stem}.{ext}")
    plt.close(fig)
    print(f"Saved {stem}.png + {stem}.pdf")


def plot_fig1(paper, loc, rem, lang="en"):
    setup_style(lang)
    fig, axes = plt.subplots(2, 2, figsize=(11.2, 6.9), sharex=True)
    xs = np.array([0, 1, 2, 3])
    xt = ["4", "16", "64", "256"]
    sizes = [4, 16, 64, 256]

    if lang == "zh":
        titles = [
            "(a) 顺序读带宽 (Sequential Read)",
            "(b) 顺序写带宽 (Sequential Write)",
            "(c) 随机读 IOPS (Random Read)",
            "(d) 随机写 IOPS (Random Write)",
        ]
        ylabels = ["吞吐量 (MiB/s)", "吞吐量 (MiB/s)", "随机读 (IOPS)", "随机写 (IOPS)"]
        xlabel = "块大小 (KiB)"
        leg_labels = [
            "论文基线：板载直连 (On-board)",
            "论文基线：原版 SCOPE 远端 (优化前)",
            "本次优化：SCOPE 本机 (B3 冻结)",
            "本次优化：SCOPE 远端 (B4 冻结, R1–R3+R1c)",
        ]
        footnote = "注：均采用 io_uring、direct=1、Q=1、B=1、offset=1 GiB（50 MHz 香山 + Intel P4510 + 1 GbE iWARP）；B3/B4 全部写测试均含 end_fsync=1 与物理盘读回校验。"
        suptitle = "SCOPE 本机/远端全量读写性能对比原论文基线（4 / 16 / 64 / 256 KiB）"
    else:
        titles = [
            "(a) Sequential Read Bandwidth",
            "(b) Sequential Write Bandwidth",
            "(c) Random Read IOPS",
            "(d) Random Write IOPS",
        ]
        ylabels = ["Throughput (MiB/s)", "Throughput (MiB/s)", "IOPS", "IOPS"]
        xlabel = "Block Size (KiB)"
        leg_labels = [
            "Paper On-board (Direct PCIe)",
            "Paper SCOPE Remote (Before Opt.)",
            "Optimized SCOPE Local (B3)",
            "Optimized SCOPE Remote (B4, R1–R3+R1c)",
        ]
        footnote = "Workload: fio io_uring, direct=1, QD=1, batch=1, offset=1 GiB (50 MHz XiangShan + Intel P4510 + 1 GbE iWARP). B3/B4 writes include end_fsync=1."
        suptitle = "NVMe Read/Write Performance Across Block Sizes vs. Original Paper Baselines"

    panels = [
        (axes[0, 0], "read", "bw", (0, 26.5), [0, 5, 10, 15, 20, 25]),
        (axes[0, 1], "write", "bw", (0, 27.5), [0, 5, 10, 15, 20, 25]),
        (axes[1, 0], "randread", "iops", (0, 210), [0, 50, 100, 150, 200]),
        (axes[1, 1], "randwrite", "iops", (0, 240), [0, 50, 100, 150, 200]),
    ]

    for idx, (ax, wl, metric, ylim, yticks) in enumerate(panels):
        style_ax(ax, "y")
        ob_y = [paper[("On-board", wl, s)]["mean"] for s in sizes]
        pr_y = [paper[("Host-remote", wl, s)]["mean"] for s in sizes]
        lo_y = [loc[f"{wl}_{s}k"][metric] for s in sizes]
        re_y = [rem[f"{wl}_{s}k"][metric] for s in sizes]

        ax.plot(xs, ob_y, color=C_OB, linestyle="--", marker="o", linewidth=1.8, markersize=6.0,
                markerfacecolor="white", markeredgewidth=1.4, zorder=3)
        ax.plot(xs, pr_y, color=C_PREM, linestyle="-.", marker="v", linewidth=1.8, markersize=6.2,
                markerfacecolor="white", markeredgewidth=1.4, zorder=3)
        ax.plot(xs, lo_y, color=C_LOC, linestyle="-", marker="s", linewidth=2.0, markersize=6.0,
                markerfacecolor="white", markeredgewidth=1.5, zorder=4)
        ax.plot(xs, re_y, color=C_REM, linestyle="-", marker="D", linewidth=2.4, markersize=6.5,
                markerfacecolor=C_REM, markeredgecolor="white", markeredgewidth=0.9, zorder=5)

        ax.set_title(titles[idx], pad=8)
        ax.set_ylabel(ylabels[idx])
        ax.set_xticks(xs)
        ax.set_xticklabels(xt)
        ax.set_xlim(-0.22, 3.92)
        ax.set_ylim(*ylim)
        ax.set_yticks(yticks)
        if idx >= 2:
            ax.set_xlabel(xlabel)

        ratio = re_y[3] / pr_y[3]
        pct_ob = re_y[3] / ob_y[3] * 100.0
        ax.annotate(
            "", xy=(3.12, re_y[3]), xytext=(3.12, pr_y[3]),
            arrowprops=dict(arrowstyle="-|>", color=C_REM, lw=1.6, shrinkA=2, shrinkB=2),
        )
        mid_y = 0.5 * (re_y[3] + pr_y[3])
        fmt = "{:.2f}" if metric == "bw" else "{:.1f}"
        ob_tag = "板载" if lang == "zh" else "OB"
        badge_txt = f"{ratio:.2f}×\n{fmt.format(re_y[3])} ({pct_ob:.0f}% {ob_tag})"
        ax.text(
            3.17, mid_y, badge_txt, color="#065F46", fontsize=8.4, fontweight="bold",
            va="center", ha="left", linespacing=1.18,
            bbox=dict(boxstyle="round,pad=0.26", facecolor="#ECFDF5", edgecolor="#6EE7B7", lw=0.85),
        )

        # Clean non-overlapping endpoint labels at x=3
        if idx in (0, 1):
            ax.text(3.0, lo_y[3] + 0.9, fmt.format(lo_y[3]), color=C_LOC, fontsize=8.8, fontweight="bold", ha="center", va="bottom")
            ax.text(3.0, pr_y[3] - 1.0, fmt.format(pr_y[3]), color=C_PREM, fontsize=8.6, fontweight="bold", ha="center", va="top")
            ax.text(2.0, re_y[2] - (ylim[1] * 0.055), fmt.format(re_y[2]), color=C_REM, fontsize=8.1, ha="center", va="top")
        else:
            ax.text(3.05, lo_y[3] + 9.0, fmt.format(lo_y[3]), color=C_LOC, fontsize=8.8, fontweight="bold", ha="left", va="bottom")
            if idx == 3:
                ax.text(2.88, pr_y[3] - 4.0, fmt.format(pr_y[3]), color=C_PREM, fontsize=8.6, fontweight="bold", ha="right", va="top")
            else:
                ax.text(3.0, pr_y[3] - 10.0, fmt.format(pr_y[3]), color=C_PREM, fontsize=8.6, fontweight="bold", ha="center", va="top")

    handles = [
        Line2D([], [], color=C_OB, linestyle="--", marker="o", lw=1.8, ms=6.0, mfc="white", mew=1.4),
        Line2D([], [], color=C_PREM, linestyle="-.", marker="v", lw=1.8, ms=6.2, mfc="white", mew=1.4),
        Line2D([], [], color=C_LOC, linestyle="-", marker="s", lw=2.0, ms=6.0, mfc="white", mew=1.5),
        Line2D([], [], color=C_REM, linestyle="-", marker="D", lw=2.4, ms=6.5, mfc=C_REM, mec="white", mew=0.9),
    ]
    fig.suptitle(suptitle, fontsize=13.0, fontweight="bold", y=0.995)
    fig.legend(handles, leg_labels, loc="upper center", bbox_to_anchor=(0.5, 0.945),
               ncol=2, frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1",
               handlelength=2.8, columnspacing=1.8, borderpad=0.42)
    fig.text(0.5, 0.008, footnote, ha="center", va="bottom", fontsize=8.3, color="#475569")
    fig.subplots_adjust(left=0.075, right=0.975, top=0.805, bottom=0.10, wspace=0.18, hspace=0.30)
    save_both(fig, "fig1_4panel_read_write_sweep" + ("_zh" if lang == "zh" else ""))


def plot_fig2(ev, paper, rem, rem_pre, wtr_pre, wtr_r1c, lang="en"):
    setup_style(lang)
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.4, 5.0), gridspec_kw={"width_ratios": [1.18, 1.15, 1.08]})

    # --- Panel (a): 256 KiB Remote Read & Write Evolution ---
    style_ax(ax1, "y")
    if lang == "zh":
        ax1.set_title("(a) 远端 256 KiB 三代演进（带宽与 P50 延迟）", pad=10)
        ax1.set_ylabel("吞吐量 (MiB/s)")
        xlabels_a = ["读基线\nB2-R", "读一轮\nopt1", "读终版\nopt2", "写原论文\nRemote", "写修复\npre-R1c", "写终版\n+R1c"]
        ref_r_lbl = f"本机 B3 读 ({ev['loc_m02_psync']['bw']:.1f})"
        ref_w_lbl = f"板载写 ({paper[('On-board','write',256)]['mean']:.1f})"
    else:
        ax1.set_title("(a) Remote 256 KiB Evolution (BW & P50 Lat)", pad=10)
        ax1.set_ylabel("Throughput (MiB/s)")
        xlabels_a = ["Read\nB2-R", "Read\nopt1", "Read\nopt2", "Write\nPaper", "Write\npre-R1c", "Write\n+R1c"]
        ref_r_lbl = f"Local B3 Read ({ev['loc_m02_psync']['bw']:.1f})"
        ref_w_lbl = f"On-board Write ({paper[('On-board','write',256)]['mean']:.1f})"

    xa = np.array([0, 1, 2, 3.45, 4.45, 5.45])
    bws = [
        ev["b2r_m02_psync"]["bw"],
        ev["opt1_m02_psync"]["bw"],
        ev["opt2_m02_psync"]["bw"],
        paper[("Host-remote", "write", 256)]["mean"],
        rem_pre["write_256k"]["bw"],
        rem["write_256k"]["bw"],
    ]
    lats = [
        ev["b2r_m02_psync"]["lat_p50"],
        ev["opt1_m02_psync"]["lat_p50"],
        ev["opt2_m02_psync"]["lat_p50"],
        paper[("Host-remote", "write", 256)]["lat_p50"],
        rem_pre["write_256k"]["lat_p50"],
        rem["write_256k"]["lat_p50"],
    ]
    colors_a = [C_PREM, C_OPT1, C_REM, C_PREM, C_OPT1, C_REM]
    bars = ax1.bar(xa, bws, width=0.66, color=colors_a, edgecolor="#1E293B", linewidth=0.65, zorder=3)
    ax1.axvline(2.725, color="#CBD5E1", linestyle=":", linewidth=1.2)
    ax1.plot([-0.45, 2.55], [ev["loc_m02_psync"]["bw"]] * 2, color=C_LOC, linestyle="--", lw=1.3, zorder=4)
    ax1.text(0.55, ev["loc_m02_psync"]["bw"] + 0.55, ref_r_lbl, color=C_LOC, fontsize=8.2, fontweight="bold", ha="center")
    ax1.plot([2.95, 5.95], [paper[("On-board", "write", 256)]["mean"]] * 2, color=C_OB, linestyle="--", lw=1.3, zorder=4)
    ax1.text(4.15, paper[("On-board", "write", 256)]["mean"] + 0.55, ref_w_lbl, color=C_OB, fontsize=8.2, fontweight="bold", ha="center")

    for i, (b, bw, lt) in enumerate(zip(bars, bws, lats)):
        txt = f"{bw:.2f}\n({lt:.1f}ms)"
        yoff = 0.45 if i != 2 else 1.75  # keep opt2 label clearly above Local dashed line
        ax1.text(b.get_x() + b.get_width() / 2, bw + yoff, txt, ha="center", va="bottom",
                 fontsize=7.9, fontweight="bold" if i in (2, 5) else "normal",
                 color="#065F46" if i in (2, 5) else "#1E293B")
    ax1.text(xa[2], bws[2] * 0.50, f"{bws[2]/bws[0]:.2f}×", ha="center", va="center", color="white", fontsize=9.8, fontweight="bold")
    ax1.text(xa[5], bws[5] * 0.50, f"{bws[5]/bws[3]:.2f}×", ha="center", va="center", color="white", fontsize=9.8, fontweight="bold")

    ax1.set_xticks(xa)
    ax1.set_xticklabels(xlabels_a, fontsize=8.5)
    ax1.set_ylim(0, 27.5)
    ax1.set_xlim(-0.55, 6.05)

    # --- Panel (b): Dual-Side Microsecond Path Breakdown (128 KiB Read & Write) ---
    style_ax(ax2, "y")
    if lang == "zh":
        ax2.set_title("(b) 128 KiB 双端微秒路径拆解（零丢样）", pad=10)
        ax2.set_ylabel("单次 128 KiB 耗时 (ms, P50)")
        xlabels_b = ["读\nB2-R", "读\nopt1", "读\nopt2*", "写\npre-R1c", "写\n+R1c"]
        l_net = "RDMA 网络 + Host B 读/写盘"
        l_bar = "Host A UC BAR2 载荷搬运"
        l_ctl = "Host A 控制与发布开销"
        note_b = "*opt2 双128K并网均摊1.38ms"
    else:
        ax2.set_title("(b) 128 KiB Dual-Side Path Breakdown", pad=10)
        ax2.set_ylabel("Per-128 KiB Latency (ms, P50)")
        xlabels_b = ["Read\nB2-R", "Read\nopt1", "Read\nopt2*", "Write\npre-R1c", "Write\n+R1c"]
        l_net = "RDMA Net + Host B NVMe"
        l_bar = "Host A UC BAR2 Copy"
        l_ctl = "Host A Control / Publish"
        note_b = "*opt2 amortized over 2-way overlap"

    xb = np.array([0, 1, 2, 3.35, 4.35])
    net_ms = np.array([13.414, 1.698, 1.382, wtr_pre["net_b_ms"], wtr_r1c["net_b_ms"]])
    bar_ms = np.array([2.143,  4.344, 1.016, wtr_pre["bar_read_ms"], wtr_r1c["bar_read_ms"]])
    ctl_ms = np.array([0.080,  0.040, 0.035, wtr_pre["ctl_ms"], wtr_r1c["ctl_ms"]])

    ax2.bar(xb, net_ms, width=0.62, color=C_NET, edgecolor="#1E293B", lw=0.6, label=l_net, zorder=3)
    ax2.bar(xb, bar_ms, width=0.62, bottom=net_ms, color=C_BAR, edgecolor="#1E293B", lw=0.6, label=l_bar, zorder=3)
    ax2.bar(xb, ctl_ms, width=0.62, bottom=net_ms + bar_ms, color=C_CTL, edgecolor="#1E293B", lw=0.6, label=l_ctl, zorder=3)
    ax2.axvline(2.675, color="#CBD5E1", linestyle=":", linewidth=1.2)

    totals = net_ms + bar_ms + ctl_ms
    for i, (x, tot, nm, bm) in enumerate(zip(xb, totals, net_ms, bar_ms)):
        ax2.text(x, tot + 0.30, f"{tot:.2f} ms", ha="center", va="bottom",
                 fontsize=8.3, fontweight="bold" if i in (2, 4) else "normal",
                 color="#065F46" if i in (2, 4) else "#1E293B")
        if nm >= 1.55:
            ax2.text(x, nm * 0.5, f"{nm:.2f}", ha="center", va="center", color="white", fontsize=8.0, fontweight="bold")
        if bm >= 1.80:
            ax2.text(x, nm + bm * 0.5, f"{bm:.2f}", ha="center", va="center", color="#1E293B", fontsize=8.0, fontweight="bold")

    ax2.set_xticks(xb)
    ax2.set_xticklabels(xlabels_b, fontsize=8.6)
    ax2.set_ylim(0, 18.6)
    ax2.set_xlim(-0.55, 4.95)
    ax2.legend(loc="upper right", frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1", fontsize=8.0)
    ax2.text(0.98, 0.72, note_b, transform=ax2.transAxes, fontsize=7.6, color="#475569", ha="right", va="top")

    # --- Panel (c): Empirical UC BAR2 Bandwidth Calibration ---
    style_ax(ax3, "x")
    if lang == "zh":
        ax3.set_title("(c) Xeon 6248R + VU37P UC BAR2 实测带宽", pad=10)
        ax3.set_xlabel("实测 BAR2 搬运带宽 (MiB/s)")
        ylabs = [
            "写 1B (rep movsb)",
            "写 16B (SSE2)",
            "写 32B (AVX2)",
            "写 64B (AVX-512)",
            "读 单核 32B (AVX2)",
            "读 4核 64B (R1c)",
        ]
    else:
        ax3.set_title("(c) Empirical UC BAR2 Bandwidth", pad=10)
        ax3.set_xlabel("Measured BAR2 Copy Bandwidth (MiB/s)")
        ylabs = [
            "Wr 1B (rep movsb)",
            "Wr 16B (SSE2)",
            "Wr 32B (AVX2)",
            "Wr 64B (AVX-512)",
            "Rd 1C 32B (AVX2)",
            "Rd 4C 64B (R1c)",
        ]

    yc = np.array([5.3, 4.3, 3.3, 2.3, 1.0, 0.0])
    vals_c = [
        6.2, 29.0, 58.0, 123.0,
        (131072 / 1048576.0) / (wtr_pre["bar_read_ms"] / 1000.0),
        (131072 / 1048576.0) / (wtr_r1c["bar_read_ms"] / 1000.0),
    ]
    cols_c = ["#EF4444", "#F59E0B", "#3B82F6", C_REM, "#F59E0B", C_REM]
    bars_c = ax3.barh(yc, vals_c, height=0.64, color=cols_c, edgecolor="#1E293B", lw=0.65, zorder=3)
    ax3.axhline(1.65, color="#94A3B8", linestyle="--", lw=1.0)

    tags = ["", "", "", " (19.8×)", "", f" ({vals_c[5]/vals_c[4]:.2f}×)"]
    for b, v, tg in zip(bars_c, vals_c, tags):
        ax3.text(v + 2.5, b.get_y() + b.get_height() / 2, f"{v:.1f}{tg}",
                 va="center", ha="left", fontsize=8.5,
                 fontweight="bold" if tg else "normal",
                 color="#065F46" if tg else "#1E293B")

    ax3.set_yticks(yc)
    ax3.set_yticklabels(ylabs, fontsize=8.8)
    ax3.set_xlim(0, 185)
    ax3.set_ylim(-0.6, 5.95)

    suptitle = ("远端 RDMA 三代演进、微秒级归因与 UC BAR2 带宽机制" if lang == "zh"
                else "Remote RDMA Optimization Evolution, Microsecond Path Breakdown, and UC BAR2 Scaling")
    fig.suptitle(suptitle, fontsize=13.0, fontweight="bold", y=0.995)
    fig.subplots_adjust(left=0.055, right=0.985, top=0.835, bottom=0.14, wspace=0.35)
    save_both(fig, "fig2_evolution_and_uc_bar2_breakdown" + ("_zh" if lang == "zh" else ""))


def plot_fig3(c4, c256, loc, rem, lang="en"):
    setup_style(lang)
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.4, 5.0), gridspec_kw={"width_ratios": [1.05, 1.05, 1.22]})
    xs = np.array([0, 1, 2, 3])
    qt = ["q1b1", "q2b2", "q4b4", "q8b8"]

    # --- Panel (a): 4 KiB RandRead Batch Scaling ---
    style_ax(ax1, "y")
    if lang == "zh":
        ax1.set_title("(a) 4 KiB 随机读并发扩展 (B = Q)", pad=10)
        ax1.set_ylabel("随机读吞吐 (IOPS)")
        ax1.set_xlabel("队列深度 / 批量 (QD / batch)")
        l_loc, l_o2, l_o1, l_b2 = "本机冻结 B3", "远端终版 B4 (8路并发)", "远端一轮 opt1 (单在途)", "远端基线 B2-R (单在途)"
    else:
        ax1.set_title("(a) 4 KiB Random Read Scaling (B = Q)", pad=10)
        ax1.set_ylabel("Random Read (IOPS)")
        ax1.set_xlabel("Queue Depth / Batch (Q / B)")
        l_loc, l_o2, l_o1, l_b2 = "Local B3", "Remote B4 (8-way)", "Remote opt1 (inflight=1)", "Remote B2-R (Baseline)"

    y_loc4 = [x["iops"] for x in c4["loc"]]
    y_o24 = [x["iops"] for x in c4["opt2"]]
    y_o14 = [x["iops"] for x in c4["opt1"]]
    y_b24 = [x["iops"] for x in c4["b2r"]]

    ax1.plot(xs, y_loc4, color=C_LOC, ls="-", marker="s", lw=2.1, ms=6.2, mfc="white", mew=1.5, label=l_loc, zorder=4)
    ax1.plot(xs, y_o24, color=C_REM, ls="-", marker="D", lw=2.4, ms=6.6, mfc=C_REM, mec="white", mew=0.9, label=l_o2, zorder=5)
    ax1.plot(xs, y_o14, color=C_OPT1, ls="--", marker="^", lw=1.7, ms=5.8, mfc="white", mew=1.3, label=l_o1, zorder=3)
    ax1.plot(xs, y_b24, color=C_PREM, ls="-.", marker="v", lw=1.7, ms=5.8, mfc="white", mew=1.3, label=l_b2, zorder=3)

    ax1.annotate("", xy=(3.12, y_o24[3]), xytext=(3.12, y_b24[3]),
                 arrowprops=dict(arrowstyle="-|>", color=C_REM, lw=1.5))
    ax1.text(3.16, 0.5 * (y_o24[3] + y_b24[3]) + 6, f"+40.5%\n{y_o24[3]:.0f} ({y_o24[3]/y_loc4[3]*100:.1f}%)",
             color="#065F46", fontsize=8.3, fontweight="bold", va="center", ha="left", linespacing=1.18,
             bbox=dict(boxstyle="round,pad=0.24", fc="#ECFDF5", ec="#6EE7B7", lw=0.85))
    ax1.text(3.0, y_loc4[3] + 18, f"{y_loc4[3]:.0f}", color=C_LOC, fontsize=8.8, fontweight="bold", ha="center")
    ax1.text(3.0, y_b24[3] - 28, f"{y_b24[3]:.0f}", color=C_PREM, fontsize=8.5, fontweight="bold", ha="center", va="top")
    ax1.text(2.0, y_b24[2] - 28, "119* (RTO)", color=C_PREM, fontsize=7.6, ha="center")

    ax1.set_xticks(xs)
    ax1.set_xticklabels(qt)
    ax1.set_xlim(-0.22, 4.10)
    ax1.set_ylim(0, 650)
    ax1.legend(loc="upper left", frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1", fontsize=8.0)

    # --- Panel (b): 256 KiB SeqRead Batch Scaling (Strictly Matched B = Q) ---
    style_ax(ax2, "y")
    if lang == "zh":
        ax2.set_title("(b) 256 KiB 顺序读并发扩展（严格同 B=Q）", pad=10)
        ax2.set_ylabel("顺序读带宽 (MiB/s)")
        ax2.set_xlabel("队列深度 / 批量 (QD / batch)")
        hang_txt = "B2-R q4b4 卡住"
        tie_txt = "与本机打平\n(25.3 vs 24.8)"
    else:
        ax2.set_title("(b) 256 KiB Seq Read Scaling (Matched B=Q)", pad=10)
        ax2.set_ylabel("Sequential Read (MiB/s)")
        ax2.set_xlabel("Queue Depth / Batch (Q / B)")
        hang_txt = "B2-R q4b4 hang"
        tie_txt = "Matches Local\n(25.3 vs 24.8)"

    y_loc256 = [x["bw"] for x in c256["loc"]]
    y_o2256 = [x["bw"] for x in c256["opt2"]]
    y_o1256 = [x["bw"] for x in c256["opt1"]]
    y_b2256 = [x["bw"] for x in c256["b2r"]]

    ax2.plot(xs, y_loc256, color=C_LOC, ls="-", marker="s", lw=2.1, ms=6.2, mfc="white", mew=1.5, zorder=4)
    ax2.plot(xs, y_o2256, color=C_REM, ls="-", marker="D", lw=2.4, ms=6.6, mfc=C_REM, mec="white", mew=0.9, zorder=5)
    ax2.plot(xs, y_o1256, color=C_OPT1, ls="--", marker="^", lw=1.7, ms=5.8, mfc="white", mew=1.3, zorder=3)
    ax2.plot(xs[:2], y_b2256, color=C_PREM, ls="-.", marker="v", lw=1.7, ms=5.8, mfc="white", mew=1.3, zorder=3)
    ax2.scatter([2], [6.97], marker="x", color=C_PREM, s=55, linewidths=1.8, zorder=4)
    ax2.text(2.0, 4.4, hang_txt, color=C_PREM, fontsize=7.8, ha="center")

    ax2.annotate(tie_txt, xy=(2.0, y_o2256[2]), xytext=(2.48, 28.0),
                 fontsize=8.1, fontweight="bold", color="#065F46", ha="center",
                 bbox=dict(boxstyle="round,pad=0.22", fc="#ECFDF5", ec="#6EE7B7", lw=0.8),
                 arrowprops=dict(arrowstyle="->", color=C_REM, lw=1.2))
    ax2.text(3.08, y_o2256[3] + 0.5, f"{y_o2256[3]:.1f}", color=C_REM, fontsize=8.5, fontweight="bold", ha="left")
    ax2.text(3.08, y_loc256[3] - 0.8, f"{y_loc256[3]:.1f}", color=C_LOC, fontsize=8.5, fontweight="bold", ha="left")
    ax2.text(3.08, y_o1256[3], f"{y_o1256[3]:.1f}", color=C_OPT1, fontsize=8.3, ha="left", va="center")
    ax2.text(1.0, y_b2256[1] + 1.0, f"{y_b2256[1]:.2f}", color=C_PREM, fontsize=8.3, ha="center")

    ax2.set_xticks(xs)
    ax2.set_xticklabels(qt)
    ax2.set_xlim(-0.22, 3.55)
    ax2.set_ylim(0, 32.0)

    # --- Panel (c): Write Concurrency + Per-I/O Flush (% of Local B3 + exact values) ---
    style_ax(ax3, "y")
    if lang == "zh":
        ax3.set_title("(c) 逐次 Flush 与并发写（远端 vs 本机）", pad=10)
        ax3.set_ylabel("远端相对本机 B3 保持率 (%)")
        xlabs_c = ["4K 写+fsync\n(psync)", "4K 随机写\n(q8b8)", "256K 顺序写\n(q2b2)", "256K 顺序写\n(q4b4)"]
        l_ref = "本机冻结 B3 = 100%"
    else:
        ax3.set_title("(c) Per-IO Flush & Write Concurrency", pad=10)
        ax3.set_ylabel("Remote Retention vs. Local B3 (%)")
        xlabs_c = ["4K Write\n+fsync=1", "4K RandWr\nq8b8", "256K Wr\nq2b2", "256K Wr\nq4b4"]
        l_ref = "Local B3 Baseline = 100%"

    items = [
        ("flush_4k_psync", "iops", "IOPS"),
        ("4k_w_q8b8", "iops", "IOPS"),
        ("256k_w_q2b2", "bw", "MiB/s"),
        ("256k_w_q4b4", "bw", "MiB/s"),
    ]
    xc = np.arange(len(items))
    pcts = [rem[k][m] / loc[k][m] * 100.0 for k, m, _ in items]
    bars_w = ax3.bar(xc, pcts, width=0.66, color=C_REM, edgecolor="#1E293B", lw=0.7, zorder=3)
    ax3.axhline(100.0, color=C_LOC, linestyle="--", lw=1.5, zorder=4)
    ax3.text(3.46, 102.5, l_ref, color=C_LOC, fontsize=8.3, fontweight="bold", ha="right")

    for i, (b, pct, (k, m, u)) in enumerate(zip(bars_w, pcts, items)):
        rv, lv = rem[k][m], loc[k][m]
        rl, ll = rem[k]["lat_p50"], loc[k]["lat_p50"]
        ax3.text(b.get_x() + b.get_width() / 2, pct + 2.2, f"{pct:.1f}%", ha="center", va="bottom",
                 fontsize=9.2, fontweight="bold", color="#065F46")
        val_txt = (f"R: {rv:.0f}\nL: {lv:.0f}\n{u}\n{rl:.1f}/{ll:.1f}ms" if m == "iops"
                   else f"R: {rv:.1f}\nL: {lv:.1f}\n{u}\n{rl:.1f}/{ll:.1f}ms")
        ax3.text(b.get_x() + b.get_width() / 2, pct * 0.48, val_txt, ha="center", va="center",
                 fontsize=7.2, color="white", fontweight="bold", linespacing=1.22)

    ax3.set_xticks(xc)
    ax3.set_xticklabels(xlabs_c, fontsize=8.5)
    ax3.set_ylim(0, 118)
    ax3.set_xlim(-0.55, 3.55)

    suptitle = ("本机 (B3) vs 远端 (B4) 同口径并发扩展与逐次 Flush 对比" if lang == "zh"
                else "Local (B3) vs. Remote (B4) Concurrency Scaling and Per-I/O Flush Performance")
    fig.suptitle(suptitle, fontsize=13.0, fontweight="bold", y=0.995)
    fig.subplots_adjust(left=0.055, right=0.985, top=0.835, bottom=0.14, wspace=0.25)
    save_both(fig, "fig3_concurrency_and_flush_scaling" + ("_zh" if lang == "zh" else ""))


def main():
    paper = load_paper_16()
    loc, rem, rem_pre = load_b3b4_suites()
    ev, c4, c256 = load_evolution_and_concurrency()
    wtr_pre, wtr_r1c = load_write_trace_ms()
    for lang in ("en", "zh"):
        plot_fig1(paper, loc, rem, lang=lang)
        plot_fig2(ev, paper, rem, rem_pre, wtr_pre, wtr_r1c, lang=lang)
        plot_fig3(c4, c256, loc, rem, lang=lang)
    print("ALL 6 FIGURE SETS (EN + ZH, PNG + PDF) GENERATED SUCCESSFULLY!")


if __name__ == "__main__":
    main()
