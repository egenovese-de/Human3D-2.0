"""PySide6 workspace for empirical reconstruction and inspection."""
import argparse
from contextlib import ExitStack
from dataclasses import replace
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from subprocess import DEVNULL, SubprocessError, check_output
from threading import Event
from traceback import format_exc
from runpy import run_path
from time import monotonic

import numpy as np
from PIL import Image, ImageOps
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QBuffer, QIODevice, QSettings, QSize, QStandardPaths, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QProgressBar, QSlider, QSplitter, QStyle, QToolBar, QVBoxLayout, QWidget,
)

from . import __version__
from .body_preview import MeshCanvas
from .garments import CATEGORIES
from .originals import OriginalStore
from .reconstruction import BASELINE, M6Engine, ReconstructionService, exportable, sha_file
from .session import Session
from .process_resources import ProcessTreeSampler
from .runtime_feedback import State, inspect_runtime, result_matches, writable_project, explain_failure, processing_activity
from .hybrid.engine import ENGINE_ID as HYBRID
from .regional_xp.desktop_engine import ENGINE_ID as REGIONAL_XP
from .regional_xp.xp_asset_engine import ENGINE_ID as EXPERIMENTAL_XP, LEGACY_STAGE_NAMES as XP_ASSET_LEGACY_STAGES
from .thumbnails import thumbnail
from .urp.pipeline import URPService
from .urp.geometry import ObjectiveSettings
from .urp.publication import export_urp
from .xp.backend import LocalPIFuHD
from .xp.highpoly import ENGINE_ID as HIGHPOLY, RAW as RAW_HIGHPOLY, HighPolyService
from .xp.highpoly_canvas import HighPolyCanvas
from .xp.highpoly_mesh import export as export_highpoly, mapped_mesh
from .xp.highpoly_settings import GRIDS, HighPolySettings
from .xp.postxp_application import PostXPConfiguration
from .xp.postxp_controls import edit_highpoly, edit_postxp
from .xp.postxp_supermesh import PostXPService
from .xp.postxp_artifacts import entries_for
from .xp.service import ENGINE_ID as XP, XPService, export_obj, verified as verified_xp


ENGINE_NAMES = {HIGHPOLY: "Experimental XP · HighPoly", EXPERIMENTAL_XP: "Experimental XP · Procedural surface and rig", REGIONAL_XP: "Experimental · M8-R sparse XP transfer", HYBRID: "Hybrid · XP volumetric transfer", BASELINE: "Engine A · M6 Baseline", "geometry": "Engine B · Geometry-driven experimental"}


class Worker(QThread):
    progress = Signal(object)
    successful = Signal(object)
    unsuccessful = Signal(object)

    def __init__(self, service, request):
        super().__init__()
        self.service, self.request = service, request
        self.cancel = Event()

    def run(self):
        try:
            result = self.service.generate(self.request, self.cancel, self.progress.emit)
        except Exception as error:
            self.unsuccessful.emit((type(error).__name__, str(error), format_exc()))
        else:
            self.successful.emit(result)


class ExportWorker(QThread):
    successful = Signal(str)
    unsuccessful = Signal(object)

    def __init__(self, operation, success_message):
        super().__init__()
        self.operation, self.success_message = operation, success_message

    def run(self):
        try:
            self.operation()
        except Exception as error:
            self.unsuccessful.emit((type(error).__name__, str(error), format_exc()))
        else:
            self.successful.emit(self.success_message)


class RuntimeWorker(QThread):
    progress = Signal(str)
    report = Signal(object)
    failed = Signal(str)

    def __init__(self, assets, root, repair=False, experimental=True):
        super().__init__()
        self.assets, self.root, self.repair, self.experimental = assets, root, repair, experimental
        self.cancel = Event()

    def run(self):
        try:
            if self.repair:
                provision = run_path(str(self.root / "tools" / "provision_m7_assets.py"))["provision"]
                provision(self.assets, experimental=self.experimental, notify=self.progress.emit, cancel=self.cancel.is_set)
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            try:
                self.report.emit(inspect_runtime(self.assets, self.root))
            except Exception as error:
                self.report.emit({"m6": [str(error)], "geometry": [str(error)]})


class Comparison(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(160, 200)
        self.photo, self.overlay, self.opacity = QPixmap(), QPixmap(), .65

    def set_images(self, photo, overlay):
        self.photo, self.overlay = photo, overlay
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#18222c"))
        if not self.photo.isNull():
            size = self.photo.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            frame = self.rect()
            frame.setSize(size)
            frame.moveCenter(self.rect().center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(frame, self.photo)
            if not self.overlay.isNull():
                painter.setOpacity(self.opacity)
                painter.drawPixmap(frame, self.overlay)

    def set_opacity(self, value):
        self.opacity = value / 100
        self.update()


class EmpiricalWindow(QMainWindow):
    def __init__(self, engines, revision, *, settings=None, reopen=True, runtime_root=None, xp_backend=None):
        super().__init__()
        self.engines, self.revision = dict(engines), revision
        self.settings = settings if settings is not None else QSettings("Human3D", "Empirical Desktop")
        self.service = None
        self.worker = None
        self.runtime_worker = None
        self.close_after_runtime = False
        self.export_worker = None
        self.xp_worker = None
        self.xp_service = None
        self.highpoly_service = None
        self.urp_native_store = None
        self.xp_viewport_seconds = None
        self.xp_steps = []
        self.xp_started = 0.
        self.hybrid_stages = {}
        self.hybrid_normal = None
        self.xp_rig_segments = None
        self.live_fit = ""
        self.runtime_failure = None
        self.runtime_issues = None
        self.runtime_assets = None
        self.runtime_root = runtime_root
        baseline = engines.get(BASELINE)
        if isinstance(baseline, M6Engine):
            self.runtime_assets = baseline.assets.parent.resolve()
            self.runtime_root = Path(runtime_root).resolve() if runtime_root else self.runtime_assets.parents[1]
        else:
            self.runtime_issues = {key: [] for key in engines}  # Explicitly injected test engines
        xp_root = os.environ.get("HUMAN3D_XP_HOME")
        xp_root = Path(xp_root) if xp_root else Path(self.runtime_root or Path.cwd()) / "local-data" / "xp"
        self.xp_backend = xp_backend if xp_backend is not None else LocalPIFuHD(xp_root.resolve())
        self.state = State.INITIALIZING if self.runtime_assets else State.READY
        self.stage_started = self.last_event = self.last_checkpoint = 0.0
        self.completed_stages = []
        self.planned_stages = ()
        self.passed_milestones = set()
        self.stage_starts = {}
        self.photo_units = None
        self.last_cpu = None
        self.warning_count = 0
        self.last_tick = 0.0
        self.viewport_profile = {"requests": 0, "renders": 0, "cache_hits": 0, "render_seconds": 0.0}
        self.photo_progress = {}
        self.current_attempt = None
        self.latest_success = None
        self.resource_sampler = ProcessTreeSampler()
        self.active_result = None
        self.canvas = None
        self.photo_icons = {}
        self.stage = ""
        self.started = 0
        self.setWindowTitle(f"Human3D · Empirical Desktop {__version__}")
        self.setAcceptDrops(True)
        self.resize(1110, 730)
        self.setMinimumSize(760, 480)
        workspace = QWidget()
        self.setCentralWidget(workspace)
        page = QVBoxLayout(workspace)
        page.setContentsMargins(12, 12, 12, 8)
        page.setSpacing(8)
        self.setStyleSheet('QToolBar {spacing:8px;padding:6px;} QListWidget::item {padding:6px;} QProgressBar {min-height:14px;}')
        toolbar = QToolBar("Project")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        actions = [
            ("New Project", self.new_project), ("Open Project", self.open_project),
            ("Import Photos", self.import_dialog),
            ("Generate HighPoly", self.generate_highpoly), ("Experimental postXP", self.generate_postxp),
            ("Generate Unified 3D", self.generate_unified),
            ("Cancel", self.cancel), ("Export 3D", self.export_dialog),
        ]
        self.actions = {}
        icons = {
            "New Project": QStyle.StandardPixmap.SP_FileIcon,
            "Open Project": QStyle.StandardPixmap.SP_DialogOpenButton,
            "Import Photos": QStyle.StandardPixmap.SP_FileDialogDetailedView,
            "Generate HighPoly": QStyle.StandardPixmap.SP_MediaPlay,
            "Experimental postXP": QStyle.StandardPixmap.SP_MediaPlay,
            "Generate Unified 3D": QStyle.StandardPixmap.SP_MediaPlay,
            "Cancel": QStyle.StandardPixmap.SP_MediaStop,
            "Export 3D": QStyle.StandardPixmap.SP_DialogSaveButton,
        }
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for text, handler in actions:
            action = toolbar.addAction(self.style().standardIcon(icons[text]), text)
            action.triggered.connect(handler)
            self.actions[text] = action
        primary = toolbar.widgetForAction(self.actions["Generate Unified 3D"])
        primary.setObjectName("generateUnified")
        primary.setStyleSheet(
            "QToolButton#generateUnified:enabled {background:#1769ad;color:white;padding:6px 9px;border-radius:3px;}"
            "QToolButton#generateUnified:hover {background:#105685;}"
        )

        split = QSplitter()
        page.addWidget(split, 1)
        references = QWidget()
        references.setMinimumWidth(140)
        refs_layout = QVBoxLayout(references)
        heading = QLabel("REFERENCE PHOTOGRAPHS")
        heading.setStyleSheet("font-weight:600")
        refs_layout.addWidget(heading)
        self.photos = QListWidget()
        self.photos.setIconSize(QSize(60, 75))
        self.photos.currentItemChanged.connect(self.target_changed)
        refs_layout.addWidget(self.photos)
        self.remove = QPushButton("Remove Selected Photo")
        self.remove.clicked.connect(self.remove_photo)
        refs_layout.addWidget(self.remove)
        split.addWidget(references)

        inspection = QWidget()
        inspect = QVBoxLayout(inspection)
        self.results = QComboBox()
        self.results.currentIndexChanged.connect(self.show_result)
        inspect.addWidget(self.results)
        self.artifact_panel = QWidget()
        artifact_layout = QGridLayout(self.artifact_panel)
        artifact_layout.setContentsMargins(0, 0, 0, 0)
        self.artifact_photo, self.artifact_region, self.artifact_stage = (QComboBox() for _ in range(3))
        self.artifact_rows = []
        for column, (name, combo) in enumerate((
                ("Source photograph", self.artifact_photo), ("Anatomical region", self.artifact_region),
                ("Processing stage", self.artifact_stage))):
            combo.setAccessibleName(name)
            artifact_layout.addWidget(QLabel(name), 0, column)
            artifact_layout.addWidget(combo, 1, column)
        self.artifact_photo.currentIndexChanged.connect(lambda _: self.artifact_changed(0))
        self.artifact_region.currentIndexChanged.connect(lambda _: self.artifact_changed(1))
        self.artifact_stage.currentIndexChanged.connect(lambda _: self.artifact_changed(2))
        inspect.addWidget(self.artifact_panel)
        self.artifact_panel.hide()
        self.result_label = QLabel("No reconstruction selected")
        self.result_label.setWordWrap(True)
        self.result_label.setStyleSheet("font-weight:600")
        inspect.addWidget(self.result_label)
        self.summary_label = QLabel("Select photographs to begin.")
        self.summary_label.setWordWrap(True)
        inspect.addWidget(self.summary_label)
        self.export_status = QLabel("Export: no validated asset")
        self.export_status.setWordWrap(True)
        inspect.addWidget(self.export_status)
        self.execution_label = QLabel("")
        self.execution_label.setWordWrap(True)
        inspect.addWidget(self.execution_label)
        controls = QHBoxLayout()
        self.pose = QComboBox()
        self.pose.setMinimumContentsLength(11)
        self.pose.currentIndexChanged.connect(self.update_preview)
        controls.addWidget(self.pose)
        self.style = QComboBox()
        self.style.addItems(("Clay", "Wireframe"))
        self.style.currentTextChanged.connect(self.update_preview)
        controls.addWidget(self.style)
        self.orbit = QComboBox()
        self.orbit.addItems(("Front", "Side", "Rear", "Three-quarter"))
        self.orbit.currentIndexChanged.connect(self.set_orbit)
        controls.addWidget(self.orbit)
        reset = QPushButton("Reset View")
        reset.clicked.connect(lambda: self.set_orbit(self.orbit.currentIndex()))
        controls.addWidget(reset)
        controls.addStretch()
        inspect.addLayout(controls)
        controls = QHBoxLayout()
        self.layers = QCheckBox("Garment layer")
        self.layers.setChecked(True)
        self.layers.toggled.connect(self.update_preview)
        controls.addWidget(self.layers)
        self.compare_toggle = QCheckBox("Compare Photo")
        self.compare_toggle.toggled.connect(self.toggle_comparison)
        controls.addWidget(self.compare_toggle)
        self.geometry_inspector = QPushButton("Geometry Inspector")
        self.geometry_inspector.setEnabled(False)
        self.geometry_inspector.clicked.connect(self.open_geometry_inspector)
        controls.addWidget(self.geometry_inspector)
        controls.addStretch()
        inspect.addLayout(controls)

        viewport_split = QSplitter()
        viewport_split.setChildrenCollapsible(False)
        inspect.addWidget(viewport_split, 1)
        self.preview = QWidget()
        self.preview_layout = QVBoxLayout(self.preview)
        self.preview_layout.setContentsMargins(0, 0, 0, 0)
        self.placeholder = QLabel("Import photos to generate a 3D reconstruction.")
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setStyleSheet("background:#18222c;color:#d4e0ea;padding:14px")
        self.preview_layout.addWidget(self.placeholder, 1)
        viewport_split.addWidget(self.preview)

        self.comparison_panel = QWidget()
        compare_layout = QVBoxLayout(self.comparison_panel)
        self.comparison = Comparison()
        compare_layout.addWidget(self.comparison, 1)
        self.compare_label = QLabel()
        self.compare_label.setWordWrap(True)
        compare_layout.addWidget(self.compare_label)
        opacity = QSlider(Qt.Orientation.Horizontal)
        opacity.setRange(0, 100)
        opacity.setValue(65)
        opacity.setAccessibleName("Overlay opacity")
        opacity.valueChanged.connect(self.comparison.set_opacity)
        compare_layout.addWidget(QLabel("Overlay opacity"))
        compare_layout.addWidget(opacity)
        viewport_split.addWidget(self.comparison_panel)
        viewport_split.setStretchFactor(0, 2)
        viewport_split.setStretchFactor(1, 1)
        self.comparison_panel.hide()
        split.addWidget(inspection)
        split.setSizes([235, 875])
        split.setStretchFactor(1, 1)

        progress_box = QFrame()
        progress_layout = QVBoxLayout(progress_box)
        self.progress_heading = QLabel("Reconstruction progress")
        self.progress_heading.setStyleSheet("font-weight:600")
        progress_layout.addWidget(self.progress_heading)
        self.overall_progress = QProgressBar()
        self.overall_progress.setRange(0, 0)
        self.overall_progress.setTextVisible(False)
        self.overall_progress.setAccessibleName("Overall reconstruction progress")
        progress_layout.addWidget(self.overall_progress)
        self.stage_progress = QProgressBar()
        self.stage_progress.setRange(0, 0)
        self.stage_progress.setAccessibleName("Current stage progress")
        progress_layout.addWidget(self.stage_progress)
        self.progress_detail = QLabel()
        self.progress_detail.setWordWrap(True)
        progress_layout.addWidget(self.progress_detail)
        self.stage_history = QLabel()
        self.stage_history.setWordWrap(True)
        progress_layout.addWidget(self.stage_history)
        self.progress_box = progress_box
        page.addWidget(progress_box)
        progress_box.hide()

        status_row = QHBoxLayout()
        self.status = QLabel("Ready")
        self.status.setWordWrap(True)
        status_row.addWidget(self.status, 1)
        self.readiness_label = QLabel("Checking runtime")
        self.state_label = QLabel(self.state.value)
        self.resources = QLabel()
        self.resources.setToolTip("Application and live child processes. CPU 100% is one logical core. RAM sums working sets. Peak is the highest sampled sum during this run.")
        bottom = self.statusBar()
        bottom.addWidget(self.state_label)
        bottom.addPermanentWidget(self.readiness_label)
        bottom.addPermanentWidget(self.resources)
        self.xp_label = QLabel()
        status_row.addWidget(self.xp_label)
        self.setup_button = QPushButton("Setup / Repair")
        self.setup_button.clicked.connect(lambda: self.start_runtime_check(repair=True))
        status_row.addWidget(self.setup_button)
        self.diagnostics_toggle = QPushButton("Diagnostics & Settings")
        self.diagnostics_toggle.setCheckable(True)
        status_row.addWidget(self.diagnostics_toggle)
        page.addLayout(status_row)
        self.details = QFrame()
        detail_layout = QVBoxLayout(self.details)
        settings_row = QGridLayout()
        self.engine = QComboBox()
        for engine in engines:
            self.engine.addItem(ENGINE_NAMES.get(engine, engine), engine)
        requested = self.engine.findData(self.settings.value("engine", BASELINE))
        self.engine.setCurrentIndex(max(requested, 0))
        self.engine.currentIndexChanged.connect(self.settings_changed)
        self.engine.hide()
        self.garment = QComboBox()
        self.garment.addItem("Body only", None)
        for category in CATEGORIES:
            self.garment.addItem(category.capitalize(), category)
        self.garment.setCurrentIndex(max(self.garment.findData(self.settings.value("garment", "")), 0))
        self.garment.currentIndexChanged.connect(self.settings_changed)
        self.garment.hide()
        self.calibration = None
        self.calibration_button = QPushButton("Calibration Manifest")
        self.calibration_button.clicked.connect(self.choose_calibration)
        self.calibration_button.hide()
        settings_row.setColumnStretch(1, 1)
        self.evidence_button = QPushButton("Export Evidence")
        self.evidence_button.clicked.connect(self.evidence_dialog)
        settings_row.addWidget(self.evidence_button, 1, 2)
        self.history_export_button = QPushButton("Export historical asset…")
        self.history_export_button.clicked.connect(lambda: self.export_dialog(historical=True))
        settings_row.addWidget(self.history_export_button, 1, 3)
        self.highpoly_grid = QComboBox()
        for grid in GRIDS:
            self.highpoly_grid.addItem(str(grid), grid)
        index = self.highpoly_grid.findData(self.settings.value("highpoly/grid", 1024, type=int))
        self.highpoly_grid.setCurrentIndex(index if index >= 0 else GRIDS.index(1024))
        self.highpoly_grid.currentIndexChanged.connect(
            lambda: self.settings.setValue("highpoly/grid", self.highpoly_grid.currentData()))
        self.highpoly_options = QPushButton("HighPoly options…")
        self.highpoly_options.clicked.connect(self.configure_highpoly)
        settings_row.addWidget(QLabel("HighPoly grid"), 2, 0)
        settings_row.addWidget(self.highpoly_grid, 2, 1)
        settings_row.addWidget(self.highpoly_options, 2, 2)
        self.postxp_options = QPushButton("postXP options…")
        self.postxp_options.clicked.connect(self.configure_postxp)
        settings_row.addWidget(self.postxp_options, 2, 3)
        self.urp_device = QComboBox()
        for device in ("AUTO", "CPU", "GPU"):
            self.urp_device.addItem(device, device)
        self.urp_device.setCurrentIndex(max(0, self.urp_device.findData(self.settings.value("urp/device", "AUTO"))))
        self.urp_device.currentIndexChanged.connect(
            lambda: self.settings.setValue("urp/device", self.urp_device.currentData()))
        self.urp_device.setToolTip("AUTO selects CUDA when available in the URP model interpreter. Explicit GPU requires CUDA. CUDA inference is not yet hardware-qualified.")
        self.urp_grid = QComboBox()
        for grid in GRIDS:
            self.urp_grid.addItem(str(grid), grid)
        index = self.urp_grid.findData(self.settings.value("urp/grid", 1024, type=int))
        self.urp_grid.setCurrentIndex(index if index >= 0 else GRIDS.index(1024))
        self.urp_grid.currentIndexChanged.connect(
            lambda: self.settings.setValue("urp/grid", self.urp_grid.currentData()))
        settings_row.addWidget(QLabel("URP device"), 3, 0)
        settings_row.addWidget(self.urp_device, 3, 1)
        settings_row.addWidget(QLabel("URP native grid"), 3, 2)
        settings_row.addWidget(self.urp_grid, 3, 3)
        detail_layout.addLayout(settings_row)
        detail_layout.addWidget(QLabel("Technical diagnostics and stage timings"))
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(156)
        detail_layout.addWidget(self.diagnostics)
        page.addWidget(self.details)
        self.details.hide()
        self.diagnostics_toggle.toggled.connect(self.details.setVisible)

        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick)
        self.monitor_clock = QTimer(self)
        self.monitor_clock.setInterval(2000)
        self.monitor_clock.timeout.connect(self.sample_resources)
        self.monitor_clock.start()
        self.update_actions()
        previous = self.settings.value("last_project", "") if reopen else ""
        if previous and (Path(previous) / "project.json").exists():
            self.guard(lambda: self.attach(previous))

    def start_runtime_check(self, repair=False):
        if self.runtime_assets is None or self.runtime_worker is not None or self.busy():
            return
        self.runtime_failure = None
        self.runtime_issues = None
        self.state = State.INITIALIZING
        self.status.setText("Provisioning verified runtime assets…" if repair else "Checking runtime assets…")
        self.runtime_worker = RuntimeWorker(self.runtime_assets, self.runtime_root, repair,
                                            self.engine.currentData() == "geometry")
        self.runtime_worker.progress.connect(self.runtime_progress)
        self.runtime_worker.failed.connect(self.runtime_error)
        self.runtime_worker.report.connect(self.receive_readiness)
        self.runtime_worker.finished.connect(self.runtime_finished)
        self.update_actions()
        self.runtime_worker.start()

    def runtime_progress(self, message):
        if self.runtime_worker is not None and not self.runtime_worker.cancel.is_set():
            self.status.setText(message)

    def runtime_error(self, message):
        self.runtime_failure = message
        self.diagnostics.appendPlainText(message)
        self.status.setText("Setup cancelled or failed. Existing project data is unchanged. Retry Setup / Repair.")

    def receive_readiness(self, issues):
        self.runtime_issues = issues
        if hasattr(self.engines.get("geometry"), "basis"):
            self.engines["geometry"].basis = None

    def runtime_finished(self):
        self.runtime_worker.wait()
        self.runtime_worker.deleteLater()
        self.runtime_worker = None
        self.update_actions()
        if self.close_after_runtime and not self.busy():
            self.close()
            return
        issues = (self.runtime_issues or {}).get(self.engine.currentData(), [])
        if issues:
            self.diagnostics.appendPlainText("\n".join(issues))
        if self.busy():
            return
        if issues:
            if self.xp_backend.availability() is None:
                self.status.setText("Local XP runtime ready.")
            else:
                self.status.setText("Required runtime resources are missing or invalid. Use Setup / Repair.")
        elif self.runtime_failure:
            self.state = State.READY
            self.status.setText("Setup interrupted; selected engine resources verified. Retry repair if needed.")
        else:
            self.status.setText("Runtime verified. Ready to generate when photos are selected.")
        self.state_label.setText(self.state.value)

    def repairing_runtime(self):
        return self.runtime_worker is not None and self.runtime_worker.repair

    def busy(self):
        return self.repairing_runtime() or any(
            worker is not None for worker in (self.worker, self.export_worker, self.xp_worker))

    def sample_resources(self):
        cpu, rss, peak, workers = self.resource_sampler.sample()
        self.last_cpu = cpu
        mib = lambda value: "unavailable" if value is None else f"{value / 1048576:.0f} MiB"
        percent = "unavailable" if cpu is None else f"{cpu:.0f}%"
        scope = "App + workers" if workers is None else f"App + {workers} workers"
        self.resources.setText(f"{scope} · CPU {percent} · RAM {mib(rss)} · Peak sampled {mib(peak)}")
        if self.xp_worker is not None:
            self.progress_heading.setText(f"Reconstruction · {monotonic() - self.xp_started:.0f} s")

    def viewport_metrics(self):
        profile = self.viewport_profile.copy()
        if self.canvas is not None:
            for key, value in self.canvas.paint_stats.items():
                profile[key] += value
        return profile

    def retire_canvas(self):
        if self.canvas is not None:
            for key, value in self.canvas.paint_stats.items():
                self.viewport_profile[key] += value
            if isinstance(self.canvas, HighPolyCanvas):
                self.canvas.stop_render()
            self.canvas.hide()
            self.preview_layout.removeWidget(self.canvas)
            self.canvas.deleteLater()
            self.canvas = None

    def clear_view(self, label):
        self.active_result = None
        self.retire_canvas()
        self.placeholder.setText(label)
        self.placeholder.show()
        self.result_label.setText(label)
        self.summary_label.setText("Provisional geometry is not exportable." if self.state == State.PROCESSING else "")

    def update_photo_state(self, photo_id, state, message=""):
        if self.photo_progress.get(photo_id) == (state, message):
            return
        self.photo_progress[photo_id] = (state, message)
        for index in range(self.photos.count()):
            item = self.photos.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == photo_id:
                base = item.data(Qt.ItemDataRole.UserRole + 1)
                suffix = " · Warning" if state == "Included in reconstruction" and message else ""
                item.setText(f"{base}\n{state}{suffix}")
                item.setToolTip(message or state)
                break

    def guard(self, operation):
        try:
            return operation()
        except (OSError, ValueError, RuntimeError) as error:
            self.status.setText("Operation failed. Existing project data is unchanged. See Diagnostics & Settings for details.")
            self.diagnostics.appendPlainText(str(error))

    def attach(self, directory, *, create=False):
        if self.busy():
            raise RuntimeError("Wait for the active operation to stop.")
        session = Session(Path(directory).resolve(), create=create)
        self.service = ReconstructionService(session, self.engines, self.revision)
        self.xp_service = XPService(session.store.directory, self.xp_backend, self.revision)
        local_pose = getattr(self.xp_backend, "root", session.store.directory) / "pose.task"
        pose = local_pose if local_pose.is_file() else self.runtime_assets / "pose.task" if self.runtime_assets else None
        self.highpoly_service = HighPolyService(session.store.directory, self.xp_backend, self.revision, pose_model=pose)
        self.urp_native_store = URPService.from_highpoly(self.highpoly_service).native
        project_id = session.store.load().id
        self.calibration = self.settings.value("calibration/" + project_id, "") or None
        for control, key in ((self.engine, "engine"), (self.garment, "garment")):
            value = self.settings.value(f"{key}/{project_id}", self.settings.value(key, ""))
            control.blockSignals(True)
            control.setCurrentIndex(max(control.findData(value), 0))
            control.blockSignals(False)
        self.calibration_button.setText("Manifest Loaded" if self.calibration else "Calibration Manifest")
        self.state = State.READY
        self.photo_icons.clear()
        self.photo_progress.clear()
        self.current_attempt = None
        self.latest_success = None
        self.settings.setValue("last_project", str(session.store.directory))
        self.execution_label.clear()
        self.refresh_photos()
        self.refresh_results()
        self.status.setText(f"Project · {session.store.directory.name}")

    def new_project(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose an empty project folder")
        if directory:
            self.guard(lambda: self.attach(directory, create=True))

    def open_project(self):
        file, _ = QFileDialog.getOpenFileName(self, "Open project.json", "", "Human3D project (project.json)")
        if file:
            self.guard(lambda: self.attach(Path(file).parent))

    def import_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Import photographs", "",
                                                "Photographs (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp);;All files (*)")
        if paths:
            self.guard(lambda: self.ingest(paths))

    def ingest(self, paths):
        if self.busy():
            raise RuntimeError("Wait for the reconstruction to stop before importing.")
        if self.service is None:
            from datetime import datetime
            from uuid import uuid4
            root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))
            self.attach(root / "Human3D" / f"Project-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:5]}", create=True)
        results = self.service.session.ingest(paths)
        self.refresh_photos()
        accepted = sum(item.status == "accepted" for item in results)
        duplicates = sum(item.status == "duplicate" for item in results)
        errors = [f"{item.name} — use a readable JPEG, PNG, WebP, TIFF or BMP"
                  for item in results if item.status == "rejected"]
        self.status.setText(f"{accepted} imported · {duplicates} duplicates" + (" · " + " · ".join(errors) if errors else ""))
        self.update_actions()
        return results

    def dragEnterEvent(self, event):
        if not self.busy() and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths and not self.busy():
            self.guard(lambda: self.ingest(paths))
            event.acceptProposedAction()

    def refresh_photos(self):
        session = self.service.session
        project = session.store.load()
        originals = OriginalStore(session.store.directory)
        self.photos.blockSignals(True)
        try:
            self.photos.clear()
            for photo in project.photos.photos:
                target = photo.id == project.photos.target
                if photo.digest not in self.photo_icons:
                    try:
                        image = QPixmap()
                        image.loadFromData(thumbnail(originals, photo.digest, 160))
                        self.photo_icons[photo.digest] = QIcon(image)
                    except (OSError, ValueError):
                        self.photo_icons[photo.digest] = QIcon()
                item = QListWidgetItem(self.photo_icons[photo.digest], photo.name + ("\nTARGET" if target else ""))
                item.setData(Qt.ItemDataRole.UserRole, photo.id)
                item.setData(Qt.ItemDataRole.UserRole + 1, item.text())
                self.photos.addItem(item)
                if target:
                    self.photos.setCurrentItem(item)
        finally:
            self.photos.blockSignals(False)
        self.update_actions()

    def target_changed(self, current, previous):
        if current is None:
            return
        if self.busy():
            self.photos.blockSignals(True)
            self.photos.setCurrentItem(previous)
            self.photos.blockSignals(False)
            return
        photo_id = current.data(Qt.ItemDataRole.UserRole)
        self.guard(lambda: self.service.session.select_target(photo_id))
        self.refresh_photos()
        self.status.setText("Target selected. Choose HighPoly or Experimental postXP.")

    def remove_photo(self):
        item = self.photos.currentItem()
        if item is None or self.busy():
            return
        self.guard(lambda: self.service.session.remove_photo(item.data(Qt.ItemDataRole.UserRole)))
        self.refresh_photos()
        self.status.setText("Photo removed. Previous reconstructions remain available.")

    def choose_calibration(self):
        if self.calibration:
            self.calibration = None
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Load G4 calibrated views", "", "JSON manifest (*.json)")
            self.calibration = path or None
        if self.service is not None:
            self.settings.setValue("calibration/" + self.service.session.store.load().id, self.calibration or "")
        self.calibration_button.setText("Manifest Loaded" if self.calibration else "Calibration Manifest")
        self.calibration_button.setToolTip(self.calibration or "Optional Engine B calibrated reference input. Click to load or clear.")
        self.update_actions()

    def settings_changed(self):
        self.settings.setValue("engine", self.engine.currentData())
        self.settings.setValue("garment", self.garment.currentData() or "")
        if self.service is not None:
            project_id = self.service.session.store.load().id
            self.settings.setValue("engine/" + project_id, self.engine.currentData())
            self.settings.setValue("garment/" + project_id, self.garment.currentData() or "")
        self.update_actions()

    def update_actions(self):
        ready = not self.busy()
        writable = (self.service is None or writable_project(self.service.session.store.directory)) if ready else True
        xp_issue = self.xp_backend.availability()
        self.readiness_label.setText("Project not writable" if not writable else
                                     "XP setup required for uncached models" if xp_issue else "XP runtime ready")
        self.readiness_label.setToolTip(xp_issue or "")
        self.state_label.setText(self.state.value)
        self.setup_button.hide()
        for text in ("New Project", "Open Project", "Import Photos"):
            self.actions[text].setEnabled(ready)
        self.xp_label.setText(f"XP · {self.xp_backend.label}" + (" · Setup required" if xp_issue else " · Ready"))
        self.xp_label.setToolTip(xp_issue or "HighPoly uses the selected photograph. postXP can use supporting photos.")
        xp_asset = self.actions["Generate HighPoly"]
        xp_asset.setEnabled(ready and writable and self.highpoly_service is not None
                            and self.photos.currentItem() is not None
                            and (xp_issue is None or any(result.metadata["stage"] == RAW_HIGHPOLY
                                                         for result in self.highpoly_service.results())))
        xp_asset.setToolTip("Generate staged HighPoly geometry from the selected photograph."
                            if xp_asset.isEnabled() else "Requires a selected photograph and the local XP runtime.")
        postxp = self.actions["Experimental postXP"]
        postxp.setEnabled(ready and writable and self.highpoly_service is not None
                          and self.photos.currentItem() is not None)
        postxp.setToolTip("Reconstruct and fuse regional surfaces in the selected target pose.")
        unified = self.actions["Generate Unified 3D"]
        unified.setEnabled(ready and writable and self.urp_native_store is not None
                           and self.photos.currentItem() is not None)
        unified.setToolTip("Experimental URP: native, photographic and independent anatomical evidence in one reconstruction objective.")
        self.urp_device.setEnabled(ready)
        self.urp_grid.setEnabled(ready)
        self.postxp_options.setEnabled(ready)
        self.highpoly_grid.setEnabled(ready)
        self.highpoly_options.setEnabled(ready)
        busy_worker = self.xp_worker or self.worker or (self.runtime_worker if self.repairing_runtime() else None)
        self.actions["Cancel"].setEnabled(busy_worker is not None and not busy_worker.cancel.is_set())
        current = False
        xp_selected = self.active_result is not None and self.active_result.metadata["request"]["engine"] == XP
        highpoly_selected = (self.active_result is not None and
                             self.active_result.metadata["request"]["engine"] == HIGHPOLY)
        self.geometry_inspector.setEnabled(ready and highpoly_selected)
        if xp_selected or highpoly_selected:
            current = True
        elif self.active_result is not None and self.service is not None:
            active_engine = self.active_result.metadata["request"]["engine"]
            is_hybrid = active_engine in (HYBRID, REGIONAL_XP, EXPERIMENTAL_XP)
            project = self.service.session.store.load()
            current = result_matches(self.active_result, project,
                                     active_engine if is_hybrid else self.engine.currentData(),
                                     None if is_hybrid else self.garment.currentData(),
                                     None if is_hybrid else self.calibration)
            if active_engine == REGIONAL_XP and self.active_result.metadata["status"] == "cancelled":
                photos = self.active_result.metadata["request"]["photos"]
                current = (project.id == self.active_result.metadata["request"]["project_id"]
                           and json.loads(json.dumps(asdict(project.photos))) == photos)
            if is_hybrid and isinstance(self.pose.currentData(), str):
                current = False
            revision = self.active_result.metadata["request"].get("application_revision", "unknown")
            current = (current and self.latest_success == self.active_result.id
                       and self.current_attempt in (None, self.active_result.id) and revision == self.revision)
            label = "Current result" if current else "Historical / outdated result"
            self.result_label.setText(f"{label} · {self.active_result.id[:12]} · Source {revision[:12]}")
            self.result_label.setToolTip(f"Result: {self.active_result.id}\nApplication revision: {revision}")
        may_export_stage = (highpoly_selected and self.export_worker is None
                            and self.worker is None and not self.repairing_runtime())
        self.actions["Export 3D"].setEnabled((ready and current) or may_export_stage)
        self.actions["Export 3D"].setToolTip("Export the current validated representation" if current else "Generate a current result first. Historical export is available in advanced settings.")
        self.history_export_button.setEnabled(ready and self.active_result is not None and not current
                                             and not isinstance(self.pose.currentData(), str))
        self.export_status.setText("Export: selected HighPoly stage available" if may_export_stage else
                                   "Export: validated XP OBJ available" if ready and xp_selected else
                                   "Export: current validated asset available" if ready and current else
                                   "Export: historical asset only (advanced settings)" if ready and self.active_result else
                                   "Export: unavailable during active work" if not ready else "Export: no validated asset")
        self.evidence_button.setEnabled(ready and self.results.count() > 0 and self.results.currentData() is not None)
        self.photos.setEnabled(ready or self.worker is not None)
        self.remove.setEnabled(ready and self.photos.currentItem() is not None)
        self.engine.setEnabled(ready)
        self.calibration_button.setEnabled(ready and self.service is not None and self.engine.currentData() == "geometry")
        self.garment.setEnabled(ready)
        self.results.setEnabled(ready or (self.xp_worker is not None
                                          and isinstance(self.xp_worker.service, (HighPolyService, PostXPService, URPService))))

    def start_xp_worker(self, service):
        photos = self.service.session.store.load().photos
        target = next((photo for photo in photos.photos if photo.id == photos.target), None)
        if target is None:
            return
        self.execution_label.clear()
        self.status.setToolTip("")
        postxp = isinstance(service, PostXPService)
        urp = isinstance(service, URPService)
        if postxp or urp:
            service = replace(service, supporting=tuple(photo for photo in photos.photos if photo.id != target.id and (not urp or photo.included)))
        self.xp_started = monotonic()
        self.xp_steps.clear()
        self.resource_sampler.reset()
        self.progress_heading.setText("Unified reconstruction" if urp else
                                      "Experimental postXP" if postxp else "XP reconstruction progress")
        self.progress_detail.setText(f"Preparing {target.name}")
        self.overall_progress.setRange(0, 0)
        self.stage_progress.hide()
        self.stage_history.clear()
        self.progress_box.show()
        self.state = State.PROCESSING
        self.xp_viewport_seconds = None
        self.xp_worker = Worker(service, target)
        self.xp_worker.progress.connect(self.xp_progress)
        self.xp_worker.successful.connect(self.xp_success)
        self.xp_worker.unsuccessful.connect(self.xp_failure)
        self.xp_worker.finished.connect(self.xp_finished)
        self.status.setText("Running Unified Reconstruction…" if urp else
                            "Running Experimental postXP…" if postxp else f"Running XP · {self.xp_backend.label}…")
        self.state_label.setText(self.state.value)
        self.update_actions()
        self.xp_worker.start()

    def xp_progress(self, stage):
        from .xp.age_solver import SolverProgress
        if isinstance(stage, SolverProgress):
            if self.xp_worker is None or self.xp_worker.cancel.is_set():
                return
            self.stage_progress.show()
            self.stage_progress.setRange(0, 1000)
            self.stage_progress.setValue(round(stage.convergence*10))
            self.stage_progress.setFormat(f"{stage.convergence:.1f}% numerical convergence")
            self.stage_progress.setToolTip("Logarithmic reduction of the true relative residual toward the solver tolerance. Not elapsed-time progress; may decrease.")
            self.progress_detail.setText(str(stage))
            return
        if not isinstance(stage, str):
            # Keep completed stages selectable without replacing the viewport
            # every time another region finishes.
            anchor = self.results.currentData()
            inspected = anchor.id if anchor is not None and self.active_result is not None else stage.id
            self.refresh_results(inspected, keep_view=self.active_result is not None)
            entry = f"{stage.metadata['stage']} available"
        elif self.xp_worker is not None and not self.xp_worker.cancel.is_set():
            entry = stage
            self.stage_progress.hide()
            self.progress_detail.setText(stage)
        else:
            return
        self.xp_steps.append(f"{monotonic() - self.xp_started:.1f} s  {entry}")
        self.stage_history.setText("\n".join(self.xp_steps[-5:]))
        self.stage_history.setToolTip("\n".join(self.xp_steps))

    def xp_success(self, result):
        started = monotonic()
        if self.active_result is None or self.active_result.id != result.id:
            self.refresh_results(result.id)
        details = result.metadata["diagnostics"]
        partial = details.get("outcome") == "partial" or bool(details.get("previous_stage_failures"))
        self.state = (State.FAILED if self.active_result is None else
                      State.WARNINGS if partial else State.COMPLETED)
        if result.metadata["request"]["engine"] == HIGHPOLY:
            message = "partial result" if partial else "available"
            duration = result.metadata["duration_seconds"]
            if details.get("pipeline")=="URP" and details.get("run_manifest"):
                # Older results recorded publication time only; use their
                # persisted manifest when available, not an inferred duration.
                try:
                    manifest = self.urp_native_store.directory / details["run_manifest"]
                    duration = float(json.loads(manifest.read_text(encoding="utf-8"))["elapsed_seconds"])
                except (OSError,ValueError,TypeError,KeyError):
                    duration = details.get("total_seconds_before_publication",duration)
            self.status.setText(f"{result.metadata['stage']} · {message} · {duration:.1f} s")
        else:
            self.status.setText(f"XP {self.state.value.lower()} · {result.metadata['duration_seconds']:.1f} s")
        self.xp_viewport_seconds = monotonic() - started
        counts = details.get("vertices"), details.get("triangles")
        self.execution_label.setText(
            f"{counts[0]:,} vertices · {counts[1]:,} triangles" if None not in counts else
            f"Viewport publication · {self.xp_viewport_seconds:.2f} s")
        self.execution_label.setToolTip("\n".join(self.xp_steps))
        warnings=details.get("warnings",{})
        if isinstance(warnings,dict) and warnings:
            self.status.setToolTip("\n".join(f"{key}: {value}" for key,value in warnings.items()))
        elif warnings:
            self.status.setToolTip("\n".join(map(str,warnings)))

    def xp_failure(self, failure):
        kind, message, traceback = failure
        cancelled = kind == "Cancelled"
        self.state = State.CANCELLED if cancelled else State.FAILED
        name = ("URP" if isinstance(self.xp_worker.service, URPService) else
                "Experimental postXP" if isinstance(self.xp_worker.service, PostXPService) else "XP")
        summary = (message.splitlines() or [kind])[0]
        self.status.setText(f"{name} cancelled." if cancelled else f"{name} failed. {summary[:240]}")
        self.diagnostics.appendPlainText(traceback)
        if not cancelled:
            target = self.xp_worker.request.name
            entry = f"[{datetime.now(timezone.utc).isoformat()}] {name} failed for {target}\n{traceback}"
            location = Path(self.runtime_root or Path.cwd()) / "local-data" / "experimental-debug.log"
            try:
                location.parent.mkdir(parents=True, exist_ok=True)
                with location.open("a", encoding="utf-8") as log:
                    log.write(entry + "\n")
            except OSError as error:
                print(f"Could not write {location}: {error}", file=sys.stderr, flush=True)
            print(entry, file=sys.stderr, flush=True)

    def xp_finished(self):
        self.xp_worker.wait()
        self.xp_worker.deleteLater()
        self.xp_worker = None
        self.progress_box.hide()
        self.progress_heading.setText("Reconstruction progress")
        self.stage_progress.show()
        self.state_label.setText(self.state.value)
        self.update_actions()

    def postxp_configuration(self, text=None):
        value = self.settings.value("postxp/options", "{}") if text is None else text
        try:
            return PostXPConfiguration(**json.loads(value))
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid postXP options: {error}") from error

    def configure_postxp(self):
        def configure():
            options = edit_postxp(self, self.postxp_configuration())
            if options is not None:
                self.settings.setValue("postxp/options", json.dumps(asdict(options)))
        self.guard(configure)

    def generate_postxp(self):
        if self.actions["Experimental postXP"].isEnabled():
            def start():
                options = self.postxp_configuration()
                highpoly = replace(self.highpoly_service, settings=self.highpoly_configuration())
                self.start_xp_worker(PostXPService(highpoly, options))
            self.guard(start)

    def generate_unified(self):
        if self.actions["Generate Unified 3D"].isEnabled():
            def start():
                service = URPService.from_highpoly(
                    self.highpoly_service, grid=self.urp_grid.currentData(),
                    requested_device=self.urp_device.currentData(),
                    anatomy_assets=self.runtime_assets / "makehuman" if self.runtime_assets else None,
                    objective=ObjectiveSettings(**json.loads(self.settings.value("urp/objective", "{}"))))
                self.start_xp_worker(service)
            self.guard(start)

    def geometry_results(self, anchor):
        if anchor.metadata.get("diagnostics", {}).get("pipeline") == "URP":
            return self.urp_native_store.results()
        return self.highpoly_service.results()

    def generate_highpoly(self):
        if self.actions["Generate HighPoly"].isEnabled():
            def start():
                options = self.highpoly_configuration()
                self.start_xp_worker(replace(self.highpoly_service, settings=options))
            self.guard(start)

    def highpoly_configuration(self, text=None):
        value = self.settings.value("highpoly/options", "{}") if text is None else text
        try:
            options = json.loads(value)
            if not isinstance(options, dict) or "grid" in options:
                raise ValueError("HighPoly options must be a JSON object. Set the grid in the selector.")
            return HighPolySettings(grid=self.highpoly_grid.currentData(), **options)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid HighPoly options: {error}") from error

    def configure_highpoly(self):
        def configure():
            options = edit_highpoly(self, self.highpoly_configuration())
            if options is not None:
                values = asdict(options)
                values.pop("grid")
                self.settings.setValue("highpoly/options", json.dumps(values))
        self.guard(configure)

    def start_reconstruction(self, engine):
        if self.service is None:
            return

        def start():
            request = self.service.request(engine, None if engine in (HYBRID, REGIONAL_XP, EXPERIMENTAL_XP) else self.garment.currentData(),
                                           self.calibration if engine == "geometry" else None)
            self.current_attempt = request.id
            self.warning_count = 0
            self.live_fit = ""
            self.hybrid_stages = {}
            self.hybrid_normal = None
            self.xp_rig_segments = None
            if engine in (REGIONAL_XP, EXPERIMENTAL_XP):
                self.pose.clear()
            self.execution_label.clear()
            self.state = State.PROCESSING
            self.clear_view("Starting reconstruction · provisional")
            self.viewport_profile = {"requests": 0, "renders": 0, "cache_hits": 0, "render_seconds": 0.0}
            self.last_tick = 0.0
            self.comparison.set_images(QPixmap(), QPixmap())
            self.diagnostics.clear()
            self.completed_stages.clear()
            self.planned_stages = ()
            self.passed_milestones.clear()
            self.stage_starts.clear()
            self.photo_units = None
            self.photo_progress.clear()
            self.stage_history.clear()
            self.stage_progress.setRange(0, 0)
            self.overall_progress.setRange(0, 0)
            self.overall_progress.setTextVisible(False)
            self.progress_box.show()
            self.results.blockSignals(True)
            self.results.setCurrentIndex(-1)
            self.results.blockSignals(False)
            for photo in request.photos.photos:
                self.update_photo_state(photo.id, "Pending" if photo.included else "Excluded")
            self.worker = Worker(self.service, request)
            self.worker.progress.connect(self.on_progress)
            self.worker.successful.connect(self.on_success)
            self.worker.unsuccessful.connect(self.on_failure)
            self.worker.finished.connect(self.on_finished)
            self.started = self.stage_started = self.last_event = self.last_checkpoint = monotonic()
            self.stage = "Starting reconstruction"
            self.clock.start()
            self.tick()
            self.update_actions()
            self.worker.start()
        return self.guard(start)

    def on_progress(self, event):
        if self.worker is None or (event.execution_id and event.execution_id != self.current_attempt):
            return
        now = monotonic()
        self.warning_count = event.warning_count
        if event.outcome == "heartbeat":
            self.last_checkpoint = now
            return
        self.last_event = self.last_checkpoint = now
        if event.outcome == "plan":
            self.planned_stages = event.planned_stages
            self.overall_progress.setRange(0, len(self.planned_stages))
            self.overall_progress.setValue(0)
            self.overall_progress.setFormat("%v / %m mandatory milestones")
            self.overall_progress.setTextVisible(True)
            self.update_stage_history()
        elif event.outcome == "running":
            self.stage = event.stage
            self.stage_started = now
            self.stage_starts[event.stage] = now
            self.photo_units = None
            self.stage_progress.setRange(0, 0)
        elif event.outcome == "photo":
            self.update_photo_state(event.photo_id, event.photo_status, event.message)
            if event.total is not None and event.completed is not None:
                self.stage_progress.setRange(0, event.total)
                self.stage_progress.setValue(event.completed)
                self.stage_progress.setFormat("%v / %m photographs")
                self.photo_units = event.completed, event.total
        elif event.outcome == "fit":
            self.live_fit = event.message
        elif event.outcome == "preview" and event.preview is not None and not self.worker.cancel.is_set():
            vertices, faces = event.preview
            if self.worker.request.engine in (REGIONAL_XP, EXPERIMENTAL_XP):
                self.hybrid_stages[event.stage] = (vertices, faces)
                if event.stage.startswith("Deformation ") or event.stage == "Best reconstruction":
                    self.hybrid_stages["Current reconstruction"] = (vertices, faces)
                    if self.pose.findData("Current reconstruction") == -1:
                        self.pose.addItem("Current reconstruction", "Current reconstruction")
                if self.pose.findData(event.stage) == -1:
                    self.pose.addItem(event.stage, event.stage)
                self.hybrid_normal = ((vertices, vertices), faces)
                self.pose.setCurrentIndex(self.pose.findData(event.stage))
            self.clear_view(f"PROVISIONAL · {event.stage} · {self.current_attempt[:12]}")
            self.canvas = MeshCanvas({"vertices": vertices}, vertices, vertices, minimum=(220, 190),
                                     face_indices=faces, cache_frames=True)
            self.placeholder.hide()
            self.preview_layout.addWidget(self.canvas, 1)
            self.set_orbit(self.orbit.currentIndex())
        elif event.outcome in ("passed", "failed", "cancelled"):
            self.completed_stages.append(f"{event.stage}: {event.outcome}")
            if event.outcome == "passed" and event.stage in self.planned_stages:
                self.passed_milestones.add(event.stage)
                self.overall_progress.setValue(len(self.passed_milestones))
            self.update_stage_history()
            if len(event.stage_path) > 1:
                self.stage = event.stage_path[-2]
                self.stage_started = self.stage_starts.get(self.stage, now)
                self.stage_progress.setRange(0, 0)
                self.photo_units = None
        if event.message:
            self.diagnostics.appendPlainText(f"{event.stage} — {event.message}")
        # Bound repeated label layout during bursts; milestone and photo counts remain immediate.
        if now - self.last_tick >= .5:
            self.tick()

    def update_stage_history(self):
        short = {
            "Validate project inputs": "Inputs", "Verify MakeHuman and MediaPipe assets": "Assets",
            "Extract or reuse photographic observations": "Photos",
            "Register views and fit canonical anatomy": "Registration / fitting",
            "Validate canonical geometry, UV and rig": "Geometry / rig",
            "Validate and store USD assets": "USD packaging",
            "Prepare viewport and comparison": "Viewport",
            "Verify publication inputs": "Final checks",
        }
        passed = [short.get(stage, stage) for stage in self.planned_stages if stage in self.passed_milestones]
        pending = [short.get(stage, stage) for stage in self.planned_stages if stage not in self.passed_milestones]
        if self.planned_stages:
            self.stage_history.setText("Completed: " + (", ".join(passed) or "—") +
                                       "\nRemaining: " + (", ".join(pending) or "—") +
                                       " · Conditional work appears when required.")
        else:
            self.stage_history.setText("Finished: " + (" · ".join(self.completed_stages[-3:]) or "—"))
        self.stage_history.setToolTip("\n".join(self.completed_stages) or "No finished stages")

    def tick(self):
        if self.worker is not None:
            label = "Cancellation pending" if self.worker.cancel.is_set() else self.stage
            now = monotonic()
            self.last_tick = now
            self.status.setText(f"{label} · {now - self.started:.0f} s")
            note = " · " + processing_activity(now - self.last_event, now - self.last_checkpoint,
                                                self.last_cpu, self.worker.cancel.is_set())
            stage_seconds = now - self.stage_started
            throughput = (f" · {self.photo_units[0] / max(stage_seconds, .001):.2f} photos/s"
                          if self.photo_units and self.photo_units[0] else "")
            self.progress_heading.setText(f"{self.state.value} · {self.stage}")
            self.progress_detail.setText(f"Elapsed {now - self.started:.0f} s · Stage {stage_seconds:.0f} s"
                                         f"{throughput} · {self.warning_count} warnings · ETA unavailable{note}"
                                         + (f"\n{self.live_fit}" if self.live_fit else ""))
            self.state_label.setText(self.state.value)
            if self.canvas is None:
                self.placeholder.setText(self.status.text())

    def cancel(self):
        if self.xp_worker is not None:
            self.xp_worker.cancel.set()
            self.state = State.CANCELLING
            self.state_label.setText(self.state.value)
            self.status.setText("Cancellation pending · stopping XP")
            self.update_actions()
            return
        busy = self.worker or (self.runtime_worker if self.repairing_runtime() else None)
        if busy is not None:
            self.state = State.CANCELLING
            busy.cancel.set()
            self.tick()
            if self.repairing_runtime():
                self.status.setText("Cancellation pending · waiting for safe download checkpoint")
            self.update_actions()

    def on_success(self, result):
        self.clock.stop()
        self.latest_success = result.id
        self.refresh_results(result.id)
        self.execution_label.clear()
        warnings = len(result.metadata["diagnostics"]["warnings"])
        self.state = State.WARNINGS if warnings else State.COMPLETED
        self.progress_box.hide()
        display = result.metadata["diagnostics"]["metrics"].get("experimental_status", self.state.value)
        self.status.setText(f"{display} · {result.metadata['duration_seconds']:.1f} s · {warnings} warnings")

    def on_failure(self, failure):
        self.clock.stop()
        kind, message, traceback = failure
        self.state = State.CANCELLED if kind == "Cancelled" else State.FAILED
        self.progress_box.hide()
        failed = next((r for r in self.service.results(include_failures=True) if r.id == self.current_attempt), None)
        retained = failed is not None and exportable(failed)
        engine = self.worker.request.engine
        inspect_attempt = retained or engine in (REGIONAL_XP, EXPERIMENTAL_XP)
        self.refresh_results(failed.id if failed is not None and inspect_attempt else self.latest_success)
        if retained:
            self.latest_success = failed.id
        if failed is not None:
            meta = failed.metadata
            self.execution_label.setText(f"Latest attempt: {self.state.value} · {meta['duration_seconds']:.1f} s · "
                                         f"{len(meta['diagnostics']['warnings'])} warnings. "
                                         + ("Viewport shows the retained experimental partial result." if retained else
                                            "Viewport shows the retained XP stages." if engine == EXPERIMENTAL_XP and self.hybrid_stages else
                                            "Viewport shows an earlier validated result." if self.active_result else "No validated geometry produced.")
                                         + "\n" + explain_failure(kind, message))
        self.diagnostics.appendPlainText(f"Current execution {self.current_attempt}: {kind}: {message}\n{traceback}")
        self.status.setText(explain_failure(kind, message))
        self.execution_label.setToolTip(message)

    def on_finished(self):
        self.clock.stop()
        self.worker.wait()
        self.worker.deleteLater()
        self.worker = None
        self.update_actions()

    def refresh_results(self, selected=None, *, keep_view=False):
        self.results.blockSignals(True)
        try:
            self.results.clear()
            results = self.service.results(include_failures=True)
            self.latest_success = next((r.id for r in results if exportable(r)), None)
            if self.current_attempt is None and results:
                self.current_attempt = results[0].id
            results += self.xp_service.results() if self.xp_service is not None else []
            if self.highpoly_service is not None:
                results += self.highpoly_service.results()
            if self.urp_native_store is not None:
                results += self.urp_native_store.results()
            if not results:
                self.results.addItem("No completed reconstructions")
            for result in results:
                info = result.metadata
                request = info["request"]
                name = ("Generate XP" if request["engine"] == XP else
                        info.get("stage", ENGINE_NAMES.get(request["engine"], request["engine"])))
                time = info["finished_at"].replace("T", " ")[:19]
                target = next(photo["name"] for photo in request["photos"]["photos"]
                              if photo["id"] == request["photos"]["target"])
                if request["engine"] == HIGHPOLY:
                    label = f"{name} · {info['settings']['grid']} · {target} · {info['attempt'][:8]}"
                else:
                    label = f"{name} · {target} · {time} UTC · {info['status']}"
                self.results.addItem(label, result)
            index = next((i for i, result in enumerate(results) if result.id == selected), None)
            if index is None:
                index = next((i for i, result in enumerate(results) if exportable(result)), 0)
            self.results.setCurrentIndex(index)
        finally:
            self.results.blockSignals(False)
        if not keep_view:
            self.show_result()
        else:
            self.configure_artifacts(self.results.currentData(), preserve=True)
            self.update_actions()

    @staticmethod
    def fill_artifact_combo(combo, choices, preferred=None):
        combo.blockSignals(True)
        try:
            combo.clear()
            for label, value in choices:
                combo.addItem(label, value)
            index = combo.findData(preferred)
            combo.setCurrentIndex(index if index >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def configure_artifacts(self, anchor, *, preserve=False):
        if anchor is None or anchor.metadata["request"]["engine"] != HIGHPOLY or self.highpoly_service is None:
            self.artifact_rows = []
            self.artifact_panel.hide()
            return
        prior = (self.artifact_photo.currentData(), self.artifact_region.currentData(),
                 self.artifact_stage.currentData()) if preserve else (None, None, None)
        self.artifact_rows = entries_for(self.highpoly_service.directory,
                                         self.geometry_results(anchor), anchor)
        preferred = next((row for row, result in self.artifact_rows
                          if result.id == anchor.id and row["stage"] ==
                          anchor.metadata.get("diagnostics", {}).get("processing_stage")), None)
        if preferred is None:
            preferred = next((row for row, result in self.artifact_rows if result.id == anchor.id), {})
        self.artifact_panel.setVisible(bool(self.artifact_rows))
        photos = dict((row["photo_digest"], row["photo_name"]) for row, _ in self.artifact_rows)
        self.fill_artifact_combo(self.artifact_photo, [(name, digest) for digest, name in photos.items()],
                                 prior[0] or preferred.get("photo_digest"))
        self.fill_artifact_regions(prior[1] or preferred.get("region"))
        self.fill_artifact_stages(prior[2] or self.artifact_key(preferred.get("stage"), anchor.id))

    def fill_artifact_regions(self, preferred=None):
        digest = self.artifact_photo.currentData()
        regions = dict.fromkeys(row["region"] for row, _ in self.artifact_rows if row["photo_digest"] == digest)
        self.fill_artifact_combo(self.artifact_region, [(name, name) for name in regions], preferred)

    @staticmethod
    def artifact_key(stage, result_id):
        return result_id + ":" + (stage or "")

    def fill_artifact_stages(self, preferred=None):
        digest, region = self.artifact_photo.currentData(), self.artifact_region.currentData()
        choices = [(row["stage"], self.artifact_key(row["stage"], result.id)) for row, result in self.artifact_rows
                   if row["photo_digest"] == digest and row["region"] == region]
        # Distinguish repeated stages without loading their meshes.
        counts = {name: sum(other == name for other, _ in choices) for name, _ in choices}
        self.fill_artifact_combo(self.artifact_stage,
                                 [(name if counts[name] == 1 else f"{name} · {key[:8]}", key)
                                  for name, key in choices], preferred)

    def artifact_changed(self, level):
        if level == 0:
            self.fill_artifact_regions()
        if level < 2:
            self.fill_artifact_stages()
        key = self.artifact_stage.currentData()
        if key is not None:
            result = next((result for row, result in self.artifact_rows
                           if self.artifact_key(row["stage"], result.id) == key and
                           row["photo_digest"] == self.artifact_photo.currentData() and
                           row["region"] == self.artifact_region.currentData()), None)
            if result is not None:
                self.show_result(artifact=result)

    def show_result(self, *_, artifact=None):
        selected = artifact if artifact is not None else self.results.currentData()
        if artifact is None:
            self.configure_artifacts(selected)
        self.hybrid_stages = {}
        self.hybrid_normal = None
        self.xp_rig_segments = None
        self.active_result = None
        self.retire_canvas()
        self.placeholder.setText("No reconstruction selected.")
        self.result_label.setText("No valid reconstruction selected")
        self.summary_label.setText("Import a photo and select HighPoly or Experimental postXP.")
        self.placeholder.show()
        self.pose.clear()
        self.layers.hide()
        self.style.clear()
        self.style.addItems(("Clay", "Wireframe"))
        self.diagnostics.clear()
        if selected is not None and selected.metadata["request"]["engine"] == HIGHPOLY:
            self.guard(lambda: self.show_highpoly_result(selected))
            self.refresh_comparison()
            self.update_actions()
            return
        if selected is not None and selected.metadata["request"]["engine"] == XP:
            self.show_xp_result(selected)
            self.refresh_comparison()
            self.update_actions()
            return
        if selected is not None:
            info = selected.metadata
            diagnostics = info["diagnostics"]
            metrics = diagnostics["metrics"]
            target = next((photo["name"] for photo in info["request"]["photos"]["photos"]
                           if photo["id"] == info["request"]["photos"]["target"]), "Unavailable")
            lines = [
                f"{ENGINE_NAMES.get(info['request']['engine'], info['request']['engine'])} · {info['status']} · {info['duration_seconds']:.1f} s",
                f"Target: {target} · Camera: {metrics.get('target_camera', 'unavailable')} · "
                f"Scale: {metrics.get('metric_scale', 'unavailable')} · "
                f"Target pose: {metrics.get('target_pose', 'unavailable')}",
                *diagnostics["warnings"],
            ]
            if info["error"]:
                lines.append(info["error"])
            if info.get("traceback"):
                lines.append(info["traceback"])
            self.diagnostics.setPlainText("\n".join(lines) + "\n\n" + json.dumps(info, indent=2, ensure_ascii=False))
            if info["request"]["engine"] == EXPERIMENTAL_XP and "xp-stages.npz" in info["artifacts"]:
                self.guard(lambda: self.load_xp_asset_preview(selected))
                self.result_label.setText(f"Experimental XP · {info['status']} · {selected.id[:12]}")
            elif exportable(selected):
                self.guard(lambda: self.load_preview(selected))
                if self.active_result is None:
                    self.result_label.setText("Stored geometry unavailable · integrity check failed")
                else:
                    self.result_label.setText(f"Result {selected.id[:12]}")
            else:
                self.result_label.setText(f"Historical execution · {info['status']} · {selected.id[:12]}")
                self.placeholder.setText("No valid geometry from this execution.")
            imported = metrics.get("imported_photos", len(info["request"]["photos"]["photos"]))
            self.summary_label.setText(
                f"{ENGINE_NAMES.get(info['request']['engine'], info['request']['engine'])} · Target: {target} · "
                f"{metrics.get('experimental_status', info['status'])} · {info['duration_seconds']:.1f} s\n"
                f"Photos: {imported} imported · {metrics.get('analyzed_photos', '—')} analyzed · "
                f"{metrics.get('contributing_photos', '—')} included · {metrics.get('excluded_photos', '—')} excluded\n"
                f"Pose: {metrics.get('target_pose', 'unavailable')} · Scale: {metrics.get('metric_scale', 'unknown')} · "
                f"{len(diagnostics['warnings'])} warnings · "
                f"Geometry asset: {'available' if self.active_result else 'unavailable'}")
            self.diagnostics.appendPlainText("\nStage durations:\n" + "\n".join(
                f"{step['stage']}: {step.get('seconds', 0):.2f} s · {step['outcome']}"
                for step in diagnostics["stages"] if step.get("seconds") is not None))
            if selected.id == self.current_attempt:
                for photo_id, record in diagnostics.get("photographs", {}).items():
                    self.update_photo_state(photo_id, record["status"], record.get("message", ""))
        self.refresh_comparison()
        self.update_actions()

    def open_geometry_inspector(self):
        if self.active_result is None or self.active_result.metadata["request"]["engine"] != HIGHPOLY:
            return
        from .xp.geometry_inspector_dialog import GeometryInspectorDialog
        selection = self.artifact_stage.currentData() if self.artifact_rows else None
        stage = selection.split(":",1)[1] if selection else None
        dialog = GeometryInspectorDialog(self, self.active_result, self.geometry_results(self.active_result),
                                         selected_stage=stage)
        dialog.exec()

    def show_highpoly_result(self, result):
        info = result.metadata
        metrics = info["diagnostics"]
        diagnostics = info
        if metrics.get("pipeline")=="URP" and metrics.get("run_manifest") and self.urp_native_store:
            try:
                manifest=json.loads((self.urp_native_store.directory/metrics["run_manifest"]).read_text(encoding="utf-8"))
                diagnostics={"result":info,"urp_run":manifest}
            except (OSError,ValueError,KeyError):
                pass
        self.diagnostics.setPlainText(json.dumps(diagnostics, indent=2, ensure_ascii=False))
        selection = self.artifact_stage.currentData() if self.artifact_rows else None
        stage = selection.split(":", 1)[1] if selection and selection.startswith(result.id + ":") else info["stage"]
        self.result_label.setText(f"{stage} · {result.id[:12]}")
        grid = ("Independent MakeHuman source topology" if info["stage"]=="URP Anatomical Prior" else
                f"Surface grid {metrics['surface_resolution']} · reference grid {info['settings']['grid']}"
                if metrics.get("experimental_method") == "postXP" else f"Grid {info['settings']['grid']}")
        self.summary_label.setText(f"{metrics['vertices']:,} vertices · {metrics['triangles']:,} triangles · "
                                   f"{grid} · native pose · unknown absolute scale")
        with np.load(verified_xp(result, "preview.npz"), allow_pickle=False) as data:
            vertices, faces = data["vertices"], data["faces"]
        self.canvas = HighPolyCanvas(vertices, faces)
        self.pose.blockSignals(True)
        self.pose.addItem("Display proxy" if len(faces) != metrics["triangles"] else "Native detail", False)
        if len(faces) != metrics["triangles"]:
            self.pose.addItem("Native detail (slower navigation)", "highpoly-detail")
        self.pose.blockSignals(False)
        self.active_result = result
        self.placeholder.hide()
        self.preview_layout.addWidget(self.canvas, 1)
        self.set_orbit(self.orbit.currentIndex())
        self.update_preview()

    def show_xp_result(self, result):
        info = result.metadata
        target = info["request"]["photos"]["photos"][0]["name"]
        mesh = info["diagnostics"]["metrics"]
        self.diagnostics.setPlainText(json.dumps(info, indent=2, ensure_ascii=False))
        self.result_label.setText(f"XP result · {result.id[:12]}")
        self.summary_label.setText(f"Target: {target} · Native pose · Unknown absolute scale\n"
                                   f"{mesh['vertices']:,} vertices · {mesh['faces']:,} triangles · "
                                   f"{mesh['component_count']} connected components")
        self.guard(lambda: self.load_xp_preview(result))
        if self.active_result is None:
            self.placeholder.setText("Stored XP geometry unavailable · integrity check failed")

    def load_xp_preview(self, result):
        with np.load(verified_xp(result, "preview.npz"), allow_pickle=False) as preview:
            vertices, faces = preview["vertices"], preview["faces"]
        self.canvas = MeshCanvas({"vertices": vertices}, vertices, vertices, minimum=(220, 190),
                                 face_indices=faces, cache_frames=True)
        self.pose.addItem("Native Pose", False)
        self.placeholder.hide()
        self.preview_layout.addWidget(self.canvas, 1)
        self.active_result = result
        self.set_orbit(self.orbit.currentIndex())
        self.update_preview()

    def load_xp_asset_preview(self, result):
        path = result.file("xp-stages.npz")
        if sha_file(path) != result.metadata["artifacts"]["xp-stages.npz"]["sha256"]:
            raise ValueError("The stored XP stages failed their integrity check.")
        with np.load(path, allow_pickle=False) as preview:
            stages = [(name, preview[f"vertices_{i}"], preview[f"faces_{i}"])
                      for i, name in enumerate(preview.get("stage_names", XP_ASSET_LEGACY_STAGES))
                      if f"vertices_{i}" in preview]
            self.xp_rig_segments = preview.get("rig_segments")
        final, vertices, faces = stages[-1]
        self.hybrid_stages = {name: (points, indices) for name, points, indices in stages}
        self.hybrid_normal = ((vertices, vertices), faces)
        self.canvas = MeshCanvas({"vertices": vertices}, vertices, vertices, minimum=(220, 190),
                                 face_indices=faces, cache_frames=True)
        for name, _, _ in stages:
            self.pose.addItem(name, False if name == final else name)
        self.pose.setCurrentIndex(len(stages) - 1)
        self.placeholder.hide()
        self.preview_layout.addWidget(self.canvas, 1)
        self.active_result = result if exportable(result) else None
        self.set_orbit(self.orbit.currentIndex())
        self.update_preview()

    def load_preview(self, result):
        path = result.file("preview.npz")
        if sha_file(path) != result.metadata["artifacts"]["preview.npz"]["sha256"]:
            raise ValueError("The stored viewport asset failed its integrity check.")
        with np.load(path, allow_pickle=False) as preview:
            rest = preview["canonical"]
            posed = preview.get("target", rest)
            faces = preview["faces"]
            colors = [QColor(*map(int, rgb)) for rgb in preview["colors"]] if "colors" in preview else None
            self.canvas = MeshCanvas({"vertices": rest}, rest, posed, colors, minimum=(220, 190),
                                     face_indices=faces, cache_frames=True)
            if "garment" in preview:
                self.canvas.garment = preview["garment"], preview["garment_faces"]
                self.layers.show()
            if colors:
                self.style.addItem("Textured")
            self.pose.addItem("Deformed MakeHuman" if "deformation_steps" in preview else "Canonical", False)
            if "target" in preview:
                self.pose.addItem("Target Pose", True)
                self.pose.setCurrentIndex(1)
            if result.metadata["request"]["engine"] in (HYBRID, REGIONAL_XP):
                self.hybrid_normal = ((rest, posed), faces)
                for key, label in (("initial", "Initial MakeHuman"), ("initial_posed", "Posed MakeHuman before deformation"), ("native_fit", "Native Fit"), ("raw_xp", "Raw XP"),
                                   ("xp_vertices", "Registered XP"), ("best", "Best reconstruction")):
                    if key in preview:
                        self.hybrid_stages[key] = (preview[key], preview["xp_faces"] if key in ("xp_vertices", "raw_xp") else faces)
                        self.pose.addItem(label, key)
                if "deformation_steps" in preview:
                    for index, vertices in enumerate(preview["deformation_steps"], 1):
                        key = f"Deformation {index}"
                        self.hybrid_stages[key] = (vertices, faces)
                        self.pose.addItem(key, key)
        self.placeholder.hide()
        self.preview_layout.addWidget(self.canvas, 1)
        self.active_result = result
        self.set_orbit(self.orbit.currentIndex())
        self.update_preview()

    def update_preview(self, *_):
        if self.canvas is not None:
            self.canvas.mode = self.style.currentText()
            self.canvas.show_garment = self.layers.isChecked()
            view = self.pose.currentData()
            if self.active_result is not None and self.active_result.metadata["request"]["engine"] == HIGHPOLY:
                self.guard(lambda: self.update_highpoly_detail(view))
            if self.hybrid_normal is not None:
                if isinstance(view, str):
                    vertices, self.canvas.faces = self.hybrid_stages[view]
                    self.canvas.vertices = (vertices, vertices)
                else:
                    self.canvas.vertices, self.canvas.faces = self.hybrid_normal
                self.update_actions()
            self.canvas.skeleton = self.xp_rig_segments if view is False or view == "Anatomical Sections" else None
            self.canvas.set_posed(view is True)

    def update_highpoly_detail(self, view):
        full = view == "highpoly-detail"
        if full == getattr(self.canvas, "highpoly_full", False):
            return
        result = self.active_result
        with ExitStack() as ownership:
            if full:
                vertices, faces = ownership.enter_context(mapped_mesh(result))
            else:
                with np.load(verified_xp(result, "preview.npz"), allow_pickle=False) as data:
                    vertices, faces = data["vertices"], data["faces"]
            self.canvas.replace_geometry(vertices, faces, ownership.pop_all())
        self.canvas.highpoly_full = full

    def set_orbit(self, index):
        if self.canvas is not None:
            self.canvas.reset_camera((0, 90, 180, 45)[index])

    def toggle_comparison(self, checked):
        self.comparison_panel.setVisible(checked)
        if checked:
            self.refresh_comparison()

    def refresh_comparison(self):
        if not self.compare_toggle.isChecked():
            return
        photo, overlay = QPixmap(), QPixmap()
        label = "Select a reconstruction with a projected model to compare it with the photo."
        try:
            if self.active_result is not None:
                info = self.active_result.metadata
                photos = info["request"]["photos"]
                target = next(photo for photo in photos["photos"] if photo["id"] == photos["target"])
                if info["request"]["engine"] == HIGHPOLY and self.artifact_rows:
                    digest = self.artifact_photo.currentData()
                    if digest:
                        target = {**target, "digest": digest, "name": self.artifact_photo.currentText()}
                originals = OriginalStore(self.service.session.store.directory)
                with Image.open(originals.verify(target["digest"])) as img:
                    frame = ImageOps.exif_transpose(img).convert("RGBA")
                    frame.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                    photo = QPixmap.fromImage(ImageQt(frame))
                label = (f"{target['name']} · XP target photograph"
                         if info["request"]["engine"] == XP else f"{target['name']} · Projection unavailable")
                if "overlay.png" in info["artifacts"]:
                    overlay.load(str(self.active_result.file("overlay.png")))
                    camera = info["diagnostics"]["metrics"]["camera_model"]
                    label = (f"{target['name']} · {camera}. Green: overlap. Coral: projected only. "
                             "Blue: observed only. Gold: observed landmarks. "
                             "Silhouette alignment cannot establish 3D accuracy.")
        except (OSError, ValueError) as error:
            label = str(error)
        self.compare_label.setText(label)
        self.comparison.set_images(photo, overlay)

    def export_dialog(self, historical=False):
        result = self.active_result
        if result is not None and result.metadata["request"]["engine"] == HIGHPOLY:
            if not self.actions["Export 3D"].isEnabled():
                return
            selection = self.artifact_stage.currentData() if self.artifact_rows else None
            stage = selection.split(":", 1)[1] if selection and selection.startswith(result.id + ":") else result.metadata["stage"]
            urp = result.metadata.get("diagnostics",{}).get("pipeline") == "URP"
            destination, selected_format = QFileDialog.getSaveFileName(
                self, "Export selected surface", stage.lower().replace(" ", "-").replace("/", "-") + ".obj",
                "Wavefront OBJ (*.obj);;OpenUSD (*.usd)" + (";;USDZ package (*.usdz)" if urp else ""))
            if destination:
                path = Path(destination)
                if not path.suffix:
                    path = path.with_suffix(".usdz" if selected_format.startswith("USDZ") else
                                            ".usd" if selected_format.startswith("OpenUSD") else ".obj")
                operation = export_urp if urp else export_highpoly
                self.start_export(lambda: operation(result, path), f"Exported {path.name}",
                                  allow_during_xp=True)
            return
        if result is None or self.busy() or isinstance(self.pose.currentData(), str):
            return
        if result.metadata["request"]["engine"] == XP:
            destination, _ = QFileDialog.getSaveFileName(self, "Export XP OBJ", "human3d-xp.obj", "Wavefront OBJ (*.obj)")
            if destination:
                path = Path(destination)
                if not path.suffix:
                    path = path.with_suffix(".obj")
                self.start_export(lambda: export_obj(result, path), f"Exported {path.name}")
            return
        if not self.actions["Export 3D"].isEnabled():
            if not historical:
                return
            confirm = QMessageBox.question(self, "Export historical result?",
                "This validated geometry is not the current reconstruction. Export it intentionally?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if confirm != QMessageBox.StandardButton.Yes:
                return
        use_target = bool(self.pose.currentData())
        prefix = "target." if use_target else "canonical."
        name = next(name for name in result.metadata["artifacts"] if name.startswith(prefix + "usd"))
        suffix = Path(name).suffix
        destination, _ = QFileDialog.getSaveFileName(self, "Export 3D", name, f"OpenUSD (*{suffix})")
        if destination:
            path = Path(destination)
            if not path.suffix:
                path = path.with_suffix(suffix)
            service = self.service
            self.start_export(lambda: service.export(result, path, target=use_target), f"Exported {path.name}")

    def evidence_dialog(self):
        result = self.results.currentData()
        if result is None or self.busy():
            return
        destination, _ = QFileDialog.getSaveFileName(self, "Export Evidence", "human3d-diagnostics.zip", "ZIP archive (*.zip)")
        if destination:
            include = QMessageBox.question(self, "Include original photographs?",
                                           "Add the full-resolution original photographs to this evidence archive?",
                                           QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                           QMessageBox.StandardButton.No)
            screenshot = None
            if self.canvas is not None and self.active_result is not None and self.active_result.id == result.id:
                buffer = QBuffer()
                if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and self.canvas.grab().save(buffer, "PNG"):
                    screenshot = bytes(buffer.data())
                buffer.close()
            service = self.service
            self.start_export(lambda: service.export_evidence(result, Path(destination),
                              include_photos=include == QMessageBox.StandardButton.Yes,
                              viewport_png=screenshot), "Evidence archive exported.")

    def start_export(self, operation, success_message, *, allow_during_xp=False):
        if self.busy() and not (allow_during_xp and self.xp_worker is not None
                                and self.export_worker is None):
            return
        self.export_worker = ExportWorker(operation, success_message)
        self.export_worker.successful.connect(self.status.setText)
        self.export_worker.unsuccessful.connect(self.export_failed)
        self.export_worker.finished.connect(self.export_finished)
        self.status.setText("Exporting validated data…")
        self.update_actions()
        self.export_worker.start()

    def export_failed(self, failure):
        kind, message, traceback = failure
        self.status.setText("Export failed. Existing project data is unchanged. Check the destination and diagnostics.")
        self.diagnostics.appendPlainText(f"{kind}: {message}\n{traceback}")

    def export_finished(self):
        self.export_worker.wait()
        self.export_worker.deleteLater()
        self.export_worker = None
        self.update_actions()

    def closeEvent(self, event):
        if self.export_worker is not None:
            self.status.setText("Export is finishing atomically. Close the window when it completes.")
            event.ignore()
        elif self.worker is not None or self.repairing_runtime() or self.xp_worker is not None:
            self.cancel()
            event.ignore()
        elif self.runtime_worker is not None:
            self.close_after_runtime = True
            self.status.setText("Closing when the runtime check finishes…")
            event.ignore()
        else:
            self.clock.stop()
            self.monitor_clock.stop()
            self.retire_canvas()
            super().closeEvent(event)


def configured_engines(assets):
    engines = {BASELINE: M6Engine(assets / "makehuman", assets / "pose.task")}
    try:
        from .experimental import EXPERIMENTAL, GeometryEngine
    except ImportError:
        pass
    else:
        engines[EXPERIMENTAL] = GeometryEngine(assets)
    return engines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(os.environ.get("HUMAN3D_ROOT", Path.cwd()))
    parser.add_argument("--assets", type=Path, default=root / "local-data" / "m7-runtime")
    parser.add_argument("--smoke", type=Path, help="Save a screenshot of the shown window and exit")
    args = parser.parse_args()
    stamp = root / "M7-REVISION.txt"
    try:
        revision = check_output(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent,
                                text=True, stderr=DEVNULL, timeout=3).strip()
    except (OSError, SubprocessError):
        revision = os.environ.get("HUMAN3D_REVISION") or (stamp.read_text(encoding="utf-8").strip()
                                                          if stamp.exists() else "unrecorded source checkout")
    app = QApplication([sys.argv[0]])
    window = EmpiricalWindow(configured_engines(args.assets), revision, reopen=args.smoke is None, runtime_root=root)
    window.show()
    if args.smoke is not None:
        def finish():
            if window.runtime_worker is not None:
                QTimer.singleShot(100, finish)
                return
            app.exit(0 if window.isVisible() and window.grab().save(str(args.smoke)) else 1)
        QTimer.singleShot(350, finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
