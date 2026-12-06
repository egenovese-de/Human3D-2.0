"""Exercise real XP inference, reopen, inspection, export and cancellation through Qt."""
import argparse
import json
from pathlib import Path
from time import perf_counter, sleep
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from human3d.empirical_desktop import EmpiricalWindow, configured_engines
from human3d.xp.backend import LocalPIFuHD


def qualify(assets, xp, target, out, revision):
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    backend = LocalPIFuHD(xp)
    settings = QSettings(str(out / "state.ini"), QSettings.Format.IniFormat)
    window = EmpiricalWindow(configured_engines(assets), revision, settings=settings, reopen=False, xp_backend=backend)
    window.show()
    assert window.isVisible()
    QTest.qWaitForWindowExposed(window, 5000)

    def wait(predicate, maximum=300):
        deadline = perf_counter() + maximum
        while not predicate():
            app.processEvents()
            sleep(.02)
            if perf_counter() > deadline:
                raise TimeoutError("Desktop qualification timed out.")
        app.processEvents()

    wait(lambda: window.runtime_worker is None)
    window.attach(out / "private-project", create=True)
    blank = out / "blank.png"
    Image.new("RGB", (192, 256), "white").save(blank)
    window.ingest([blank, target])
    item = next(window.photos.item(i) for i in range(window.photos.count())
                if window.photos.item(i).text().splitlines()[0] == target.name)
    QTest.mouseClick(window.photos.viewport(), Qt.MouseButton.LeftButton, pos=window.photos.visualItemRect(item).center())
    assert window.actions["Generate XP"].isEnabled()
    times = [perf_counter()]
    timer = QTimer()
    timer.setInterval(100)
    timer.timeout.connect(lambda: times.append(perf_counter()))
    timer.start()
    start = perf_counter()
    window.actions["Generate XP"].trigger()
    assert window.xp_worker is not None
    stages = []
    window.xp_worker.progress.connect(stages.append)
    wait(lambda: window.xp_worker is None)
    timer.stop()
    times.append(perf_counter())
    result = window.active_result
    assert result is not None, window.status.text() + "\n" + window.diagnostics.toPlainText()
    assert window.canvas is not None and window.canvas.isVisible()
    assert len(result.metadata["request"]["photos"]["photos"]) == 1
    assert result.metadata["request"]["photos"]["photos"][0]["name"] == target.name
    assert not window.service.results()
    assert window.actions["Generate 3D"].isEnabled()
    profile = {"revision": revision, "backend": backend.label, "qt": app.platformName(),
               "progress": stages, "duration_seconds": perf_counter() - start,
               "viewport_publication_seconds": window.xp_viewport_seconds,
               "gui_timer_ticks": len(times) - 2, "max_gui_timer_gap_seconds": max(b-a for a, b in zip(times, times[1:])),
               "result": result.metadata}
    assert result.metadata["diagnostics"]["backend"]["process_peak_rss_bytes"] > 0
    assert profile["viewport_publication_seconds"] >= 0
    window.compare_toggle.setChecked(True)
    for view in range(4):
        window.orbit.setCurrentIndex(view)
        app.processEvents()
        assert window.grab().save(str(out / f"xp-view-{view}.png"))
    window.style.setCurrentText("Wireframe")
    app.processEvents()
    assert window.grab().save(str(out / "xp-wireframe.png"))
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out / "xp-export.obj"), "")):
        window.actions["Export 3D"].trigger()
    wait(lambda: window.export_worker is None)
    assert (out / "xp-export.obj").is_file()
    window.attach(out / "private-project")
    assert window.active_result.id == result.id
    window.actions["Generate XP"].trigger()
    wait(lambda: window.progress_detail.text() == "Initializing models")
    start_cancel = perf_counter()
    window.actions["Cancel"].trigger()
    wait(lambda: window.xp_worker is None)
    profile["cancel_seconds"] = perf_counter() - start_cancel
    assert window.status.text() == "XP cancelled."
    assert [entry.id for entry in window.xp_service.results()] == [result.id]
    assert not list(window.xp_service.results_directory.glob(".attempt-*"))
    (out / "xp-desktop.json").write_text(json.dumps(profile, indent=2), encoding="utf-8")
    window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    qualify(args.assets.resolve(), args.runtime.resolve(), args.target.resolve(), args.output.resolve(), args.revision)
