"""High-DPI startup/resize smoke with the real Qt desktop and verified assets."""
import argparse
import json
from pathlib import Path
from time import monotonic, sleep
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from human3d.empirical_desktop import EmpiricalWindow, configured_engines

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    window = EmpiricalWindow(configured_engines(args.assets.resolve()), "dpi-smoke",
                             settings=QSettings(str(args.output / "settings.ini"), QSettings.Format.IniFormat),
                             reopen=False, runtime_root=Path(__file__).resolve().parents[1])
    window.show()
    end = monotonic() + 120
    while window.runtime_worker is not None and monotonic() < end:
        app.processEvents()
        sleep(.025)
    assert window.runtime_worker is None
    assert window.runtime_issues["m6"] == []
    window.resize(1200, 780)
    window.diagnostics_toggle.setChecked(True)
    app.processEvents()
    ratio = window.devicePixelRatioF()
    assert ratio >= 1.25, ratio
    assert window.photos.isVisible() and window.preview.isVisible()
    assert window.details.isVisible()
    assert window.photos.width() >= 140 and window.preview.width() >= 220
    assert window.grab().save(str(args.output / "high-dpi.png"))
    report = {"status": "PASS", "scale": ratio, "logical_width": window.width(),
              "logical_height": window.height(), "photo_panel_width": window.photos.width(),
              "viewport_width": window.preview.width(), "platform": app.platformName()}
    (args.output / "high-dpi.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    window.close()
