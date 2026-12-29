"""Rebuild the 133 tables from local frozen fio JSON and verified TCP runs."""
import csv
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/reports"
HIST = ROOT.parent / "next/scope-baselines/P5-min-20261226/runs"
PAPER = Path.home() / "workspace_tmp/paper-experiment-reproduction-20261124/fio-provenance.csv"
SPEC = json.loads(Path(__file__).with_name("tcp_fio.json").read_text())
OUT = ROOT / "build/tcp-fpga"


def read(path):
    return json.loads(path.read_text())


def metric(path, workload, group, case, status, cpu=None):
    job = read(path)["jobs"][0]
    d = job["write" if "write" in workload else "read"]
    if job["error"] or not d["total_ios"] or not d["lat_ns"]["mean"]:
        raise ValueError(path)
    return dict(group=group, case=case, source=path.parent.name + "/" + path.name,
                batch=status, count=d["total_ios"], runtime_ms=d["runtime"],
                MiB_s=d["bw_bytes"] / 1048576, iops=d["iops"],
                mean_ms=d["lat_ns"]["mean"] / 1e6,
                p50_ms=d["lat_ns"]["percentile"]["50.000000"] / 1e6,
                p99_ms=d["lat_ns"]["percentile"]["99.000000"] / 1e6,
                sync_count=job.get("sync", {}).get("total_ios", 0),
                **{k: (cpu or {}).get(k, "") for k in ("a_s", "b_s", "a_cpu_pct", "b_cpu_pct")})


def records():
    with PAPER.open() as fp:
        paper = [j for j in csv.DictReader(fp) if j["placement"] == "On-board"]
    for j in paper:
        name = f"{j['workload']}_{int(j['bs_bytes']) // 1024}k"
        yield metric(Path(j["raw_json"]), j["workload"], "board", name, "paper")
    sources = {
        "B3": "221559 222310 222444 222629 222806 180341 212818 213635",
        "B4": "223010 223332 223914 224116 224319 230056 230259 230754 230907 231021 201235 201546",
    }
    wanted = {j["name"] for jobs in SPEC.values() for j in jobs}
    for group, stamps in sources.items():
        for stamp in stamps.split():
            folder = HIST / (("remote-" if group == "B4" else "") + "batch-20261227-" + stamp)
            result = read(folder / "result.json")
            for j in result["batch_results"]:
                name = j["name"]
                if name not in wanted:
                    continue
                yield metric(folder / (name + ".json"), j["rw"], group, name, result["status"])
    for group, jobs in SPEC.items():
        for marker in sorted(OUT.glob(group + "-*/PASS")):
            folder = marker.parent
            result = read(folder / "result.json")
            assert result["clean_release"] and result["guest_poweroff_confirmed"]
            assert read(folder / "spec.json")["jobs"] == jobs
            for j in result["batch_results"]:
                name = j["name"]
                yield metric(folder / (name + ".json"), j["rw"], "TCP", name, "ok", j)


def table(rows):
    for group, jobs in SPEC.items():
        for job in jobs:
            name = job["name"]
            cells = [name, str(job["number_ios"])]
            for target in ("board", "B3", "B4", "TCP"):
                data = [r for r in rows if r["group"] == target and r["case"] == name]
                if not data:
                    if target in ("B3", "B4") or (target == "board" and group in ("reads", "writes", "writes_seq", "writes_rnd_a", "writes_rnd_b")):
                        raise ValueError((target, name))
                    cells.append("—")
                    continue
                cells.append(" / ".join(f"{statistics.mean(r[k] for r in data):.3f}"
                                        for k in ("MiB_s", "mean_ms")))
            yield "| " + " | ".join(cells) + " |"


if __name__ == "__main__":
    rows = list(records())
    with (DOC / "133_fio_summary.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print("\n".join(table(rows)))
