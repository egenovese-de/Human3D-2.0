"""Identical workload and measurement code for M7, prior M7.1 and optimized M7.1."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter, sleep


def session(args):
    # Only the imported application changes. The harness, fixtures, interpreter,
    # event pumping, timer and scenario order are identical for all revisions.
    sys.path.insert(0, str(args.source.resolve() / "src"))
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication
    from human3d.empirical_desktop import EmpiricalWindow, configured_engines
    from verify_runtime_assets import peak_process_rss_bytes
    args.output.mkdir(parents=True)
    app = QApplication([])
    started = perf_counter()
    settings = QSettings(str(args.output / "settings.ini"), QSettings.Format.IniFormat)
    window = EmpiricalWindow(configured_engines(args.assets.resolve()), args.revision,
                             settings=settings, reopen=False)
    window.show()
    app.processEvents()
    while getattr(window, "runtime_worker", None) is not None:
        app.processEvents()
        sleep(.025)
        if perf_counter() - started > 120:
            raise RuntimeError("Readiness timeout")
    startup = perf_counter() - started
    window.attach(args.output / "project", create=True)
    window.ingest([args.fixtures / "front.png"])
    rows = []
    def attempt(name):
        before = perf_counter()
        ticks = [before]
        timer = QTimer()
        timer.setInterval(100)
        timer.timeout.connect(lambda: ticks.append(perf_counter()))
        timer.start()
        assert window.actions["Generate 3D"].isEnabled()
        window.actions["Generate 3D"].trigger()
        while window.worker is not None:
            app.processEvents()
            sleep(.025)
            if perf_counter() - before > 600:
                window.cancel()
                raise RuntimeError("Timed out: " + name)
        app.processEvents()
        after = perf_counter()
        timer.stop()
        ticks.append(after)
        result = window.service.results(include_failures=True)[0]
        meta = result.metadata
        assert meta["status"] == "complete", meta
        assert window.active_result.id == result.id
        row = {"scenario": name, "seconds": after - before,
               "worker_seconds": meta["duration_seconds"],
               "max_gui_gap_seconds": max(b-a for a,b in zip(ticks,ticks[1:])),
               "gui_ticks": len(ticks)-2, "peak_rss_bytes": peak_process_rss_bytes(),
               "stages": meta["diagnostics"]["stages"],
               "silhouette_iou": meta["diagnostics"]["metrics"].get("silhouette_iou", {}),
               "viewport": window.viewport_metrics() if hasattr(window,"viewport_metrics") else None}
        rows.append(row)
        print(args.revision[:12], name, round(row["seconds"], 3), flush=True)
        return result
    attempt("A single frontal")
    window.ingest([args.fixtures / "side.png", args.fixtures / "threequarter.png"])
    window.photos.setCurrentRow(2)
    multi = attempt("A multiple")
    window.photos.setCurrentRow(0)
    cached = attempt("A cached target")
    assert cached.metadata["canonical_id"] == multi.metadata["canonical_id"]
    window.engine.setCurrentIndex(window.engine.findData("geometry"))
    native = attempt("B multiple")
    window.photos.setCurrentRow(2)
    changed = attempt("B cached target")
    assert changed.metadata["canonical_id"] == native.metadata["canonical_id"]
    window.close()
    (args.output / "profile.json").write_text(json.dumps({"revision":args.revision,
        "startup_seconds":startup,"platform":app.platformName(),"scenarios":rows}, indent=2)+"\n",encoding="utf-8")


def summarize(profiles):
    groups = {}
    for p in profiles:
        groups.setdefault(p["label"], []).append(p)
    if set(groups) != {"m7","prior","optimized"} or any(len(v)!=2 for v in groups.values()):
        raise ValueError("Need two counterbalanced sessions per revision")
    names = [s["scenario"] for s in groups["m7"][0]["scenarios"]]
    for profile in profiles:
        if [s["scenario"] for s in profile["scenarios"]] != names:
            raise ValueError("Scenario mismatch")
    rows = []
    for i,name in enumerate(names):
        row = {"scenario":name}
        for label, sessions in groups.items():
            data = [p["scenarios"][i] for p in sessions]
            row[label] = {"seconds":statistics.median(s["seconds"] for s in data),
                          "worker_seconds":statistics.median(s["worker_seconds"] for s in data),
                          "samples":[s["seconds"] for s in data],
                          "max_gui_gap_seconds":max(s["max_gui_gap_seconds"] for s in data),
                          "peak_rss_bytes":max(s["peak_rss_bytes"] for s in data)}
        a,b,c = (row[k]["seconds"] for k in ("m7","prior","optimized"))
        row["delta_vs_m7_percent"] = 100*(c/a-1)
        row["delta_vs_prior_percent"] = 100*(c/b-1)
        # Engineering acceptance proposal, not a user-specified SLA.
        # Short cases have an absolute one-second allowance.
        allowance = max(1., a * (.15 if "cached" in name else .10))
        row["within_proposed_budget"] = c <= a + allowance
        rows.append(row)
    return {"scope":"Two sessions per revision, reverse-order counterbalanced on each runner; identical harness; not a physical workstation or statistical guarantee.",
            "order":[p["label"] for p in profiles],
            "performance_gate":"PASS" if all(r["within_proposed_budget"] for r in rows) else "OPEN",
            "budget":"Proposed: <=10% or 1s for full reconstruction; <=15% or 1s for cached target (larger allowance).",
            "scenarios":rows}


def orchestrate(args):
    args.output.mkdir(parents=True, exist_ok=True)
    configs = {"m7":(args.baseline,"2a91df9f8dcab0279981e90a2a77c7ce7976bea9"),
               "prior":(args.prior,"40a47ab9c9d2d4aa5001b9f3ffbcba5505ae8c87"),
               "optimized":(args.source,args.revision)}
    order = ["m7","prior","optimized","optimized","prior","m7"]
    if os.name != "nt":
        order = ["optimized","prior","m7","m7","prior","optimized"]
    profiles = []
    for index,label in enumerate(order):
        source,revision = configs[label]
        dest = args.output / f"{index+1}-{label}"
        subprocess.run([sys.executable,str(Path(__file__).resolve()),"--session",
            "--source",str(source.resolve()),"--revision",revision,"--assets",str(args.assets.resolve()),
            "--fixtures",str(args.fixtures.resolve()),"--output",str(dest.resolve())],check=True)
        profile = json.loads((dest/"profile.json").read_text(encoding="utf-8"))
        profile["label"] = label
        profiles.append(profile)
    report = summarize(profiles)
    (args.output/"comparison.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report,indent=2),flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session",action="store_true")
    for key in ("source","baseline","prior","assets","fixtures","output"):
        parser.add_argument("--"+key,type=Path,required=key not in ("baseline","prior"))
    parser.add_argument("--revision",required=True)
    args=parser.parse_args()
    session(args) if args.session else orchestrate(args)
