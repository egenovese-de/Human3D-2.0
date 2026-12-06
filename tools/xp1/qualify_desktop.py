"""Exercise the actual Hybrid action, result inspection, reuse and export."""
import argparse
import json
from pathlib import Path
from time import perf_counter, sleep
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog

from human3d.empirical_desktop import EmpiricalWindow, configured_engines
from human3d.hybrid.engine import ENGINE_ID
from human3d.runtime_feedback import ResourceSampler
from human3d.xp.backend import LocalPIFuHD

from benchmark import import_reference


def qualify(runtime, xp, target, out, revision, archive_case):
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    provider = LocalPIFuHD(xp)
    settings = QSettings(str(out / "state.ini"), QSettings.Format.IniFormat)
    window = EmpiricalWindow(configured_engines(runtime), revision, settings=settings, reopen=False,
                             runtime_root=Path(__file__).resolve().parents[2], xp_backend=provider)
    window.show()
    sampler = ResourceSampler()
    peak = 0

    def wait(predicate, maximum=600):
        nonlocal peak
        deadline = perf_counter() + maximum
        while not predicate():
            app.processEvents()
            _, rss, _ = sampler.sample()
            peak = max(peak, rss or 0)
            sleep(.025)
            if perf_counter() > deadline:
                raise TimeoutError("Desktop Hybrid qualification timed out.")
        app.processEvents()

    wait(lambda: window.runtime_worker is None)
    window.attach(out / "project", create=True)
    window.ingest([target])
    if archive_case is not None:
        import_reference(archive_case, window.service.session, provider)
        window.update_actions()
    observed = []

    for attempt in range(2 if archive_case is None else 1):
        assert window.actions["Generate Hybrid"].isEnabled(), window.runtime_issues
        start = perf_counter()
        window.actions["Generate Hybrid"].trigger()
        assert window.worker
        wait(lambda: window.worker is None)
        result = window.active_result
        assert result is not None, window.diagnostics.toPlainText()
        assert result.metadata["request"]["engine"] == ENGINE_ID
        assert result.metadata["diagnostics"]["metrics"]["xp_reused"] == (attempt > 0 or archive_case is not None)
        assert window.canvas.isVisible() and window.actions["Export 3D"].isEnabled()
        assert window.actions["Generate 3D"].isEnabled()
        observed.append({"seconds": perf_counter() - start, "metadata": result.metadata})
    for name in ("Initial MakeHuman", "Native Fit", "Registered XP", "Canonical", "Target Pose"):
        window.pose.setCurrentText(name)
        app.processEvents()
        assert window.pose.currentText() == name
        assert window.grab().save(str(out / ("hybrid-" + name.lower().replace(" ", "-") + ".png")))
    for name in ("Canonical", "Target Pose"):
        window.pose.setCurrentText(name)
        file = out / ("target.usd" if name == "Target Pose" else "canonical.usd")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(file), "")):
            window.actions["Export 3D"].trigger()
        wait(lambda: window.export_worker is None)
        assert file.is_file()
    (out / "hybrid-qualification.json").write_text(json.dumps({"attempts": observed, "app_rss_peak_bytes": peak,
                                                               "revision": revision}, indent=2))
    window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("xp", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("revision")
    parser.add_argument("--archive-case", type=Path)
    args = parser.parse_args()
    qualify(args.runtime.resolve(), args.xp.resolve(), args.target.resolve(), args.out.resolve(), args.revision,
            args.archive_case.resolve() if args.archive_case else None)
